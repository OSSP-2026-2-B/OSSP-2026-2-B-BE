"""수집기: 녹화된 샘플 응답(fixture)만으로 응답 해석·집계 규칙을 확인 (실제 API 호출 없음)"""

import json
from datetime import datetime

import pytest

from app.config import Settings
from collectors import aws_rain, its_control, kma_ultra, seoul_incident, seoul_rain
from collectors.common import KST, CollectorError, read_fixture

S = Settings(_env_file=None)
LIVE = Settings(_env_file=None, collector_mode="live")
NOW = datetime(2026, 11, 9, 14, 23, tzinfo=KST)


# ---------- 서울시 10분 강우 ----------
def row(name, mm, time):
    """실제 응답과 같은 모양의 한 행 (2026-11-11 live 확인)"""
    return {"RF_CD": 9999.0, "RF_NM": name, "GU_CD": 124.0, "GU_NM": "서초구",
            "RN_10M": mm, "DATA_CLCT_TM": time}


def test_seoul_fixture_max_of_gauge_sums():
    rows = seoul_rain.parse_rows(read_fixture(seoul_rain.FIXTURE))
    rain = seoul_rain.aggregate(rows, ["서초구청", "강남구청"])
    # 서초구청(1h 49.5) · 강남구청(1h 47.0) 중 큰 값. 대상 밖 '방배2동'(10분 20mm) 은 무시
    assert rain.rain_1h_mm == pytest.approx(49.5)
    assert rain.rain_3h_mm == pytest.approx(85.5)
    assert rain.observed_at == datetime(2026, 10, 28, 20, 0, tzinfo=KST)


def test_seoul_window_and_missing_values():
    rows = [
        row("A", "5", "2026-10-28 20:00"),
        row("A", "3", "2026-10-28 19:10"),   # 50분 전: 1h 포함
        row("A", "7", "2026-10-28 19:00"),   # 60분 전: 제외
        row("A", "-1", "2026-10-28 19:50"),  # 결측
        row("A", "", "2026-10-28 19:40"),
        row("A", None, "2026-10-28 19:30"),
    ]
    rain = seoul_rain.aggregate(rows, ["A"])
    assert rain.rain_1h_mm == 8.0
    assert rain.rain_3h_mm == 15.0


def test_seoul_takes_larger_gauge_sum_not_sum_of_both():
    # 두 강우량계의 수집 시각이 1분 어긋나도 서로 더하지 않는다 (A 1h 12, B 1h 18 → 18)
    a_times = ["14:00", "14:10", "14:20", "14:30", "14:40", "14:50"]
    b_times = ["13:59", "14:09", "14:19", "14:29", "14:39", "14:49"]
    rows = [row("A", "2", f"2026-11-11 {hm}") for hm in a_times]
    rows += [row("B", "3", f"2026-11-11 {hm}") for hm in b_times]
    rain = seoul_rain.aggregate(rows, ["A", "B"])
    assert rain.observed_at == datetime(2026, 11, 11, 14, 50, tzinfo=KST)
    assert rain.rain_1h_mm == 18.0


def test_seoul_stale_gauge_left_out():
    # B 는 2시간 전에 끊김 → 최근 1시간에는 A 만, 3시간에는 B 의 옛 값도 들어간다
    rows = [row("A", "1", "2026-11-11 15:00"), row("B", "30", "2026-11-11 13:00")]
    rain = seoul_rain.aggregate(rows, ["A", "B"])
    assert rain.rain_1h_mm == 1.0
    assert rain.rain_3h_mm == 30.0


def test_seoul_errors():
    with pytest.raises(CollectorError):
        seoul_rain.parse_rows('{"RESULT": {"CODE": "INFO-100", "MESSAGE": "인증키가 유효하지 않습니다."}}')
    with pytest.raises(CollectorError):
        seoul_rain.aggregate([], ["서초구청"])


def test_fixture_mode_rebases_time_to_now():
    rain = seoul_rain.fetch(S, now=NOW)
    assert rain.observed_at == NOW.replace(second=0)
    assert rain.rain_1h_mm == pytest.approx(49.5)


