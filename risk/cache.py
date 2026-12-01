"""위험도 캐시 (팀 논의 3번 인터페이스).

    update_risk_cache() -> int   스케줄러가 호출. 수집 → 위험도·통행 제외 계산 → 캐시 교체.
                                 다음 실행까지 기다릴 분(평소 30 / 강우 시 10)을 돌려준다.
    get_snapshot() -> dict|None  최신 결과. 첫 갱신 전에는 None.
    ensure_snapshot() -> dict|None
                                 API 가 읽는 최신 결과. 아직 없거나(서버가 막 깨어남) 오래됐으면 그 자리에서
                                 수집해 돌려준다 (동시 요청은 한 번만 수집).
    build_scenario(rain_mm, closures, base_rain)
                                 발표 시연: 강우(rain_mm)·통제(closures) 가정을 넣어 계산 (캐시는 그대로).
    get_static() -> StaticData   캐시가 읽어 둔 정적 데이터 (/api/risk-layer 가 구간 모양에 사용).

계산 자체는 순수 함수 build_risk_cache(정적 데이터, 강우, 통제 지점) 하나가 맡는다.
실서비스(update)와 시연(build_scenario)은 강우·통제 지점을 어디서 가져오는지만 다르고 같은 함수를 지난다.

스냅샷 모양:
    {
      "risk":     {segment_id: 위험도},      # 0 인 구간은 생략 → find_route(risk=...) 에 그대로
      "excluded": {segment_id, ...},         # 통행 제외 → find_route(excluded=...) 에 그대로
      "reasons":  {segment_id: [이유 태그]},  # 위험도 > 0 또는 통행 제외 구간만
      "rain": {
        "rain_1h_mm", "rain_3h_mm", "rain_15m_mm",   # 3h·15m 는 모를 때 None
        "updated_at",       # 사용한 강우 관측 시각 (ISO 8601, KST). 가정·시나리오면 None
        "delayed",          # 실시간 출처(서울시·방재 AWS)가 아닌 값(초단기실황·직전 값·가정)이면 True
        "source",           # "seoul" / "aws" / "kma" / "previous" / "assumed" / "scenario"(rain_mm 시연)
        "source_label",     # 화면에 그대로 쓸 출처 문구 (예: "기상청 방재 AWS")
        "assumed",          # 관측이 아니라 가정 강우(rain_assumed_mm)로 계산했으면 True
        "last_normal_at",   # 마지막 서울시 10분 정상 관측 시각 (없으면 None)
      },
      "control_points": [{"lng", "lat", "kind", "message"}],   # 규칙 1 통제 지점
      "computed_at": 계산 시각,
      "scenario": False,    # 가정(rain_mm·closures)이 들어간 시연 계산이면 True
    }

강우를 정하는 순서 (위에서부터 쓸 수 있는 것, 출처는 동시에 부른다):
1. 서울시 10분 강우 (서초구청·강남구청), 관측 20분 이내                         → source "seoul"
2. 방재 AWS 1시간 강우 RN-60m (강남 400·서초 401), 관측 20분 이내               → source "aws"
3. 초단기실황 RN1 (관측 120분 이내)·직전 관측값 (180분 이내) 중 관측이 최근인 것 → source "kma"/"previous"
4. 모두 없으면 가정 강우 rain_assumed_mm                                        → source "assumed"
   (50mm: 과거 침수 구간을 모두 '고위험'으로 보고 피함)
→ 강우 값이 '없는' 스냅샷은 만들지 않는다.
  0mm 로 계산하면 위험한 길을 안전하다고 안내하게 되므로 가정은 조심하는 쪽으로 둔다.
3·4 이면 delayed = True 이고 다음 수집을 collect_interval_retry_min(3분) 뒤로 당긴다.
"""

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.config import Settings, settings
from collectors import aws_rain, kma_ultra, seoul_incident, seoul_rain
from collectors.common import CollectorError, now_kst
from collectors.its_control import ControlPoint
from risk.exclusion import rule1_excluded, rule2_excluded
from risk.model import activations, compute_risks, reasons
from routing.locate import to_xy

logger = logging.getLogger(__name__)

RULE2_REASON = "침수경보 기준 충족 (지하 구간 통행 제외)"
CLOSURE_KIND = "시나리오"   # closures 통제 종류 → 이유 태그 '도로 통제 (시나리오)'

REALTIME_SOURCES = ("seoul", "aws")   # 이 출처가 아니면 delayed, 다음 수집을 당긴다
SOURCE_LABELS = {
    "seoul": "서울시 강우량계",
    "aws": "기상청 방재 AWS",
    "kma": "기상청 초단기실황",
    "previous": "직전 관측값",
    "scenario": "시나리오 강우",
}


