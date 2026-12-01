"""위험도 캐시: 가짜 수집기 + 작은 정적 데이터로 스냅샷 모양과 강우 출처 순서를 확인"""

import threading
import time
from datetime import datetime, timedelta

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from app.config import Settings
from collectors.aws_rain import AwsRain
from collectors.common import KST, CollectorError
from collectors.its_control import ControlPoint
from collectors.kma_ultra import KmaRain
from collectors.seoul_rain import SeoulRain
from risk.cache import (
    CLOSURE_KIND,
    RULE2_REASON,
    Collectors,
    RiskCache,
    StaticData,
    build_risk_cache,
    closure_points,
    is_data_unavailable,
    is_scenario,
    scenario_rain,
)
from routing.astar import find_route
from routing.graph import build_graph
from routing.locate import to_lnglat

S = Settings(_env_file=None)
NOW = datetime(2026, 11, 9, 20, 0, tzinfo=KST)


def static():
    # 1: 침수흔적 구간 / 2: 침수흔적 있는 지하보도 / 3: 아무 요인 없음
    factors = {1: {"H": 1.0, "U": 0}, 2: {"H": 0.5, "U": 1}, 3: {"H": 0.0, "U": 0}}
    info = {
        1: {"H": 1.0, "H_count": 2, "H_years": "2011,2022", "U": 0, "U_reason": ""},
        2: {"H": 0.5, "H_count": 1, "H_years": "2022", "U": 1, "U_reason": "지하보도"},
        3: {"H": 0.0, "H_count": 0, "H_years": "", "U": 0, "U_reason": ""},
    }
    gdf = gpd.GeoDataFrame(
        {"segment_id": [1, 2, 3]},
        geometry=[LineString([(0, 0), (25, 0)]), LineString([(25, 0), (50, 0)]),
                  LineString([(0, 0), (0, 25)])],
        crs="EPSG:5186",
    )
    return StaticData(factors, info, gdf)


class Fake:
    """수집기 응답을 테스트마다 바꿔 끼우는 가짜. None 이면 CollectorError."""

    def __init__(self, seoul=None, kma=None, aws=None, its=()):
        self.seoul_v, self.kma_v, self.aws_v, self.its_v = seoul, kma, aws, its

    def _ret(self, v):
        if v is None:
            raise CollectorError("응답 없음")
        return v

    def collectors(self):
        return Collectors(
            seoul=lambda s, now: self._ret(self.seoul_v),
            kma=lambda s, now: self._ret(self.kma_v),
            aws=lambda s, now: self._ret(self.aws_v),
            incident=lambda s: self._ret(self.its_v),
        )


def make(fake):
    return RiskCache(S, static_loader=static, collectors=fake.collectors())


def seoul(r1h, r3h=None, ago_min=0):
    return SeoulRain(r1h, r3h if r3h is not None else r1h, NOW - timedelta(minutes=ago_min))


def test_snapshot_none_before_first_update():
    cache = make(Fake(seoul=seoul(0)))
    assert cache.get_snapshot() is None
    assert is_data_unavailable(None)


def test_no_rain_normal_interval_and_zero_risk():
    cache = make(Fake(seoul=seoul(0)))
    assert cache.update(NOW) == 30
    snap = cache.get_snapshot()
    assert snap["risk"] == {} and snap["excluded"] == set() and snap["reasons"] == {}
    assert snap["rain"]["delayed"] is False and snap["rain"]["source"] == "seoul"
    assert snap["rain"]["source_label"] == "서울시 강우량계" and snap["rain"]["assumed"] is False
    assert not is_data_unavailable(snap)


def test_rain_risk_reasons_and_rain_interval():
    cache = make(Fake(seoul=seoul(60, 80), aws=AwsRain(5.0, NOW)))
    assert cache.update(NOW) == 10
    snap = cache.get_snapshot()
    assert snap["risk"][1] == pytest.approx(0.85)       # H=1, 60mm → 제안서 예시
    assert 3 not in snap["risk"]                         # 요인 없는 구간은 생략
    assert snap["reasons"][1] == ["침수흔적 2회 (2011·2022)"]
    assert snap["reasons"][2] == ["침수흔적 1회 (2022)", "지하보도"]
    assert snap["excluded"] == set()                     # 60mm·3h 80mm → 침수경보 기준 미충족
    assert snap["rain"]["rain_15m_mm"] == 5.0


