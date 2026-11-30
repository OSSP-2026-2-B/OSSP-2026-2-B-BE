"""평가 실험: 가상 지도로 강우 시나리오 지표·민감도 계산 확인

  1 ──(10)── 2 ──(11)── 3 ══(16)══ 7     위쪽 길 200m. 10번은 침수흔적(H=1, 2022) → 큰비에 위험
  │                     │                16번(36m)은 지하 구간(H=1), 7 은 지하 구간에만 붙은 교차점
 (12)                  (13)              세로 각 50m
  │                     │
  4 ──(14)── 5 ──(15)── 6                아래쪽 길 300m

괄호 안 숫자는 segment_id. 1 → 3 으로 간다.
"""

import pandas as pd
import pytest

from app.config import Settings
from experiments.evaluate import (
    evaluate_rain,
    flood_year_segments,
    perturb,
    plot_rain,
    plot_sensitivity,
    scenario_snapshot,
    sensitivity,
    snap_pairs,
    summarize_rain,
)
from risk.cache import StaticData
from risk.model import segment_risk
from routing.graph import build_graph

S = Settings(_env_file=None)
NODES = [
    {"node_id": 1, "x": 0, "y": 50}, {"node_id": 2, "x": 100, "y": 50}, {"node_id": 3, "x": 200, "y": 50},
    {"node_id": 4, "x": 0, "y": 0}, {"node_id": 5, "x": 100, "y": 0}, {"node_id": 6, "x": 200, "y": 0},
    {"node_id": 7, "x": 220, "y": 80},
]
SEGMENTS = [
    {"segment_id": 10, "u": 1, "v": 2, "length": 100, "U": 0},
    {"segment_id": 11, "u": 2, "v": 3, "length": 100, "U": 0},
    {"segment_id": 12, "u": 1, "v": 4, "length": 50, "U": 0},
    {"segment_id": 13, "u": 3, "v": 6, "length": 50, "U": 0},
    {"segment_id": 14, "u": 4, "v": 5, "length": 100, "U": 0},
    {"segment_id": 15, "u": 5, "v": 6, "length": 100, "U": 0},
    {"segment_id": 16, "u": 3, "v": 7, "length": 36, "U": 1},
]
FACTORS = {10: {"H": 1.0, "U": 0, "L": 0.0}, 16: {"H": 1.0, "U": 1, "L": 0.0}}
YEARS = {10: "2011,2022", 16: "2010"}


@pytest.fixture
def G():
    return build_graph(SEGMENTS, NODES)


@pytest.fixture
def static():
    factors = {s["segment_id"]: FACTORS.get(s["segment_id"], {"H": 0.0, "U": 0, "L": 0.0}) for s in SEGMENTS}
    info = {sid: {**f, "H_count": len(YEARS.get(sid, "").split(",")) if sid in YEARS else 0,
                  "H_years": YEARS.get(sid, ""), "U_reason": "지하보도" if f["U"] else ""}
            for sid, f in factors.items()}
    return StaticData(factors, info, None)


def test_scenario_snapshot_same_formula(static):
    # 30mm 이하면 위험도 0, 60mm 면 침수흔적 구간이 0.85 (서비스와 같은 공식·기준값)
    assert scenario_snapshot(static, 30, S)["risk"] == {}
    snap = scenario_snapshot(static, 60, S)
    assert snap["risk"][10] == pytest.approx(segment_risk({"H": 1}, 60, s=S))
    assert snap["excluded"] == set()
    assert scenario_snapshot(static, 72, S)["excluded"] == {16}   # 침수경보 기준 → 지하 구간 통행 제외


def test_flood_year_segments(static):
    assert flood_year_segments(static) == {10}
    assert flood_year_segments(static, "2010") == {16}


def test_snap_pairs_moves_underground_endpoint(G):
    # 7 은 지하 구간에만 붙어 있어 서비스처럼 근처(36m) 지상 교차점 3 으로 옮긴다. 지상 교차점은 그대로
    assert snap_pairs(G, [(1, 7), (4, 6)], S) == [(1, 3), (4, 6)]