@dataclass
class StaticData:
    """data/segments.gpkg 에서 한 번만 읽는 정적 요인"""
    factors: dict[int, dict[str, float]]            # segment_id → {"H", "U", "L"}
    info: dict[int, dict]                           # segment_id → reasons() 인자
    gdf: object = None                              # segment_id·geometry GeoDataFrame (규칙 1)


def load_static(path: str) -> StaticData:
    import geopandas as gpd

    seg = gpd.read_file(path, layer="segments")
    u_col = "U_flag" if "U_flag" in seg.columns else "U"
    factors, info = {}, {}
    for r in seg.itertuples(index=False):
        sid = int(r.segment_id)
        H = float(getattr(r, "H", 0) or 0)
        U = int(getattr(r, u_col, 0) or 0)
        L = float(getattr(r, "L", 0) or 0)   # 저지대 (preprocess/lowland.py). 열이 없으면 0
        factors[sid] = {"H": H, "U": U, "L": L}
        info[sid] = {
            "H": H, "H_count": int(getattr(r, "H_count", 0) or 0),
            "H_years": str(getattr(r, "H_years", "") or ""),
            "U": U, "U_reason": str(getattr(r, "U_reason", "") or "").strip(),
            "L": L,
        }
    return StaticData(factors, info, seg[["segment_id", "geometry"]])


@dataclass
class Collectors:
    """테스트에서 바꿔 끼울 수 있도록 수집 함수를 묶어 둔다"""
    seoul: Callable = seoul_rain.fetch
    kma: Callable = kma_ultra.fetch
    aws: Callable = aws_rain.fetch
    incident: Callable = seoul_incident.fetch


