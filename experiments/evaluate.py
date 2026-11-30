"""평가 실험 (수정 기획서 11장, 팀 논의 14번): 강우 시나리오별 경로 비교 + 위험도 파라미터 민감도.

α 실험(experiments/alpha.py)과 같은 출발·도착 150쌍(seed 42)을 쓰고, 위험도·경로는 서비스와 같은 코드로
구한다.
- 위험도·통행 제외: risk.cache.build_risk_cache (API 의 rain_mm 시나리오와 같은 계산, 실제 통제 지점은 없음)
- 출발·도착: 각 쌍의 교차점 위치를 서비스처럼 NodeIndex.snap 으로 지상 교차점에 붙임 (팀 논의 13번)
- 경로: find_route(escape=True), 피할 수 없는 위험 거리: min_danger_length(escape=True)

① 강우 시나리오 (RAINS): 최단 vs 균형·안전 — 쌍마다 같은 강우의 최단 경로와 비교
   추가 거리·시간, '위험' 이상 구간 수·통과 거리, '주의' 통과 거리, 누적 위험(Σ 위험도×길이),
   경로 대표 등급, 경로 없음 쌍 수, 2022 침수흔적 통과 길이 (H 에 2022 기록이 들어 있어 답을 미리 아는
   지표 → 참고로만)
② 민감도: H·U·L 의 s·a·b 를 하나씩 ±20% 바꿔 균형·안전 경로가 바뀐 쌍 비율 (s 는 1 을 넘지 않게 자름).
   강우는 ① 과 같고 시연 강우 40·60mm 를 더함

실행 (레포 최상위 폴더에서)
    python -m experiments.evaluate                    # ①② 모두 (약 3분)
    python -m experiments.evaluate --skip-sensitivity  # ①만
결과: experiments/results/ 의 rain_pairs.csv·rain_summary.csv·rain_plot.png,
      sensitivity_summary.csv·sensitivity_changed.csv·sensitivity_plot.png (해석은 docs/experiments.md)
"""

import argparse
from datetime import datetime
from pathlib import Path

import networkx as nx
import pandas as pd

from app.config import Settings, settings
from collectors.common import KST
from experiments.alpha import pick_pairs
from risk.cache import StaticData, build_risk_cache, load_static, scenario_rain
from routing.astar import find_route, min_danger_length
from routing.cost import route_grade
from routing.locate import NodeIndex
from routing.walk import walk_speed

RAINS = [0, 30, 50, 72, 100, 116]        # ① 강우 시나리오 (mm/h)
SENS_RAINS = [30, 40, 50, 60, 72, 100, 116]   # ② 민감도: ① 강우 + 시연 강우 40·60mm (0mm 는 늘 위험도 0)
MODES = ("shortest", "balanced", "safety")
SENS_MODES = ("balanced", "safety")      # 최단(α=0)은 위험도와 무관하므로 민감도에서 뺌
SENS_FACTORS = ("H", "U", "L")
SENS_PARAMS = ("s", "a", "b")
SENS_DELTAS = (-0.2, 0.2)
FLOOD_YEAR = "2022"
RESULTS_DIR = Path("experiments/results")
NOW = datetime(2026, 12, 1, tzinfo=KST)  # 스냅샷 computed_at 용 (계산 결과와 무관)


def scenario_snapshot(static: StaticData, rain_mm: float, s: Settings = settings) -> dict:
    """rain_mm 시나리오 스냅샷 (통제 지점 없음). API 의 rain_mm 과 같은 함수를 지난다"""
    return build_risk_cache(static, scenario_rain(rain_mm), [], NOW, s, scenario=True)


def snap_pairs(
    G: nx.MultiGraph, pairs: list[tuple[int, int]], s: Settings = settings
) -> list[tuple[int, int]]:
    """쌍의 교차점 위치를 사용자가 찍은 지점으로 보고 서비스처럼 지상 교차점에 붙인다.
    지상 교차점은 그대로이고, 지하 통로 안 교차점만 근처 지상 교차점으로 바뀐다."""
    index = NodeIndex(G)

    def snap(n: int) -> int:
        return index.snap(G.nodes[n]["x"], G.nodes[n]["y"], s)[0]

    return [(snap(a), snap(b)) for a, b in pairs]


def flood_year_segments(static: StaticData, year: str = FLOOD_YEAR) -> set[int]:
    """H 에 그 해 침수흔적이 들어간 구간 (흔적과 겹치거나 반경 30m 안, H_years 에 연도가 있음)"""
    return {sid for sid, info in static.info.items() if year in str(info.get("H_years", "")).split(",")}