def test_snapshot_feeds_find_route():
    # 스냅샷의 risk·excluded 를 find_route 에 그대로 넣을 수 있어야 함
    cache = make(Fake(seoul=seoul(80)))
    cache.update(NOW)
    snap = cache.get_snapshot()
    G = build_graph(
        [{"segment_id": 1, "u": 1, "v": 2, "length": 25}, {"segment_id": 2, "u": 2, "v": 3, "length": 25}],
        [{"node_id": 1, "x": 0, "y": 0}, {"node_id": 2, "x": 25, "y": 0}, {"node_id": 3, "x": 50, "y": 0}],
    )
    assert 2 in snap["excluded"]                         # 72mm 이상 → 지하보도 통행 제외
    assert find_route(G, 1, 2, alpha=2, risk=snap["risk"], excluded=snap["excluded"]) is not None
    assert find_route(G, 1, 3, alpha=2, risk=snap["risk"], excluded=snap["excluded"]) is None


def test_rule2_underground_excluded_with_reason():
    cache = make(Fake(seoul=seoul(55, 95)))              # 1h 50 이상 & 3h 90 이상
    cache.update(NOW)
    snap = cache.get_snapshot()
    assert snap["excluded"] == {2}
    assert snap["reasons"][2][-1] == RULE2_REASON


def test_rule1_control_point():
    cp = ControlPoint(x=-20, y=10, lng=127.0, lat=37.5, kind="땅꺼짐", message="싱크홀")
    cache = make(Fake(seoul=seoul(0), its=[cp]))
    cache.update(NOW)
    snap = cache.get_snapshot()
    assert snap["excluded"] == {1, 3}                    # (-20,10) 에서 구간 1 은 22m·3 은 20m·2 는 46m
    assert snap["reasons"][3] == ["도로 통제 (땅꺼짐)"]
    assert snap["control_points"][0]["kind"] == "땅꺼짐"


def test_its_failure_keeps_previous_controls():
    fake = Fake(seoul=seoul(0), its=[ControlPoint(-20, 10, 127.0, 37.5, "전면통제", "")])
    cache = make(fake)
    cache.update(NOW)
    fake.its_v = None                                    # 다음 수집 실패
    cache.update(NOW + timedelta(minutes=10))
    assert cache.get_snapshot()["excluded"] == {1, 3}


def test_seoul_delayed_falls_back_to_kma():
    # 서울시 마지막 관측이 25분 전 → 초단기실황 RN1 대체, delayed
    # (방재 AWS 도 실패) → 실시간 출처가 없으므로 다음 수집은 3분 뒤
    cache = make(Fake(seoul=seoul(10, ago_min=25), kma=KmaRain(60.0, NOW - timedelta(minutes=50))))
    assert cache.update(NOW) == 3
    snap = cache.get_snapshot()
    rain = snap["rain"]
    assert rain["delayed"] is True and rain["source"] == "kma" and rain["source_label"] == "기상청 초단기실황"
    assert rain["rain_1h_mm"] == 60.0 and rain["rain_3h_mm"] is None
    assert snap["risk"][1] == pytest.approx(0.85)
    assert not is_data_unavailable(snap)


def test_seoul_20min_is_still_normal():
    cache = make(Fake(seoul=seoul(10, ago_min=20), kma=KmaRain(60.0, NOW)))
    cache.update(NOW)
    assert cache.get_snapshot()["rain"]["source"] == "seoul"