class RiskCache:
    def __init__(
        self,
        s: Settings = settings,
        static_loader: Callable[[], StaticData] | None = None,
        collectors: Collectors | None = None,
    ):
        self.s = s
        self.static_loader = static_loader
        self.collectors = collectors or Collectors()
        self._lock = threading.Lock()          # 스냅샷 읽기·교체
        self._update_lock = threading.Lock()   # 수집·계산은 한 번에 하나 (스케줄러·요청이 겹쳐도 한 번)
        self._snapshot: dict | None = None
        self._static: StaticData | None = None
        self._last_normal: seoul_rain.SeoulRain | None = None
        self._last_controls: list = []

    # ---------- 공개 함수 ----------
    def get_snapshot(self) -> dict | None:
        """최신 스냅샷 (읽기 전용으로 쓸 것). 첫 갱신 전에는 None."""
        with self._lock:
            return self._snapshot

    def update(self, now: datetime | None = None) -> int:
        """실서비스: 수집기로 강우·통제 지점을 정한 뒤 build_risk_cache 로 계산해 캐시를 교체한다."""
        with self._update_lock:
            return self._update(now)

    def ensure_snapshot(self, now: datetime | None = None) -> dict | None:
        """API 용 최신 스냅샷. 아직 없거나(서버가 막 깨어남) snapshot_max_age_min 보다 오래됐으면
        (스케줄러가 멈춤) 그 자리에서 수집해 돌려준다. 이미 수집 중이면 그 결과를 기다린다.
        수집까지 실패하면(정적 데이터를 못 읽는 등 서버 오류) 그때만 None."""
        snap = self.get_snapshot()
        if snap is not None and not self._is_old(snap, now):
            return snap
        with self._update_lock:
            snap = self.get_snapshot()   # 기다리는 동안 스케줄러·다른 요청이 갱신했으면 그대로 쓴다
            if snap is None or self._is_old(snap, now):
                try:
                    self._update(now)
                except Exception:
                    logger.exception("요청 중 위험도 갱신 실패")
            return self.get_snapshot()

    def _is_old(self, snap: Mapping, now: datetime | None) -> bool:
        age = (now or now_kst()) - datetime.fromisoformat(snap["computed_at"])
        return age > timedelta(minutes=self.s.snapshot_max_age_min)

    def _update(self, now: datetime | None = None) -> int:
        now = now or now_kst()
        fetched = self._fetch_all(now)
        rain = self._resolve_rain(now, fetched)
        controls = self._resolve_controls(fetched["incident"])
        snapshot = build_risk_cache(self._get_static(), rain, controls, now, self.s)
        with self._lock:
            self._snapshot = snapshot
        n_rule2 = sum(RULE2_REASON in snapshot["reasons"].get(sid, ()) for sid in snapshot["excluded"])
        logger.info(
            "위험도 갱신: 1h %.1fmm (%s%s) · 위험도>0 %d · 통행 제외 %d (규칙2 %d)",
            rain["rain_1h_mm"], rain["source"], ", 지연" if rain["delayed"] else "",
            len(snapshot["risk"]), len(snapshot["excluded"]), n_rule2,
        )
        return self._next_interval(rain)

    def scenario(
        self,
        rain_mm: float | None = None,
        closures: Iterable[tuple[float, float]] = (),
        base_rain: Mapping | None = None,
        now: datetime | None = None,
    ) -> dict:
        """시연: 가정(강우 rain_mm·통제 closures)을 넣어 계산한 스냅샷. 캐시는 바꾸지 않는다.

        - 강우: rain_mm 이 있으면 그 값. 3시간·15분 강우는 모름(None) → 규칙 2 는 1시간 72mm 조건만,
          O_H 는 1시간 55mm 조건만 판단 (서울시 강우가 끊겨 초단기실황으로 대체할 때와 같은 처리).
          rain_mm 이 없으면 base_rain(실시간 스냅샷의 rain)을 그대로 쓴다.
        - 통제 지점: 마지막으로 수집한 실제 통제(강우와 무관한 현재 사실) + closures(위도, 경도).
          closures 는 규칙 1 과 같이 반경 30m 안 구간을 통행 제외하고 이유 태그는 '도로 통제 (시나리오)'.
        """
        if rain_mm is not None:
            rain = scenario_rain(rain_mm)
        elif base_rain is not None:
            rain = dict(base_rain)
        else:
            raise ValueError("rain_mm 또는 base_rain 중 하나가 필요합니다")
        controls = [*self._last_controls, *closure_points(closures)]
        return build_risk_cache(self._get_static(), rain, controls, now or now_kst(), self.s,
                                scenario=True)

    # ---------- 내부 ----------
    def _get_static(self) -> StaticData:
        if self._static is None:
            loader = self.static_loader or (lambda: load_static(self.s.segments_path))
            self._static = loader()
        return self._static

    def _fetch_all(self, now: datetime) -> dict:
        """서울시 강우·방재 AWS·초단기실황·돌발 통제를 동시에 부른다 → {이름: 결과 또는 CollectorError}.

        한 출처가 제한 시간(collector_timeout_s)까지 늦어도 다른 출처를 기다리게 하지 않으므로
        서버가 깨어난 직후 첫 수집도 몇 초 안에 끝난다. 수집기 안의 예상 못 한 오류도 그 출처의 실패로만 본다.
        """
        c = self.collectors
        jobs = {
            "seoul": lambda: c.seoul(self.s, now=now),
            "aws": lambda: c.aws(self.s, now=now),
            "kma": lambda: c.kma(self.s, now=now),
            "incident": lambda: c.incident(self.s),
        }
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {name: pool.submit(job) for name, job in jobs.items()}
        out = {}
        for name, future in futures.items():
            try:
                out[name] = future.result()
            except CollectorError as e:
                out[name] = e
            except Exception as e:
                logger.exception("%s 수집기 오류", name)
                out[name] = CollectorError(f"{name} 수집기 오류: {type(e).__name__}")
        return out

    def _resolve_rain(self, now: datetime, fetched: Mapping) -> dict:
        """강우를 정하는 순서 (모듈 설명): 서울시 10분 → 방재 AWS 1시간 → 초단기실황·직전 관측값 중
        관측이 최근인 것 → 가정 강우. 어느 단계에서든 값이 정해지므로 강우가 없는 스냅샷은 만들지 않는다."""
        s = self.s
        fresh = timedelta(minutes=s.rain_delay_fallback_min)
        seoul, aws, kma = fetched["seoul"], fetched["aws"], fetched["kma"]

        if isinstance(seoul, CollectorError):
            logger.warning("서울시 강우 수집 실패: %s", seoul)
        elif self._last_normal is None or seoul.observed_at >= self._last_normal.observed_at:
            self._last_normal = seoul
        if isinstance(aws, CollectorError):
            logger.warning("방재 AWS 강우 수집 실패: %s", aws)
            aws = None
        elif now - aws.observed_at > fresh:
            logger.warning("방재 AWS 관측이 오래됨 (%s) → 사용 안 함", aws.observed_at)
            aws = None

        rain_15m = aws.rain_15m_mm if aws else None
        last = self._last_normal
        last_at = last.observed_at if last else None

        # 1. 서울시 10분 강우 (기본 출처, 1시간·3시간)
        if last is not None and now - last.observed_at <= fresh:
            return _rain(last.rain_1h_mm, last.rain_3h_mm, rain_15m, last_at, False, "seoul", last_at)
        # 2. 방재 AWS 1시간 강우 (분 자료라 실시간). 3시간 강우는 모름 → 규칙 2 는 1시간 72mm 조건만
        if aws is not None and aws.rain_1h_mm is not None:
            return _rain(aws.rain_1h_mm, None, rain_15m, aws.observed_at, False, "aws", last_at)

        # 3. 실시간 출처가 없으면 초단기실황·직전 관측값 중 관측 시각이 최근인 것 (같으면 초단기실황)
        candidates = []
        if isinstance(kma, CollectorError):
            logger.warning("초단기실황 대체 수집도 실패: %s", kma)
        elif now - kma.observed_at <= timedelta(minutes=s.rain_kma_valid_min):
            candidates.append((kma.observed_at, 1,
                               _rain(kma.rain_1h_mm, None, rain_15m, kma.observed_at, True, "kma", last_at)))
        prev = self._snapshot["rain"] if self._snapshot else None
        if prev is not None and prev["updated_at"] is not None:   # 가정·시나리오 값은 다시 쓰지 않음
            prev_at = datetime.fromisoformat(prev["updated_at"])
            if now - prev_at <= timedelta(minutes=s.rain_previous_max_min):
                candidates.append((prev_at, 0, _rain(prev["rain_1h_mm"], prev["rain_3h_mm"], rain_15m,
                                                     prev_at, True, "previous", last_at)))
        if candidates:
            return max(candidates, key=lambda c: (c[0], c[1]))[2]

        # 4. 모두 없음 (서버가 막 깨어났는데 모든 출처 실패, 또는 3시간 넘게 끊김) → 조심하는 쪽 가정
        logger.warning("강우 출처 모두 실패 → 시간당 %gmm 가정", s.rain_assumed_mm)
        return _rain(s.rain_assumed_mm, None, rain_15m, None, True, "assumed", last_at)

    def _resolve_controls(self, fetched) -> list:
        if isinstance(fetched, CollectorError):
            # 통제 정보는 놓치면 위험하므로 실패 시 직전 목록을 유지
            logger.warning("돌발 통제 정보 수집 실패 → 직전 %d건 유지: %s", len(self._last_controls), fetched)
        else:
            self._last_controls = fetched
        return self._last_controls

    def _next_interval(self, rain: dict) -> int:
        if rain["source"] not in REALTIME_SOURCES:   # 초단기실황·직전 값·가정이면 곧 다시 수집
            return self.s.collect_interval_retry_min
        rate = max(rain["rain_1h_mm"], (rain["rain_15m_mm"] or 0.0) * 4)
        if rate >= self.s.rain_detect_mm_per_h:
            return self.s.collect_interval_rain_min
        return self.s.collect_interval_normal_min