def route_rows(
    G: nx.MultiGraph,
    pairs: list[tuple[int, int]],
    snap: dict,
    rain_mm: float,
    flood_segs: set[int],
    s: Settings = settings,
    modes: tuple[str, ...] = MODES,
) -> list[dict]:
    """강우 하나 × 모든 쌍 × 모드 → 행 목록. 경로가 없으면 no_route=True 이고 지표는 비움"""
    speed = walk_speed(rain_mm, s)
    risk, excluded = snap["risk"], snap["excluded"]
    rows = []
    for i, (a, b) in enumerate(pairs):
        unavoidable = min_danger_length(G, a, b, risk, excluded, escape=True)
        for mode in modes:
            r = find_route(G, a, b, s.alphas[mode], risk, excluded, speed, escape=True)
            row = {"rain_mm": rain_mm, "pair": i, "start": a, "end": b, "mode": mode, "no_route": r is None}
            if r is not None:
                flood_m = sum(
                    length for seg, length in zip(r.segment_ids, r.segment_lengths, strict=True)
                    if seg in flood_segs
                )
                row.update({
                    "distance_m": r.distance_m,
                    "time_min": r.distance_m / speed / 60,
                    "danger_segments": r.risk_segment_count,
                    "danger_m": r.danger_length_m,
                    "caution_m": r.caution_length_m,
                    "risk_cost": r.risk_cost,
                    "max_risk": r.max_risk,
                    "route_grade": route_grade(r.danger_length_m, r.max_risk, r.caution_length_m, s),
                    "flood2022_m": flood_m,
                    "unavoidable_m": unavoidable,
                })
            rows.append(row)
    return rows


def evaluate_rain(
    G: nx.MultiGraph,
    pairs: list[tuple[int, int]],
    static: StaticData,
    rains: list[float] = RAINS,
    s: Settings = settings,
) -> pd.DataFrame:
    """① 강우 시나리오별 쌍 × 모드 결과. extra_* 는 같은 강우·같은 쌍의 최단 경로 대비"""
    flood_segs = flood_year_segments(static)
    rows = []
    for rain in rains:
        rows += route_rows(G, pairs, scenario_snapshot(static, rain, s), rain, flood_segs, s)
    df = pd.DataFrame(rows)
    base = df[df["mode"] == "shortest"].set_index(["rain_mm", "pair"])
    key = pd.MultiIndex.from_frame(df[["rain_mm", "pair"]])
    df["extra_m"] = df["distance_m"].to_numpy() - base["distance_m"].reindex(key).to_numpy()
    df["extra_min"] = df["time_min"].to_numpy() - base["time_min"].reindex(key).to_numpy()
    df["detour"] = df["distance_m"].to_numpy() / base["distance_m"].reindex(key).to_numpy() - 1.0
    return df


def _reduction(total: float, base: float) -> float:
    """최단 경로 합 대비 감소율 (최단이 0 이면 0)"""
    return 1.0 - total / base if base > 0 else 0.0


def summarize_rain(
    df: pd.DataFrame, static: StaticData | None = None, s: Settings = settings
) -> pd.DataFrame:
    """강우 × 모드 요약. 평균은 경로가 있는 쌍만, 감소율은 같은 강우 최단 경로 합 대비.
    static 을 주면 그 강우의 위험도>0·'위험' 이상·통행 제외 구간 수도 적는다."""
    out = []
    for (rain, mode), g in df.groupby(["rain_mm", "mode"], sort=False):
        ok = g[~g["no_route"]]
        base = df[(df["rain_mm"] == rain) & (df["mode"] == "shortest") & ~df["no_route"]]
        grades = ok["route_grade"].value_counts()
        row = {
            "rain_mm": rain, "mode": mode,
            "pairs": len(ok), "no_route": int(g["no_route"].sum()),
            "distance_mean_m": ok["distance_m"].mean(),
            "extra_m_mean": ok["extra_m"].mean(),
            "extra_min_mean": ok["extra_min"].mean(),
            "detour_mean": ok["detour"].mean(),
            "detour_p90": ok["detour"].quantile(0.9),
            "danger_segments_mean": ok["danger_segments"].mean(),
            "danger_m_total": ok["danger_m"].sum(),
            "danger_reduction": _reduction(ok["danger_m"].sum(), base["danger_m"].sum()),
            "caution_m_total": ok["caution_m"].sum(),
            "risk_cost_total": ok["risk_cost"].sum(),
            "risk_cost_reduction": _reduction(ok["risk_cost"].sum(), base["risk_cost"].sum()),
            "flood2022_m_total": ok["flood2022_m"].sum(),
            "flood2022_reduction": _reduction(ok["flood2022_m"].sum(), base["flood2022_m"].sum()),
            "pairs_with_danger": int((ok["danger_m"] > 0).sum()),
            "unavoidable_m_total": ok["unavoidable_m"].sum(),
            "grade_safe": int(grades.get("안전", 0)),
            "grade_caution": int(grades.get("주의", 0)),
            "grade_danger": int(grades.get("위험", 0)),
        }
        if static is not None:
            snap = scenario_snapshot(static, rain, s)
            row.update({
                "segments_risk_gt0": len(snap["risk"]),
                "segments_danger": sum(r >= s.grade_danger for r in snap["risk"].values()),
                "segments_excluded": len(snap["excluded"]),
            })
        out.append(row)
    return pd.DataFrame(out)