# ---------- 초단기실황 RN1 ----------
def test_kma_rn1():
    rain = kma_ultra.parse_rn1(read_fixture(kma_ultra.FIXTURE))
    assert rain.rain_1h_mm == 45.5
    assert rain.observed_at == datetime(2026, 10, 28, 19, 0, tzinfo=KST)


def test_kma_base_time():
    # 정시 자료는 40분 뒤에 올라옴
    assert kma_ultra.base_time(datetime(2026, 11, 9, 14, 39, tzinfo=KST)).hour == 13
    assert kma_ultra.base_time(datetime(2026, 11, 9, 14, 40, tzinfo=KST)).hour == 14
    assert kma_ultra.base_time(datetime(2026, 11, 9, 0, 10, tzinfo=KST)).day == 8


def test_kma_error_code():
    body = {"response": {"header": {"resultCode": "03", "resultMsg": "NO_DATA"}}}
    with pytest.raises(CollectorError):
        kma_ultra.parse_rn1(json.dumps(body))


# ---------- 방재 AWS 15분 ----------
def test_aws_ignores_help_lines():
    # 실제 응답(help=1)의 설명 줄 '#  RN-15m : ...' 이 열 이름 줄 뒤에 와도 열 위치를 잃지 않는다
    lines = read_fixture(aws_rain.FIXTURE).splitlines()
    i = next(n for n, ln in enumerate(lines) if "STN" in ln and "RN-15m" in ln)
    lines.insert(i + 1, "#  RN-15m : 15분 누적 강수량 (mm)")
    assert aws_rain.parse("\n".join(lines), ["400"]).rain_15m_mm == 21.5


def test_aws_15m_max_of_stations():
    rain = aws_rain.parse(read_fixture(aws_rain.FIXTURE), ["400", "401"])
    assert rain.rain_15m_mm == 21.5
    # 결측(-99) 지점만 있으면 오류
    with pytest.raises(CollectorError):
        aws_rain.parse(read_fixture(aws_rain.FIXTURE), ["402"])


# 2026-12-01 실제 응답(help=1)을 줄인 것: 설명 줄 뒤 열 이름 줄, 지점마다 한 줄 (RE 결측 -99.9)
AWS_LIVE_1201 = read_fixture("aws_min_live_20261201.txt")


def test_aws_1h_from_live_format():
    rain = aws_rain.parse(AWS_LIVE_1201, ["400", "401"])
    assert (rain.rain_15m_mm, rain.rain_1h_mm) == (0.0, 0.0)
    assert rain.observed_at == datetime(2026, 12, 1, 23, 48, tzinfo=KST)


def test_aws_1h_max_of_stations():
    rain = aws_rain.parse(read_fixture(aws_rain.FIXTURE), ["400", "401"])
    assert rain.rain_1h_mm == 48.5                       # 400 48.5 · 401 46.0 중 큰 값
    rain = aws_rain.fetch(S, now=NOW)                    # fixture 모드도 1시간 값을 넘김
    assert rain.rain_1h_mm == 48.5 and rain.observed_at == NOW


def test_aws_1h_missing_is_none_or_other_station():
    no_column = "#  YYMMDDHHMI STN RN-15m\n202612012348 400 0.5\n"
    rain = aws_rain.parse(no_column, ["400"])
    assert rain.rain_15m_mm == 0.5 and rain.rain_1h_mm is None
    one_missing = AWS_LIVE_1201.replace("0.0    0.0    0.0    0.0   58.9", "0.0  -99.9    0.0    0.0   58.9")
    one_missing = one_missing.replace("0.0    0.0    0.0    0.0   44.0", "0.0    3.0    0.0    0.0   44.0")
    assert aws_rain.parse(one_missing, ["400", "401"]).rain_1h_mm == 3.0
    assert aws_rain.parse(one_missing, ["400"]).rain_1h_mm is None