def test_seoul_down_over_60min_keeps_using_kma():
    # 예전 규칙은 서울시가 60분 넘게 끊기면 503 이었다 → 이제 초단기실황 값을 계속 쓴다
    fake = Fake(seoul=seoul(10))
    cache = make(fake)
    cache.update(NOW)
    fake.seoul_v = None                                  # 이후 서울시 수집이 계속 실패
    later = NOW + timedelta(minutes=61)
    fake.kma_v = KmaRain(12.0, later - timedelta(minutes=41))   # 정시 관측 (약 40분 뒤 올라옴)
    cache.update(later)
    snap = cache.get_snapshot()
    assert snap["rain"]["source"] == "kma" and snap["rain"]["rain_1h_mm"] == 12.0
    assert snap["rain"]["last_normal_at"] == NOW.isoformat()
    assert not is_data_unavailable(snap)


def test_all_rain_sources_fail_reuses_previous():
    fake = Fake(seoul=seoul(40))
    cache = make(fake)
    cache.update(NOW)
    fake.seoul_v = None
    cache.update(NOW + timedelta(minutes=30))            # 서울시·초단기실황 모두 실패
    rain = cache.get_snapshot()["rain"]
    assert rain["source"] == "previous" and rain["delayed"] is True and rain["rain_1h_mm"] == 40.0


def test_no_data_at_all_assumes_rain():
    # 서버가 막 깨어났는데 모든 출처가 실패 → 0mm 가 아니라 가정 강우(50mm)로, 가정이라고 표시
    cache = make(Fake())
    assert cache.update(NOW) == 3
    snap = cache.get_snapshot()
    rain = snap["rain"]
    assert rain["source"] == "assumed" and rain["assumed"] is True and rain["delayed"] is True
    assert rain["rain_1h_mm"] == S.rain_assumed_mm == 50.0 and rain["updated_at"] is None
    assert rain["source_label"] == "실시간 강우 미확인 · 시간당 50mm 가정"
    assert snap["risk"][1] == pytest.approx(0.85)       # 과거 침수 구간을 '고위험'으로 보고 피함
    assert snap["excluded"] == set()                     # 72mm 미만 → 지하 통행 제외는 없음
    assert not is_data_unavailable(snap)


def test_old_aws_ignored_and_15m_override():
    # 15분 20mm 이상(O_H) 이면 1시간 강우가 적어도 H=1 구간 0.85
    cache = make(Fake(seoul=seoul(10), aws=AwsRain(22.0, NOW)))
    cache.update(NOW)
    assert cache.get_snapshot()["risk"][1] == pytest.approx(0.85)
    # 오래된 AWS 값은 쓰지 않음
    cache = make(Fake(seoul=seoul(10), aws=AwsRain(22.0, NOW - timedelta(minutes=30))))
    cache.update(NOW)
    snap = cache.get_snapshot()
    assert snap["rain"]["rain_15m_mm"] is None and 1 not in snap["risk"]


# ---------- 강우 출처 순서: 서울시 → 방재 AWS → 초단기실황·직전 값 → 가정 ----------
def aws(r15m=0.0, r1h=None, ago_min=0):
    return AwsRain(r15m, NOW - timedelta(minutes=ago_min), r1h)


def test_aws_1h_when_seoul_fails():
    cache = make(Fake(aws=aws(5.0, 30.0), kma=KmaRain(60.0, NOW - timedelta(minutes=50))))
    assert cache.update(NOW) == 10                       # 실시간 출처 · 비 → 10분 주기
    rain = cache.get_snapshot()["rain"]
    assert rain["source"] == "aws" and rain["source_label"] == "기상청 방재 AWS"
    assert rain["rain_1h_mm"] == 30.0 and rain["rain_3h_mm"] is None and rain["rain_15m_mm"] == 5.0
    assert rain["delayed"] is False and rain["updated_at"] == NOW.isoformat()


def test_aws_1h_when_seoul_stale_but_seoul_preferred_when_fresh():
    cache = make(Fake(seoul=seoul(10, ago_min=25), aws=aws(0.0, 12.0)))
    cache.update(NOW)
    assert cache.get_snapshot()["rain"]["source"] == "aws"
    cache = make(Fake(seoul=seoul(10), aws=aws(0.0, 12.0)))
    cache.update(NOW)
    rain = cache.get_snapshot()["rain"]
    assert rain["source"] == "seoul" and rain["rain_1h_mm"] == 10.0


