"""저지대 L 서비스 반영 (실제 강남역 보행망): 시연 화면(40·60mm)은 그대로이고 큰비에서 L 이 드러나는지.

기대값은 PR #28 시연 표(L 반영 전)와 같다. 이 테스트가 깨지면 시연 화면이 바뀐 것이다.
"""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from risk.cache import load_static

client = TestClient(app)
SINNONHYEON_5 = {"lat": 37.5043, "lng": 127.0248}   # 신논현역 5번 출구
YEOKSAM_ES = {"lat": 37.4962, "lng": 127.033}       # 역삼초등학교
GANGNAM = {"lat": 37.4979, "lng": 127.0276}         # 강남역
SEOCHO_ES = {"lat": 37.499986, "lng": 127.023809}   # 서초초 앞 교차점
MODES = ["shortest", "balanced", "safety"]
LOW = "저지대 (주변보다 3m 이상 낮음)"


def route(start, end, rain_mm):
    res = client.post("/api/route", json={"start": start, "end": end, "rain_mm": rain_mm, "modes": MODES})
    assert res.status_code == 200
    return res.json()


def cards(body):
    """모드별 (거리, 위험 구간 m, 주의 구간 m, 대표 등급)"""
    return {r["mode"]: (r["distance_m"], r["danger_length_m"], r["caution_length_m"], r["route_grade"])
            for r in body["routes"]}


def all_tags(body):
    sec = {t for r in body["routes"] for s in r["danger_sections"] for t in s["reasons"]}
    area = {t for f in body["risk_areas"]["features"] for t in f["properties"]["reasons"]}
    return sec | area


def test_segments_have_lowland_column():
    st = load_static(settings.segments_path)
    L = [f["L"] for f in st.factors.values()]
    assert len(L) == 6553 and all(0.0 <= v <= 1.0 for v in L)
    assert sum(v >= settings.lowland_min_l for v in L) == 4790     # 73.1% (docs/lowland.md)


DEMO_40 = {"shortest": (1469, 0, 781, "주의"),
           "balanced": (1477, 0, 14, "안전"), "safety": (1477, 0, 14, "안전")}
DEMO_60 = {"shortest": (1469, 781, 23, "위험"),
           "balanced": (1477, 14, 91, "주의"), "safety": (1477, 14, 91, "주의")}


@pytest.mark.parametrize("rain_mm, expected, unavoidable", [(40, DEMO_40, 0), (60, DEMO_60, 14)])
def test_demo_sinnonhyeon_to_yeoksam_unchanged(rain_mm, expected, unavoidable):
    body = route(SINNONHYEON_5, YEOKSAM_ES, rain_mm)
    assert cards(body) == expected
    assert body["unavoidable_danger_m"] == unavoidable


def test_demo_gangnam_to_seocho_unchanged():
    body = route(GANGNAM, SEOCHO_ES, 60)
    assert cards(body) == {"shortest": (561, 386, 150, "위험"), "balanced": (563, 292, 246, "위험"),
                           "safety": (563, 292, 246, "위험")}
    assert body["unavoidable_danger_m"] == 292


def test_lowland_tag_only_above_forecast_rain():
    """L 은 침수예보 강우(55mm) 를 넘어야 위험도에 들어가므로, 태그도 그때부터 (40mm 화면은 그대로)"""
    assert LOW not in all_tags(route(SINNONHYEON_5, YEOKSAM_ES, 40))
    body60 = route(SINNONHYEON_5, YEOKSAM_ES, 60)
    assert LOW in all_tags(body60)
    for r in body60["routes"]:                       # 저지대 태그는 직접 원인(침수흔적·지하) 다음
        for s in r["danger_sections"]:
            if LOW in s["reasons"]:
                assert s["reasons"][-1] == LOW


def test_heavy_rain_lowland_raises_risk():
    """2022 처럼 시간당 100mm 면 저지대가 위험에 더해져, 같은 길도 위험 거리가 늘어난다"""
    c60, c100 = cards(route(SINNONHYEON_5, YEOKSAM_ES, 60)), cards(route(SINNONHYEON_5, YEOKSAM_ES, 100))
    assert c100["shortest"][1] > c60["shortest"][1]
    assert c100["balanced"][3] == "위험"