def perturb(s: Settings, factor: str, param: str, delta: float) -> Settings:
    """요인(H·U·L)의 파라미터(s·a·b) 하나를 (1 + delta) 배. 강도 s 는 1 을 넘으면 1 로 자른다
    (s > 1 이면 1 − s·X·g 가 음수가 되어 위험도 공식이 깨짐)"""
    name = f"risk_{factor.lower()}_{param}"
    value = getattr(s, name) * (1.0 + delta)
    if param == "s":
        value = min(value, 1.0)
    return s.model_copy(update={name: value})


def sensitivity(
    G: nx.MultiGraph,
    pairs: list[tuple[int, int]],
    static: StaticData,
    rains: list[float] = SENS_RAINS,
    s: Settings = settings,
    factors: tuple[str, ...] = SENS_FACTORS,
    params: tuple[str, ...] = SENS_PARAMS,
    deltas: tuple[float, ...] = SENS_DELTAS,
    modes: tuple[str, ...] = SENS_MODES,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """② 파라미터 하나씩 ±20% → (요약, 바뀐 쌍 목록).
    경로가 '바뀜' = 지나는 구간 목록이 기본 파라미터 경로와 다름. 위험도·통행 제외가 기본과 똑같으면
    경로도 같으므로 다시 찾지 않는다 (예: 55mm 이상에서 H 의 a·b, 55mm 이하에서 L)."""
    summary, changed = [], []
    for rain in rains:
        speed = walk_speed(rain, s)
        base_snap = scenario_snapshot(static, rain, s)
        risk0, excluded0 = base_snap["risk"], base_snap["excluded"]
        base = {
            (i, m): find_route(G, a, b, s.alphas[m], risk0, excluded0, speed, escape=True)
            for i, (a, b) in enumerate(pairs) for m in modes
        }
        for factor in factors:
            for param in params:
                for delta in deltas:
                    sp = perturb(s, factor, param, delta)
                    snap = scenario_snapshot(static, rain, sp)
                    same = snap["risk"] == base_snap["risk"] and snap["excluded"] == base_snap["excluded"]
                    for m in modes:
                        n_changed, n_ok, d_dist, d_danger = 0, 0, 0.0, 0.0
                        for i, (a, b) in enumerate(pairs):
                            r0 = base[(i, m)]
                            if same:
                                r1 = r0
                            else:
                                r1 = find_route(G, a, b, sp.alphas[m], snap["risk"], snap["excluded"], speed,
                                                escape=True)
                            if r0 is None or r1 is None:
                                continue
                            n_ok += 1
                            if r1.segment_ids == r0.segment_ids:
                                continue
                            n_changed += 1
                            d_dist += r1.distance_m - r0.distance_m
                            d_danger += r1.danger_length_m - r0.danger_length_m
                            changed.append({
                                "factor": factor, "param": param, "delta": delta,
                                "value": getattr(sp, f"risk_{factor.lower()}_{param}"),
                                "rain_mm": rain, "mode": m, "pair": i, "start": a, "end": b,
                                "distance_m_base": r0.distance_m, "distance_m": r1.distance_m,
                                "danger_m_base": r0.danger_length_m, "danger_m": r1.danger_length_m,
                            })
                        summary.append({
                            "factor": factor, "param": param, "delta": delta,
                            "value": getattr(sp, f"risk_{factor.lower()}_{param}"),
                            "rain_mm": rain, "mode": m, "pairs": n_ok,
                            "risk_changed": not same,
                            "changed_pairs": n_changed,
                            "changed_ratio": n_changed / n_ok if n_ok else 0.0,
                            "distance_change_mean_m": d_dist / n_ok if n_ok else 0.0,
                            "danger_change_mean_m": d_danger / n_ok if n_ok else 0.0,
                        })
    return pd.DataFrame(summary), pd.DataFrame(changed)


# ---------- 그림 (팔레트: 범주 3색 + 단일 색조 순차, 흰 바탕) ----------
MODE_STYLE = {   # (색, 표식, 범례 이름)
    "shortest": ("#257de0", "o", "shortest (α=0)"),
    "balanced": ("#f47230", "s", "balanced (α=2)"),
    "safety": ("#00b894", "^", "safety (α=4)"),
}
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
SEQ_BLUE = ["#ffffff", "#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]


def _style_axes(ax) -> None:
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
    ax.tick_params(colors=INK2, labelsize=8)


def _spread(values: list[float], gap: float) -> list[float]:
    """끝 라벨이 겹치지 않도록 y 위치를 gap 이상 벌린다 (순서는 유지)"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = list(values)
    for prev, cur in zip(order, order[1:], strict=False):
        out[cur] = max(out[cur], out[prev] + gap)
    return out


def plot_rain(summary: pd.DataFrame, path: Path) -> None:
    """강우별 세 지표를 작은 그림 3개로 (축 하나씩): '위험' 통과 거리 합, 누적 위험 합, 추가 거리"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    panels = [
        ("danger_m_total", 1e-3, "length on 'danger'+ segments (km, 150 pairs)", MODES),
        ("risk_cost_total", 1e-3, "cumulative risk Σ risk×length (km, 150 pairs)", MODES),
        ("detour_mean", 100, "extra distance vs shortest (%, mean)", ("balanced", "safety")),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.8))
    for ax, (col, scale, title, modes) in zip(axes, panels, strict=True):
        ends = []
        for m in modes:
            color, marker, label = MODE_STYLE[m]
            d = summary[summary["mode"] == m].sort_values("rain_mm")
            ax.plot(d["rain_mm"], d[col] * scale, color=color, marker=marker, markersize=6,
                    linewidth=2, label=label)
            ends.append((m, d["rain_mm"].iloc[-1], d[col].iloc[-1] * scale))
        top = max(float(summary[col].max()) * scale, 1e-9)
        for (m, x, _), y in zip(ends, _spread([e[2] for e in ends], top * 0.06), strict=True):
            ax.annotate(m, (x, y), xytext=(6, 0), textcoords="offset points", va="center",
                        fontsize=8, color=INK2)
        ax.set_title(title, fontsize=9, color=INK, loc="left")
        ax.set_xlabel("1-hour rainfall (mm)", fontsize=8, color=INK2)
        ax.set_xticks(sorted(summary["rain_mm"].unique()))
        ax.set_xlim(right=summary["rain_mm"].max() * 1.15)
        _style_axes(ax)
    axes[0].legend(fontsize=8, frameon=False, loc="upper left", labelcolor=INK2)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor="white")
    plt.close(fig)