def test_aws_without_fresh_1h_falls_through_to_kma():
    kma = KmaRain(60.0, NOW - timedelta(minutes=50))
    cache = make(Fake(aws=aws(5.0, None), kma=kma))      # RN-60m 없음 → 15분 값만 씀
    cache.update(NOW)
    rain = cache.get_snapshot()["rain"]
    assert rain["source"] == "kma" and rain["rain_15m_mm"] == 5.0
    cache = make(Fake(aws=aws(5.0, 30.0, ago_min=30), kma=kma))   # 30분 전 관측 → 쓰지 않음
    cache.update(NOW)
    rain = cache.get_snapshot()["rain"]
    assert rain["source"] == "kma" and rain["rain_15m_mm"] is None


def test_freshest_of_kma_and_previous():
    fake = Fake(seoul=seoul(40))
    cache = make(fake)
    cache.update(NOW)                                    # 직전 관측: NOW 서울시 40mm
    fake.seoul_v = None
    fake.kma_v = KmaRain(10.0, NOW - timedelta(minutes=20))       # 직전 값보다 오래된 관측
    cache.update(NOW + timedelta(minutes=30))
    rain = cache.get_snapshot()["rain"]
    assert rain["source"] == "previous" and rain["rain_1h_mm"] == 40.0
    assert rain["source_label"] == "직전 관측값" and rain["updated_at"] == NOW.isoformat()
    fake.kma_v = KmaRain(10.0, NOW + timedelta(minutes=10))       # 직전 값보다 최근 관측
    cache.update(NOW + timedelta(minutes=33))
    assert cache.get_snapshot()["rain"]["source"] == "kma"


def test_old_values_are_not_used():
    fake = Fake(seoul=seoul(40))
    cache = make(fake)
    cache.update(NOW)
    fake.seoul_v = None
    cache.update(NOW + timedelta(minutes=180))           # 직전 관측 180분 → 아직 씀
    assert cache.get_snapshot()["rain"]["source"] == "previous"
    cache.update(NOW + timedelta(minutes=181))           # 180분 넘음 → 가정
    assert cache.get_snapshot()["rain"]["source"] == "assumed"
    cache = make(Fake(kma=KmaRain(60.0, NOW - timedelta(minutes=121))))   # 초단기실황 120분 넘음
    cache.update(NOW)
    assert cache.get_snapshot()["rain"]["source"] == "assumed"


def test_assumed_rain_is_not_reused_as_previous():
    fake = Fake()
    cache = make(fake)
    cache.update(NOW)
    cache.update(NOW + timedelta(minutes=3))
    assert cache.get_snapshot()["rain"]["source"] == "assumed"   # 가정 값을 '직전 관측값'으로 쓰지 않음
    fake.seoul_v = SeoulRain(0.0, 0.0, NOW + timedelta(minutes=6))
    assert cache.update(NOW + timedelta(minutes=6)) == 30        # 서울시가 돌아오면 바로 평소대로
    assert cache.get_snapshot()["rain"]["source"] == "seoul"


def test_unexpected_collector_error_is_only_that_source_failing():
    def broken(s, now):
        raise ValueError("응답 모양이 바뀜")

    collectors = Fake(aws=aws(0.0, 7.0)).collectors()
    collectors.seoul = broken
    cache = RiskCache(S, static_loader=static, collectors=collectors)
    cache.update(NOW)                                    # 예외가 밖으로 나오지 않음
    assert cache.get_snapshot()["rain"]["source"] == "aws"


def test_sources_are_called_at_the_same_time():
    # 출처마다 0.3초 걸려도 차례로 부르지 않으므로 한 번 갱신이 약 0.3초 (차례로면 1.2초)
    def slow(value):
        def f(*args, **kwargs):
            time.sleep(0.3)
            return value
        return f

    collectors = Collectors(seoul=slow(seoul(0)), kma=slow(KmaRain(0.0, NOW)), aws=slow(aws()),
                            incident=slow([]))
    cache = RiskCache(S, static_loader=static, collectors=collectors)
    cache._get_static()
    t0 = time.monotonic()
    cache.update(NOW)
    assert time.monotonic() - t0 < 0.9