def test_evaluate_rain_rows(G, static):
    df = evaluate_rain(G, [(1, 3)], static, [0, 60], S)
    row = df.set_index(["rain_mm", "mode"])
    # 비가 없으면 세 모드 모두 위쪽 200m
    assert (df[df["rain_mm"] == 0]["distance_m"] == 200).all()
    assert row.loc[(0, "balanced"), "time_min"] == pytest.approx(200 / 1.2 / 60)
    # 60mm: 최단은 침수흔적 구간(10번 100m)을 지나고, 균형·안전은 아래로 300m
    assert row.loc[(60, "shortest"), "danger_m"] == 100
    assert row.loc[(60, "shortest"), "flood2022_m"] == 100
    assert row.loc[(60, "shortest"), "route_grade"] == "위험"
    assert row.loc[(60, "balanced"), "distance_m"] == 300
    assert row.loc[(60, "balanced"), "extra_m"] == 100
    assert row.loc[(60, "balanced"), "detour"] == pytest.approx(0.5)
    assert row.loc[(60, "balanced"), "extra_min"] == pytest.approx(100 / 0.9 / 60)
    assert row.loc[(60, "balanced"), "unavoidable_m"] == 0


def test_summarize_rain(G, static):
    df = evaluate_rain(G, [(1, 3), (3, 1)], static, [60], S)
    sm = summarize_rain(df, static, S).set_index("mode")
    assert sm.loc["shortest", "danger_m_total"] == 200
    assert sm.loc["balanced", "danger_reduction"] == pytest.approx(1.0)
    assert sm.loc["balanced", "risk_cost_reduction"] == pytest.approx(1.0)
    assert sm.loc["balanced", "flood2022_reduction"] == pytest.approx(1.0)
    assert sm.loc["balanced", "detour_mean"] == pytest.approx(0.5)
    assert (sm.loc["shortest", "grade_danger"], sm.loc["balanced", "grade_safe"]) == (2, 2)
    assert sm.loc["shortest", "segments_risk_gt0"] == 2 and sm.loc["shortest", "segments_excluded"] == 0


def test_no_route_counted(G, static):
    # 7 이 도착지면 72mm 에 지하 구간 16 이 막혀 경로 없음 (snap 하지 않은 교차점 그대로일 때)
    df = evaluate_rain(G, [(1, 7)], static, [60, 72], S)
    sm = summarize_rain(df).set_index(["rain_mm", "mode"])
    assert sm.loc[(60, "balanced"), "no_route"] == 0
    assert sm.loc[(72, "balanced"), "no_route"] == 1
    assert sm.loc[(72, "balanced"), "pairs"] == 0


def test_perturb_caps_strength():
    assert perturb(S, "H", "s", 0.2).risk_h_s == 1.0               # 0.85 × 1.2 = 1.02 → 1
    assert perturb(S, "H", "s", -0.2).risk_h_s == pytest.approx(0.68)
    assert perturb(S, "L", "b", -0.2).risk_l_b == pytest.approx(80)
    assert S.risk_h_s == 0.85 and S.risk_l_b == 100                # 원래 설정은 그대로


def test_sensitivity_detects_changed_route(G, static):
    # 60mm 균형(α=2): 위험도 0.85 면 아래로 돌지만, H s −20% (0.68) 면 위쪽 길이 더 싸져 경로가 바뀐다
    summary, changed = sensitivity(G, [(1, 3)], static, [60], S, factors=("H",), params=("s",))
    ratio = summary.set_index(["delta", "mode"])["changed_ratio"]
    assert ratio[(-0.2, "balanced")] == 1.0
    assert ratio[(0.2, "balanced")] == 0.0      # 1.0 이면 더 위험해 그대로 아래로
    assert ratio[(-0.2, "safety")] == 0.0       # 안전(α=4)은 0.68 이어도 아래로
    (row,) = changed.to_dict("records")
    assert (row["distance_m_base"], row["distance_m"], row["danger_m"]) == (300, 200, 100)


def test_sensitivity_skips_identical_risk(G, static):
    # 30mm 에서 L(55mm 부터)은 위험도에 없고, 60mm 에서 H 의 a·b 는 침수예보 조건(55mm)으로 이미 최대
    summary, changed = sensitivity(G, [(1, 3)], static, [30, 60], S, factors=("H", "L"), params=("a", "b"))
    at = summary.set_index(["factor", "rain_mm"])
    assert not at.loc[("L", 30), "risk_changed"].any()
    assert not at.loc[("H", 60), "risk_changed"].any()
    assert changed.empty


def test_plots_written(tmp_path, G, static):
    df = evaluate_rain(G, [(1, 3)], static, [0, 60], S)
    plot_rain(summarize_rain(df), tmp_path / "rain.png")
    summary, _ = sensitivity(G, [(1, 3)], static, [60], S, factors=("H",))
    plot_sensitivity(summary, tmp_path / "sens.png")
    assert (tmp_path / "rain.png").stat().st_size > 0 and (tmp_path / "sens.png").stat().st_size > 0
    assert isinstance(summary, pd.DataFrame)