def plot_sensitivity(summary: pd.DataFrame, path: Path, mode: str = "balanced") -> None:
    """파라미터(행) × 강우(열) 칸에 경로가 바뀐 쌍 비율(%). 칸마다 값을 적어 표로도 읽힌다"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    d = summary[summary["mode"] == mode].copy()
    # 행 이름에 실제 값도 적는다 (H s +20% 는 1 로 잘림)
    d["row"] = [f"{f} {p} {x:+.0%} ({v:.3g})" for f, p, x, v in zip(d["factor"], d["param"], d["delta"],
                                                                      d["value"], strict=True)]
    key = {(f, p, x): r for f, p, x, r in zip(d["factor"], d["param"], d["delta"], d["row"], strict=True)}
    order = [key[(f, p, x)] for f in SENS_FACTORS for p in SENS_PARAMS for x in SENS_DELTAS
             if (f, p, x) in key]
    table = d.pivot_table(index="row", columns="rain_mm", values="changed_ratio").reindex(order) * 100
    cmap = LinearSegmentedColormap.from_list("seq_blue", SEQ_BLUE)

    fig, ax = plt.subplots(figsize=(6.2, 0.32 * len(order) + 1.2))
    vmax = max(10.0, float(table.to_numpy().max()))
    ax.imshow(table.to_numpy(), cmap=cmap, vmin=0, vmax=vmax, aspect="auto")
    for (i, j), v in pd.DataFrame(table.to_numpy()).stack().items():
        ax.text(j, i, f"{v:.1f}" if v else "0", ha="center", va="center", fontsize=7,
                color="white" if v > vmax * 0.55 else (INK if v else INK2))
    ax.set_xticks(range(len(table.columns)), [f"{c:g}mm" for c in table.columns])
    ax.set_yticks(range(len(order)), order)
    ax.tick_params(colors=INK2, labelsize=8, length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_title(f"pairs whose {mode} route changed (%), one parameter ±20%",
                 fontsize=9, color=INK, loc="left")
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor="white")
    plt.close(fig)


def _print_rain(summary: pd.DataFrame) -> None:
    view = summary[summary["mode"] != "shortest"].assign(
        detour_mean=lambda d: (d["detour_mean"] * 100).round(1),
        extra_m_mean=lambda d: d["extra_m_mean"].round(0),
        extra_min_mean=lambda d: d["extra_min_mean"].round(1),
        danger_reduction=lambda d: (d["danger_reduction"] * 100).round(1),
        risk_cost_reduction=lambda d: (d["risk_cost_reduction"] * 100).round(1),
        flood2022_reduction=lambda d: (d["flood2022_reduction"] * 100).round(1),
    )[["rain_mm", "mode", "no_route", "detour_mean", "extra_m_mean", "extra_min_mean",
       "danger_reduction", "risk_cost_reduction", "flood2022_reduction",
       "grade_safe", "grade_caution", "grade_danger"]]
    print(view.rename(columns={
        "detour_mean": "추가거리%", "extra_m_mean": "추가m", "extra_min_mean": "추가분",
        "danger_reduction": "위험통과 감소%", "risk_cost_reduction": "누적위험 감소%",
        "flood2022_reduction": "2022흔적 감소%", "no_route": "경로없음",
        "grade_safe": "안전", "grade_caution": "주의", "grade_danger": "위험",
    }).to_string(index=False))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="평가 실험: 강우 시나리오 + 파라미터 민감도")
    p.add_argument("--gpkg", default=settings.segments_path)
    p.add_argument("--pairs", type=int, default=150)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--rains", default=",".join(map(str, RAINS)))
    p.add_argument("--sens-rains", default=",".join(map(str, SENS_RAINS)))
    p.add_argument("--skip-sensitivity", action="store_true")
    p.add_argument("--out", default=str(RESULTS_DIR))
    args = p.parse_args(argv)

    from routing.graph import load_graph_from_gpkg

    G = load_graph_from_gpkg(args.gpkg)
    static = load_static(args.gpkg)
    raw = pick_pairs(G, args.pairs, args.seed)
    pairs = snap_pairs(G, raw)
    moved = [i for i, (x, y) in enumerate(zip(raw, pairs, strict=True)) if x != y]
    print(f"그래프: 노드 {G.number_of_nodes()}, 구간 {G.number_of_edges()} / 쌍 {len(pairs)}개 "
          f"(지하 쪽 교차점이라 지상 교차점으로 옮긴 쌍: {moved})")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    rains = [float(r) for r in args.rains.split(",")]
    df = evaluate_rain(G, pairs, static, rains)
    summary = summarize_rain(df, static)
    df.to_csv(out / "rain_pairs.csv", index=False, float_format="%.3f")
    summary.to_csv(out / "rain_summary.csv", index=False, float_format="%.4f")
    plot_rain(summary, out / "rain_plot.png")
    print("\n① 강우 시나리오 (최단 대비, 쌍 평균)")
    _print_rain(summary)

    if not args.skip_sensitivity:
        sens_rains = [float(r) for r in args.sens_rains.split(",")]
        sens, changed = sensitivity(G, pairs, static, sens_rains)
        sens.to_csv(out / "sensitivity_summary.csv", index=False, float_format="%.4f")
        changed.to_csv(out / "sensitivity_changed.csv", index=False, float_format="%.3f")
        plot_sensitivity(sens, out / "sensitivity_plot.png")
        print("\n② 민감도: 균형 경로가 바뀐 쌍 비율 (%)")
        bal = sens[sens["mode"] == "balanced"]
        print((bal.pivot_table(index=["factor", "param", "delta"], columns="rain_mm", values="changed_ratio")
               * 100).round(1).to_string())
    print(f"\n결과 저장: {out}/")


if __name__ == "__main__":
    main()