# ---------- ITS 통제 지점 ----------
def test_its_only_full_block_or_sinkhole_in_bbox():
    pts = its_control.parse(read_fixture(its_control.FIXTURE), its_control.pilot_bbox(S))
    # 강남역 사거리 전면통제만 남음 (테헤란로 1차로 공사 = 부분 통제, 영동대로 땅꺼짐 = 범위 밖)
    assert [p.kind for p in pts] == ["전면통제"]
    p = pts[0]
    # EPSG:5186 미터 좌표로 변환됨 (강남역 부근 x≈203,000 y≈544,000)
    assert 200_000 < p.x < 206_000 and 541_000 < p.y < 547_000


def test_its_sinkhole_detected():
    item = {"eventType": "재난", "message": "영동대로 지반침하(땅꺼짐) 발생", "lanesBlocked": "전면통제"}
    assert its_control.classify(item) == "땅꺼짐"
    assert its_control.classify({"message": "1차로 공사"}) is None


# ---------- 서울시 돌발 정보 (통제 지점) ----------
def test_seoul_incident_only_full_block_or_sinkhole_in_bbox():
    pts = seoul_incident.parse(read_fixture(seoul_incident.FIXTURE), its_control.pilot_bbox(S))
    # 강남역 사거리 전면통제만 남음 (테헤란로 = 부분 통제, 영동대로 도로침하·봉은교 전면통제 = 범위 밖)
    assert [p.kind for p in pts] == ["전면통제"]
    p = pts[0]
    # EPSG:5181 → 경위도·EPSG:5186 변환 확인
    assert abs(p.lng - 127.02716) < 0.0005 and abs(p.lat - 37.49853) < 0.0005
    assert 200_000 < p.x < 206_000 and 541_000 < p.y < 547_000


def test_seoul_incident_sinkhole_by_code():
    # 문장에 땅꺼짐 단어가 없어도 세부 유형 09B15(도로침하)이면 땅꺼짐
    assert seoul_incident.classify({"acc_dtype": "09B15", "acc_info": "2차로 응급복구"}) == "땅꺼짐"
    assert seoul_incident.classify({"acc_dtype": "04B04", "acc_info": "1차로 도로보수"}) is None


def test_seoul_incident_construction_not_excluded():
    # 차도 공사(A04)의 전면통제는 보도 통행이 가능하므로 통제 지점으로 보지 않음
    assert seoul_incident.classify({"acc_type": "A04", "acc_info": "봉은교 양방향 전면통제"}) is None
    # 공사가 아닌 전면통제·공사 중 땅꺼짐은 계속 통제 지점
    assert seoul_incident.classify({"acc_type": "A01", "acc_info": "추돌사고 전면통제"}) == "전면통제"
    assert seoul_incident.classify({"acc_type": "A04", "acc_info": "싱크홀 복구 공사 전면통제"}) == "땅꺼짐"


def test_seoul_incident_no_data_and_error():
    bbox = its_control.pilot_bbox(S)
    no_data = "<RESULT><CODE>INFO-200</CODE><MESSAGE>해당하는 데이터가 없습니다.</MESSAGE></RESULT>"
    assert seoul_incident.parse(no_data, bbox) == []
    with pytest.raises(CollectorError):
        seoul_incident.parse("<RESULT><CODE>ERROR-301</CODE><MESSAGE>오류</MESSAGE></RESULT>", bbox)


# ---------- live 모드인데 키가 없으면 호출하지 않고 오류 ----------
@pytest.mark.parametrize("fetch", [seoul_rain.fetch, kma_ultra.fetch, aws_rain.fetch])
def test_live_without_key(fetch):
    with pytest.raises(CollectorError):
        fetch(LIVE, now=NOW)


@pytest.mark.parametrize("fetch", [its_control.fetch, seoul_incident.fetch])
def test_controls_live_without_key(fetch):
    with pytest.raises(CollectorError):
        fetch(LIVE)


def test_http_get_error_hides_key(monkeypatch):
    import httpx

    from collectors.common import CollectorError, http_get

    def fake_get(url, params=None, timeout=None):
        return httpx.Response(401, request=httpx.Request("GET", url, params=params))

    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(CollectorError) as e:
        http_get("https://openapi.example.com/SECRETKEY/json", {"authKey": "SECRETKEY"})
    assert "SECRETKEY" not in str(e.value)
    assert "401" in str(e.value)