def build_risk_cache(
    static: StaticData,
    rain: Mapping,
    controls: Iterable[ControlPoint],
    now: datetime,
    s: Settings = settings,
    scenario: bool = False,
) -> dict:
    """정적 데이터 + 강우 + 통제 지점 → 스냅샷 (get_snapshot() 과 같은 모양). 순수 함수.

    rain: _rain() / scenario_rain() 모양 {rain_1h_mm, rain_3h_mm, rain_15m_mm, updated_at, delayed,
          source, last_normal_at} (시각은 datetime, ISO 문자열 또는 None)
    scenario: 가정(rain_mm·closures)이 들어간 계산이면 True → 응답의 scenario 표시
    실제 강남역 데이터에서 강우 값 하나 계산에 약 30ms → API 요청마다 불러도 된다.
    """
    controls = list(controls)
    risk = compute_risks(static.factors, rain["rain_1h_mm"], rain["rain_15m_mm"], s)
    ex1_by_kind = {   # 이유 태그에 통제 종류를 적기 위해 종류별로 계산
        kind: rule1_excluded(static.gdf, [(c.x, c.y) for c in controls if c.kind == kind], s)
        for kind in sorted({c.kind for c in controls})
    }
    ex2 = rule2_excluded(static.factors, rain["rain_1h_mm"], rain["rain_3h_mm"], s)
    # 저지대 태그는 L 이 실제로 위험도에 들어갈 때만 (침수예보 강우 55mm 를 넘을 때)
    lowland_active = activations(rain["rain_1h_mm"], rain["rain_15m_mm"], s)["L"] > 0
    excluded = ex2.union(*ex1_by_kind.values())
    return {
        "risk": risk,
        "excluded": excluded,
        "reasons": _reasons(static, risk, ex1_by_kind, ex2, lowland_active),
        "rain": {**rain, "updated_at": _iso(rain["updated_at"]),
                 "last_normal_at": _iso(rain["last_normal_at"])},
        "control_points": [
            {"lng": c.lng, "lat": c.lat, "kind": c.kind, "message": c.message} for c in controls
        ],
        "computed_at": _iso(now),
        "scenario": scenario,
    }


