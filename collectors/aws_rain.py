"""방재 AWS 15분·1시간 강우 (기상청 API허브 nph-aws2_min, 매분 자료의 RN-15m·RN-60m 열).

- RN-15m: 침수예보 강우 조건 O_H(15분 20mm 이상) 판단. 실패하면 None 으로 두고 1시간 55mm 조건만 쓴다.
- RN-60m: 서울시 10분 강우가 없을 때 쓰는 두 번째 1시간 강우 출처 (분 자료라 보통 1~2분 늦음).
  열이 없거나 결측(-99)이면 None.

2026-11-11 live 확인: RN-15m 열과 지점 400(강남)·401(서초)이 있다 (AWS_STATIONS).
2026-12-01 live 확인: 같은 응답에 RN-60m 열이 있고 400·401 모두 값이 온다 (관측 시각이 1~2분 전).
응답(help=1)에는 '#  RN-15m : 15분 누적 강수량 (mm)' 같은 설명 줄도 있으므로,
열 이름 줄은 YYMMDDHHMI·STN·RN-15m 이 모두 들어 있는 줄로 찾는다.
"""

from dataclasses import dataclass
from datetime import datetime

from app.config import Settings, settings
from collectors.common import KST, CollectorError, http_get, is_live, now_kst, read_fixture

URL = "https://apihub.kma.go.kr/api/typ01/cgi-bin/url/nph-aws2_min"
FIXTURE = "aws_min.txt"
COLUMN = "RN-15m"
COLUMN_1H = "RN-60m"
HEADER_KEYS = {"YYMMDDHHMI", "STN", COLUMN}  # 열 이름 줄에만 함께 나오는 이름들


@dataclass(frozen=True)
class AwsRain:
    rain_15m_mm: float
    observed_at: datetime
    rain_1h_mm: float | None = None   # RN-60m (대상 지점 중 큰 값). 열이 없거나 모두 결측이면 None


def _value(row: dict, column: str) -> float | None:
    """열 값. 열이 없거나 숫자가 아니거나 결측(-99 등 음수)이면 None"""
    try:
        v = float(row[column])
    except (KeyError, ValueError):
        return None
    return v if v >= 0 else None


def parse(text: str, stations: list[str]) -> AwsRain:
    """주석(#) 줄의 열 이름에서 RN-15m·RN-60m 위치를 찾고, 대상 지점 중 가장 큰 값을 쓴다
    (서울시 강우가 서초구청·강남구청 중 큰 값을 쓰는 것과 같은 규칙)."""
    header: list[str] | None = None
    best: tuple[float, datetime] | None = None
    best_1h: float | None = None
    for line in text.splitlines():
        if line.startswith("#"):
            cols = line.lstrip("#").split()
            if HEADER_KEYS <= set(cols):   # 설명 줄('#  RN-15m : ...')은 건너뛴다
                header = cols
            continue
        parts = line.split()
        if not parts or header is None or len(parts) < len(header):
            continue
        row = dict(zip(header, parts, strict=False))
        if row.get("STN") not in stations:
            continue
        v = _value(row, COLUMN)
        try:
            t = datetime.strptime(row["YYMMDDHHMI"], "%Y%m%d%H%M").replace(tzinfo=KST)
        except (KeyError, ValueError):
            continue
        if v is None:   # 15분 값이 결측인 지점은 쓰지 않는다
            continue
        if best is None or v > best[0]:
            best = (v, t)
        v1h = _value(row, COLUMN_1H)
        if v1h is not None and (best_1h is None or v1h > best_1h):
            best_1h = v1h
    if header is None:
        raise CollectorError(f"AWS 응답에서 {COLUMN} 열을 찾지 못했습니다: {text[:200]}")
    if best is None:
        raise CollectorError(f"AWS 지점 {stations} 의 관측값이 없습니다")
    return AwsRain(best[0], best[1], best_1h)


def fetch(s: Settings = settings, now: datetime | None = None) -> AwsRain:
    stations = s.aws_station_list
    if is_live(s):
        if not s.kma_apihub_key:
            raise CollectorError("KMA_APIHUB_KEY 가 없습니다")
        params = {"stn": 0, "disp": 0, "help": 1, "authKey": s.kma_apihub_key}
        return parse(http_get(URL, params), stations)

    rain = parse(read_fixture(FIXTURE), stations)
    return AwsRain(rain.rain_15m_mm, (now or now_kst()).replace(second=0, microsecond=0), rain.rain_1h_mm)