# ---------- ensure_snapshot: 서버가 막 깨어났을 때 요청 중 수집 ----------
def counting_cache(delay=0.0):
    calls = []

    def seoul_fetch(s, now):
        calls.append(now)
        time.sleep(delay)
        return seoul(0)

    collectors = Fake().collectors()
    collectors.seoul = seoul_fetch
    return RiskCache(S, static_loader=static, collectors=collectors), calls


def test_ensure_snapshot_collects_once_for_concurrent_requests():
    cache, calls = counting_cache(delay=0.2)
    results = []
    threads = [threading.Thread(target=lambda: results.append(cache.ensure_snapshot(NOW))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1                               # 다섯 요청이 동시에 와도 한 번만 수집
    assert len(results) == 5 and all(r is results[0] for r in results) and results[0] is not None


def test_ensure_snapshot_refreshes_only_old_snapshot():
    cache, calls = counting_cache()
    cache.update(NOW)
    assert cache.ensure_snapshot(NOW + timedelta(minutes=10)) is cache.get_snapshot()
    assert len(calls) == 1                               # 35분 안 → 그대로
    cache.ensure_snapshot(NOW + timedelta(minutes=36))   # 스케줄러가 멈춘 듯 오래됨 → 다시 수집
    assert len(calls) == 2


def test_ensure_snapshot_none_only_when_update_breaks():
    def broken_static():
        raise RuntimeError("segments.gpkg 를 읽을 수 없음")

    cache = RiskCache(S, static_loader=broken_static, collectors=Fake(seoul=seoul(0)).collectors())
    assert cache.ensure_snapshot(NOW) is None            # 예외 대신 None → API 는 503


# ---------- build_risk_cache · rain_mm 시나리오 ----------
def test_build_risk_cache_pure_function():
    snap = build_risk_cache(static(), scenario_rain(80), [], NOW, S, scenario=True)
    assert snap["risk"][1] == pytest.approx(0.85) and 3 not in snap["risk"]
    assert snap["excluded"] == {2}                       # 80mm ≥ 72mm → 침수흔적 있는 지하보도
    assert snap["reasons"][2][-1] == RULE2_REASON
    assert snap["rain"] == {"rain_1h_mm": 80.0, "rain_3h_mm": None, "rain_15m_mm": None, "updated_at": None,
                            "delayed": False, "source": "scenario", "source_label": "시나리오 강우",
                            "assumed": False, "last_normal_at": None}
    assert is_scenario(snap) and snap["computed_at"] == NOW.isoformat()
    assert not is_scenario(build_risk_cache(static(), scenario_rain(80), [], NOW, S))   # 기본은 실시간


def test_update_and_scenario_share_the_same_calculation():
    # 초단기실황 대체(3h·15m 모름)와 rain_mm 시나리오는 강우 입력이 같으므로 결과도 같아야 한다
    cache = make(Fake(kma=KmaRain(75.0, NOW)))
    cache.update(NOW)
    live, scen = cache.get_snapshot(), cache.scenario(75.0, now=NOW)
    assert live["rain"]["source"] == "kma" and is_scenario(scen) and not is_scenario(live)
    for key in ("risk", "excluded", "reasons"):
        assert live[key] == scen[key]


def test_scenario_3h_unknown_only_72mm_rule():
    cache = make(Fake(seoul=seoul(60, 95)))              # 실시간: 1h 60 & 3h 95 → 규칙 2 충족
    cache.update(NOW)
    assert cache.get_snapshot()["excluded"] == {2}
    assert cache.scenario(60, now=NOW)["excluded"] == set()  # 시나리오: 3h 모름 → 72mm 조건만
    assert cache.scenario(72, now=NOW)["excluded"] == {2}


def test_scenario_applies_latest_controls_and_keeps_cache():
    cp = ControlPoint(x=-20, y=10, lng=127.0, lat=37.5, kind="땅꺼짐", message="싱크홀")
    cache = make(Fake(seoul=seoul(0), its=[cp]))
    cache.update(NOW)
    before = cache.get_snapshot()
    scen = cache.scenario(80, now=NOW)
    assert scen["excluded"] == {1, 2, 3}                 # 규칙 1(구간 1·3) ∪ 규칙 2(구간 2)
    assert scen["reasons"][3] == ["도로 통제 (땅꺼짐)"]
    assert scen["control_points"][0]["kind"] == "땅꺼짐"
    assert cache.get_snapshot() is before and before["excluded"] == {1, 3}   # 캐시는 그대로


def test_scenario_before_first_update():
    cache = make(Fake())
    scen = cache.scenario(60, now=NOW)
    assert scen["risk"][1] == pytest.approx(0.85) and scen["control_points"] == []
    assert cache.get_snapshot() is None


# ---------- closures 통제 시나리오 ----------
def latlng(x, y):
    """미터 좌표(EPSG:5186) → (위도, 경도). 가상 구간 근처에 시나리오 통제 지점을 찍기 위해"""
    lng, lat = to_lnglat(x, y)
    return lat, lng


def test_closure_points_convert_to_meters():
    cp = closure_points([latlng(-20, 10)])[0]
    assert (cp.x, cp.y) == (pytest.approx(-20, abs=0.1), pytest.approx(10, abs=0.1))
    assert cp.kind == CLOSURE_KIND


def test_closures_exclude_like_rule1_and_keep_cache():
    cache = make(Fake(seoul=seoul(0)))
    cache.update(NOW)
    before = cache.get_snapshot()
    scen = cache.scenario(0, [latlng(-20, 10)], now=NOW)   # (-20,10): 구간 1 은 22m·3 은 20m·2 는 46m
    assert scen["excluded"] == {1, 3}
    assert scen["reasons"][3] == ["도로 통제 (시나리오)"]
    assert scen["control_points"][-1]["kind"] == "시나리오" and is_scenario(scen)
    assert cache.get_snapshot() is before and before["excluded"] == set()   # 캐시는 그대로


def test_closures_add_to_real_controls():
    cp = ControlPoint(x=50, y=10, lng=127.0, lat=37.5, kind="전면통제", message="")   # 구간 2 만 (10m)
    cache = make(Fake(seoul=seoul(0), its=[cp]))
    cache.update(NOW)
    scen = cache.scenario(0, [latlng(-20, 10)], now=NOW)
    assert scen["excluded"] == {1, 2, 3}
    assert scen["reasons"][2] == ["침수흔적 1회 (2022)", "지하보도", "도로 통제 (전면통제)"]


def test_closures_only_use_live_rain():
    # rain_mm 없이 closures 만 → 실시간 강우(3시간 강우 포함)를 그대로 써서 규칙 2 도 실제 조건으로
    cache = make(Fake(seoul=seoul(55, 95)))                 # 1h 55 & 3h 95 → 규칙 2 충족
    cache.update(NOW)
    live = cache.get_snapshot()
    scen = cache.scenario(closures=[latlng(-20, 10)], base_rain=live["rain"], now=NOW)
    assert scen["excluded"] == {1, 2, 3}                    # closures(1·3) ∪ 규칙 2(2)
    assert scen["rain"] == live["rain"]                     # 관측 시각·3시간 강우까지 실시간 그대로
    assert is_scenario(scen)


def test_scenario_needs_rain():
    with pytest.raises(ValueError):
        make(Fake()).scenario(closures=[latlng(0, 0)])


@pytest.mark.skipif(not __import__("pathlib").Path(S.segments_path).exists(), reason="segments.gpkg 없음")
def test_real_segments_with_fixtures():
    # 실제 강남역 보행망 + 샘플 응답 (1h 49.5mm, 15분 21.5mm, 강남역 사거리 전면통제)
    cache = RiskCache(S)
    assert cache.update() == 10
    snap = cache.get_snapshot()
    assert len(snap["risk"]) > 1000
    assert snap["excluded"]                              # 전면통제 지점 반경 30m
    assert all(sid in snap["reasons"] for sid in snap["excluded"])
    assert snap["rain"]["source"] == "seoul" and not is_data_unavailable(snap)