def _reasons(static, risk, ex1_by_kind, ex2, lowland_active: bool = True) -> dict[int, list[str]]:
    """위험도 > 0 이거나 통행 제외인 구간의 이유 태그 (정적 요인 → 도로 통제 → 침수경보 순)"""
    out = {}
    for sid in set(risk).union(ex2, *ex1_by_kind.values()):
        tags = reasons(**static.info.get(sid, {}), L_active=lowland_active)
        tags += [f"도로 통제 ({kind})" for kind, segs in ex1_by_kind.items() if sid in segs]
        if sid in ex2:
            tags.append(RULE2_REASON)
        if tags:
            out[sid] = tags
    return out


def scenario_rain(rain_mm: float) -> dict:
    """시연용 강우: 1시간 강우만 알고 3시간·15분은 모름. 관측 시각이 없으므로 updated_at 은 None."""
    return _rain(rain_mm, None, None, None, False, "scenario", None)


def closure_points(closures: Iterable[tuple[float, float]]) -> list[ControlPoint]:
    """시나리오 통제 (위도, 경도) → 규칙 1 통제 지점 (EPSG:5186 좌표로 변환)"""
    out = []
    for lat, lng in closures:
        x, y = to_xy(lat, lng)
        out.append(ControlPoint(x, y, lng, lat, CLOSURE_KIND, "시나리오 통제"))
    return out


def is_scenario(snapshot: Mapping) -> bool:
    """가정(rain_mm·closures)이 들어간 스냅샷인지. 실시간 스냅샷에는 False"""
    return bool(snapshot.get("scenario"))


def source_label(source: str, rain_1h_mm: float) -> str:
    """화면에 그대로 쓸 강우 출처 문구"""
    if source == "assumed":
        return f"실시간 강우 미확인 · 시간당 {rain_1h_mm:g}mm 가정"
    return SOURCE_LABELS.get(source, source)


def _rain(r1h, r3h, r15m, updated_at, delayed, source, last_normal_at) -> dict:
    return {
        "rain_1h_mm": float(r1h), "rain_3h_mm": r3h, "rain_15m_mm": r15m,
        "updated_at": updated_at, "delayed": delayed, "source": source,
        "source_label": source_label(source, float(r1h)), "assumed": source == "assumed",
        "last_normal_at": last_normal_at,
    }


def _iso(t: datetime | str | None) -> str | None:
    """datetime → ISO 문자열. 이미 문자열(실시간 스냅샷의 rain 을 다시 쓸 때)이면 그대로"""
    if t is None or isinstance(t, str):
        return t
    return t.isoformat(timespec="seconds")


def is_data_unavailable(snapshot: Mapping | None) -> bool:
    """강우를 쓸 수 없으면 True → 503 DATA_UNAVAILABLE.

    강우는 출처 순서의 마지막(가정)까지 항상 정해지므로 스냅샷 자체가 없을 때만 True:
    SCHEDULER_ENABLED=false(수집하지 않는 개발·시연 모드)에서 실시간 요청을 받았거나,
    정적 데이터를 못 읽는 등 서버 오류로 요청 중 수집(ensure_snapshot)까지 실패한 경우.
    """
    return not snapshot


# ---------- 모듈 단위 함수 (스케줄러·API 가 쓰는 약속된 인터페이스) ----------
_cache = RiskCache()


def update_risk_cache() -> int:
    return _cache.update()


def get_snapshot() -> dict | None:
    return _cache.get_snapshot()


def ensure_snapshot() -> dict | None:
    """API 가 쓰는 최신 스냅샷. 없거나 오래됐으면 그 자리에서 수집 (RiskCache.ensure_snapshot)"""
    return _cache.ensure_snapshot()


def build_scenario(
    rain_mm: float | None = None,
    closures: Iterable[tuple[float, float]] = (),
    base_rain: Mapping | None = None,
) -> dict:
    """시나리오 스냅샷 (/api/route 본문·/api/risk-layer 쿼리의 rain_mm·closures)"""
    return _cache.scenario(rain_mm, closures, base_rain)


def get_static() -> StaticData:
    """캐시가 읽어 둔 정적 데이터 (segments.gpkg). /api/risk-layer 가 구간 모양을 그릴 때 재사용"""
    return _cache._get_static()
