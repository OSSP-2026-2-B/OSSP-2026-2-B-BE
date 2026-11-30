"""저지대(L) 사전 분석 그림 4장 (발표용).

- lowland_analysis_5m.png / lowland_analysis_90m.png:
  (가) 주변보다 낮은 정도 (나) 침수흔적 H (다) 2022년 새 침수 비율
- compare_90m_5m.png: 두 해상도 지도·구간별 산점도·핵심 지표
- dem_quality.png: 강남역 주변 90m / 5m 등고선만 / 5m 등고선+표고점 (표고점이 분지 바닥을 살리는 모습)

색 규칙: 발산형(빨강 = 주변보다 높음 · 회색 = 비슷 · 파랑 = 낮음), H 는 같은 파랑 계열 3단계,
'기록 없음'·'그 외'는 회색. 강남역 별표, 500m 축척, 출처 각주.

실행 (레포 최상위 폴더에서, python -m experiments.lowland_dem5 → python -m experiments.lowland 다음에)
    python -m experiments.plot_lowland
결과: experiments/results/lowland/*.png
"""

import argparse
import glob
import json
import warnings
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import rasterio  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.colors import LightSource, LinearSegmentedColormap, TwoSlopeNorm  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from rasterio.warp import Resampling, reproject  # noqa: E402

from experiments.lowland import LANDMARKS, RESULTS_DIR, flood_flags, read_dem  # noqa: E402
from experiments.lowland_dem5 import CONTOUR_LAYER, CONTOUR_Z, SPOT_LAYER  # noqa: E402

KOREAN_FONTS = [
    "AppleGothic",
    "Apple SD Gothic Neo",
    "Malgun Gothic",
    "NanumGothic",
    "Noto Sans CJK KR",
    "WenQuanYi Zen Hei",
]
INK, INK2 = "#222222", "#555555"
BLUE, LBLUE, NOREC, OTHER = "#1757ac", "#84b9f3", "#e4e4e4", "#b0b0b0"
DIV = LinearSegmentedColormap.from_list("lowdiv", [(0, "#b2182b"), (0.5, "#efefef"), (1, BLUE)])
NORM = TwoSlopeNorm(vmin=-10, vcenter=0, vmax=10)
SRC_TOPO = "국토지리정보원 1:5000 수치지형도 v2.0 등고선·표고점 → TIN 5m DEM"
SRC_90 = "국토지리정보원 공개DEM 90m (도엽 37705·37709)"
SRC_COMMON = "서울시 침수흔적도(2010~2025), 보행망 © OpenStreetMap 기여자(ODbL)"
PAD = 60
HALO = [pe.withStroke(linewidth=3, foreground="white")]


def set_korean_font() -> str | None:
    """설치된 한글 글꼴을 골라 쓴다 (Mac AppleGothic, Windows 맑은 고딕, 리눅스 WenQuanYi 등)"""
    for path in glob.glob("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"):
        font_manager.fontManager.addfont(path)
    names = {f.name for f in font_manager.fontManager.ttflist}
    for name in KOREAN_FONTS:
        if name in names:
            plt.rcParams["font.family"] = name
            return name
    warnings.warn("한글 글꼴을 찾지 못해 글자가 네모로 보일 수 있습니다", stacklevel=2)
    return None


@dataclass
class Ctx:
    seg: gpd.GeoDataFrame
    tables: dict[str, pd.DataFrame]
    summary: dict
    out: Path
    dpi: int

    def __post_init__(self):
        f = flood_flags(self.seg)
        self.H, self.pre22, self.fl22 = f["H"], f["pre22"], f["fl22"]
        self.lines = [np.asarray(g.coords)[:, :2] for g in self.seg.geometry]
        self.gs = (
            gpd.GeoSeries.from_xy([LANDMARKS["강남역"][0]], [LANDMARKS["강남역"][1]], crs=4326)
            .to_crs(self.seg.crs)
            .iloc[0]
        )
        self.bounds = self.seg.total_bounds


# ---------- 공통 요소 ----------


def base_map(c: Ctx, ax):
    gx0, gy0, gx1, gy1 = c.bounds
    ax.set_aspect("equal")
    ax.set_xlim(gx0 - PAD, gx1 + PAD)
    ax.set_ylim(gy0 - PAD, gy1 + PAD)
    ax.set_xticks([]), ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    ax.add_collection(LineCollection(c.lines, colors="#dddddd", linewidths=0.5, zorder=1))


def star_scale(c: Ctx, ax):
    ax.plot(c.gs.x, c.gs.y, marker="*", ms=15, mfc="#ffd400", mec=INK, mew=0.9, zorder=10)
    ax.annotate(
        "강남역",
        (c.gs.x, c.gs.y),
        xytext=(8, 7),
        textcoords="offset points",
        fontsize=10,
        zorder=11,
        path_effects=HALO,
    )
    x, y = c.bounds[0] + 40, c.bounds[1] + 10
    ax.plot([x, x + 500], [y, y], color=INK, lw=2.5, solid_capstyle="butt", zorder=10)
    ax.text(x + 250, y + 35, "500 m", ha="center", fontsize=9, zorder=10)


def draw_diff(c: Ctx, ax, diff):
    base_map(c, ax)
    order = np.argsort(np.abs(diff))  # 강한 값이 위로
    lc = LineCollection(
        [c.lines[i] for i in order],
        array=np.clip(diff[order], -10, 10),
        cmap=DIV,
        norm=NORM,
        linewidths=1.6,
        zorder=2,
    )
    ax.add_collection(lc)
    star_scale(c, ax)
    return lc


def diff_colorbar(fig, x0, x1, y, lc):
    """가로 색 막대: 지도 아래 [x0, x1] (그림 좌표)"""
    cax = fig.add_axes([x0, y, x1 - x0, 0.018])
    cb = fig.colorbar(lc, cax=cax, orientation="horizontal")
    cb.set_ticks([-10, -5, 0, 1.5, 3, 5, 10])
    cb.set_ticklabels(["-10", "-5", "0", "1.5", "3", "5", "+10"])
    cb.ax.tick_params(labelsize=8.5, length=3)
    cb.outline.set_visible(False)
    for x, t, ha in ((0, "← 주변보다 높음", "left"), (1, "주변보다 낮음 →", "right")):
        cax.annotate(
            t,
            xy=(x, 1),
            xycoords="axes fraction",
            xytext=(0, 3),
            textcoords="offset points",
            fontsize=8.5,
            color=INK2,
            ha=ha,
            va="bottom",
        )
    cb.set_label(
        "주변 평균 - 구간 고도 (m) · 1.5m 이상 = 저지대(L≥0.5), 3m 이상 = L=1", fontsize=8.5, color=INK
    )


def titles(fig, axes, texts, dy=0.012, size=12.5):
    """패널 제목을 같은 높이에 (equal aspect 지도와 막대 그래프 높이가 달라도)"""
    fig.canvas.draw()
    top = max(a.get_position().y1 for a in axes)
    for a, t in zip(axes, texts, strict=True):
        fig.text(a.get_position().x0, top + dy, t, fontsize=size, ha="left", va="bottom")


def draw_H(c: Ctx, ax):
    base_map(c, ax)
    H = c.H
    for cond, col, lw in ((H <= 0, NOREC, 1.2), ((H > 0) & (H < 1), LBLUE, 1.6), (H >= 1, BLUE, 1.8)):
        ax.add_collection(
            LineCollection([c.lines[i] for i in np.where(cond)[0]], colors=col, linewidths=lw, zorder=2)
        )
    star_scale(c, ax)
    hs = [Line2D([], [], color=col, lw=3) for col in (BLUE, LBLUE, NOREC)]
    ax.legend(
        hs,
        [
            f"H=1 흔적과 겹침 ({(H >= 1).sum():,})",
            f"0<H<1 반경 30m ({((H > 0) & (H < 1)).sum():,})",
            f"기록 없음 ({(H <= 0).sum():,})",
        ],
        loc="upper right",
        fontsize=8.5,
        frameon=True,
        framealpha=0.9,
        edgecolor="#dddddd",
    )


def draw_bar(c: Ctx, ax, L):
    rows = []
    for name, m in (("저지대\n(L≥0.5)", ~c.pre22 & (L >= 0.5)), ("그 외\n(L<0.5)", ~c.pre22 & (L < 0.5))):
        rows.append((name, c.fl22[m].mean() * 100, int(c.fl22[m].sum()), int(m.sum())))
    xs = np.arange(len(rows))
    ax.bar(xs, [r[1] for r in rows], width=0.55, color=[BLUE, OTHER], zorder=2)
    for x, r in zip(xs, rows, strict=True):
        ax.text(x, r[1] + 1.5, f"{r[1]:.1f}%", ha="center", va="bottom", fontsize=13)
        ax.text(
            x,
            r[1] / 2,
            f"{r[2]:,} / {r[3]:,}",
            ha="center",
            va="center",
            fontsize=8.5,
            color="white" if x == 0 else INK,
        )
    ax.set_xticks(xs, [r[0] for r in rows], fontsize=10)
    ax.set_ylim(0, 70)
    ax.set_ylabel("2010~2019년 기록이 없던 구간 중\n2022년에 처음 침수된 비율 (%)")
    ax.yaxis.grid(True, color="#eeeeee", zorder=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def save(c: Ctx, fig, name: str) -> Path:
    f = c.out / name
    fig.savefig(f, dpi=c.dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return f


# ---------- 그림 ----------


def three_panel(c: Ctx, res: str) -> Path:
    d = c.tables[res]
    fig = plt.figure(figsize=(17, 7.2))
    gsp = fig.add_gridspec(
        1, 3, width_ratios=[1, 1, 0.5], wspace=0.06, left=0.03, right=0.98, top=0.86, bottom=0.2
    )
    a1, a2, a3 = (fig.add_subplot(gsp[i]) for i in range(3))
    lc = draw_diff(c, a1, d["L_diff_m"].to_numpy())
    draw_H(c, a2)
    draw_bar(c, a3, d["L"].to_numpy())
    fig.canvas.draw()
    p1, p3 = a1.get_position(), a3.get_position()
    a3.set_position([p3.x0 + 0.03, p1.y0, p3.width - 0.03, p1.height])  # 막대 그래프 높이를 지도와 맞춤
    diff_colorbar(fig, p1.x0 + 0.03, p1.x1 - 0.03, p1.y0 - 0.06, lc)
    titles(fig, [a1, a2, a3], ["(가) 주변보다 낮은 정도", "(나) 침수흔적 H", "(다) 2022년 새 침수 비율"])
    title = "5m DEM (1:5000 수치지형도 → TIN)" if res == "5m" else "공개DEM 90m"
    fig.text(
        0.03,
        0.965,
        f"저지대(L) 사전 분석 — {title} · 보행 구간 {len(c.seg):,}개",
        ha="left",
        va="top",
        fontsize=15,
    )
    src = SRC_TOPO if res == "5m" else SRC_90
    fig.text(
        0.03,
        0.02,
        "L = clip(max(반경 200m 평균 - z, 반경 1km 평균 - z) ÷ 3m, 0, 1), z는 구간 중점 고도. "
        f"출처: {src}, {SRC_COMMON}.",
        fontsize=8,
        color=INK2,
    )
    return save(c, fig, f"lowland_analysis_{res}.png")


def compare_fig(c: Ctx) -> Path:
    fig = plt.figure(figsize=(16, 15))
    gsp = fig.add_gridspec(
        2, 2, height_ratios=[1, 0.78], hspace=0.32, wspace=0.12, left=0.04, right=0.98, top=0.93, bottom=0.06
    )
    a1, a2 = fig.add_subplot(gsp[0, 0]), fig.add_subplot(gsp[0, 1])
    lc = draw_diff(c, a1, c.tables["90m"]["L_diff_m"].to_numpy())
    draw_diff(c, a2, c.tables["5m"]["L_diff_m"].to_numpy())

    # (다) 구간별 산점도
    a3 = fig.add_subplot(gsp[1, 0])
    x, y = c.tables["90m"]["L_diff_m"].to_numpy(), c.tables["5m"]["L_diff_m"].to_numpy()
    h1 = c.H >= 1
    a3.axhspan(1.5, 16, color="#f3f7fd", zorder=0)
    a3.axvline(1.5, color="#999999", lw=0.8, ls="--", zorder=1)
    a3.axhline(1.5, color="#999999", lw=0.8, ls="--", zorder=1)
    a3.plot([-35, 16], [-35, 16], color="#666666", lw=0.8, zorder=1)
    a3.scatter(x[~h1], y[~h1], s=4, color=OTHER, alpha=0.5, lw=0, zorder=2, label="그 외 구간")
    a3.scatter(x[h1], y[h1], s=4, color=BLUE, alpha=0.6, lw=0, zorder=3, label="H=1 (침수흔적과 겹침)")
    a3.set_xlim(-35, 16), a3.set_ylim(-35, 16)
    a3.set_aspect("equal")
    a3.set_xlabel("90m: 주변 평균 - 고도 (m)")
    a3.set_ylabel("5m: 주변 평균 - 고도 (m)")
    ag = c.summary["agreement_90m_vs_5m"]
    a3.text(
        -33,
        13.5,
        f"상관계수 {ag['corr_L_diff']:.2f}\n저지대 판정(L≥0.5) 일치 {ag['lowland_same_class_pct']:.1f}%\n"
        f"5m에서만 저지대 {ag['lowland_only_b']}개 · 90m에서만 {ag['lowland_only_a']}개",
        fontsize=9,
        va="top",
    )
    a3.text(15, 1.9, "1.5m = L 0.5", fontsize=8, ha="right", color=INK2)
    a3.legend(loc="lower right", fontsize=8.5, markerscale=3, frameon=False)
    for s in ("top", "right"):
        a3.spines[s].set_visible(False)

    # (라) 핵심 지표
    a4 = fig.add_subplot(gsp[1, 1])
    j90, j5 = c.summary["90m"], c.summary["5m"]
    mets = [
        ("침수흔적(H=1) 구간 중 저지대", lambda j: j["groups"]["H=1"]["L>=0.5 %"]),
        ("저지대 아닌 구간 중 H=1", lambda j: j["H=1 % among L<0.5"]),
        ("2022 새 침수율 — 저지대", lambda j: j["among no pre-2022 record: flooded2022 % | L>=0.5"]),
        ("2022 새 침수율 — 그 외", lambda j: j["among no pre-2022 record: flooded2022 % | L<0.5"]),
        ("전체 중 저지대(L≥0.5) 비율", lambda j: j["groups"]["all"]["L>=0.5 %"]),
    ]
    ys = np.arange(len(mets))[::-1]
    hgt = 0.36
    for k, (name, f) in enumerate(mets):
        v90, v5 = f(j90), f(j5)
        a4.barh(ys[k] + hgt / 2 + 0.01, v90, height=hgt, color=OTHER, zorder=2)
        a4.barh(ys[k] - hgt / 2 - 0.01, v5, height=hgt, color=BLUE, zorder=2)
        a4.text(v90 + 1, ys[k] + hgt / 2, f"{v90:.1f}", va="center", fontsize=9)
        a4.text(v5 + 1, ys[k] - hgt / 2, f"{v5:.1f}", va="center", fontsize=9)
        a4.text(0, ys[k] + hgt + 0.06, name, fontsize=10, va="bottom")
    a4.set_yticks([])
    a4.set_ylim(-0.6, len(mets) - 0.15)
    a4.set_xlim(0, 110)
    a4.set_xlabel("%")
    a4.xaxis.grid(True, color="#eeeeee", zorder=0)
    for s in ("top", "right", "left"):
        a4.spines[s].set_visible(False)
    a4.legend(
        [plt.Rectangle((0, 0), 1, 1, color=OTHER), plt.Rectangle((0, 0), 1, 1, color=BLUE)],
        ["90m", "5m"],
        loc="lower right",
        fontsize=9,
        frameon=False,
    )

    fig.canvas.draw()
    p1, p2 = a1.get_position(), a2.get_position()
    diff_colorbar(fig, p1.x0 + 0.22, p2.x1 - 0.22, p1.y0 - 0.03, lc)
    titles(fig, [a1, a2], ["(가) 90m: 주변보다 낮은 정도", "(나) 5m: 주변보다 낮은 정도"])
    titles(fig, [a3, a4], ["(다) 구간별 비교 (점 하나 = 보행 구간)", "(라) 핵심 지표 (%)"])
    fig.text(
        0.04,
        0.985,
        "해상도를 90m → 5m로 바꿔도 결론은 같다: 침수흔적 구간의 대부분이 주변보다 낮은 곳",
        ha="left",
        va="top",
        fontsize=16,
    )
    fig.text(0.04, 0.02, f"5m: {SRC_TOPO}. 90m: {SRC_90}. {SRC_COMMON}.", fontsize=8, color=INK2)
    return save(c, fig, "compare_90m_5m.png")


def dem_quality_fig(
    c: Ctx, dem5: str, dem5_contours: str, dem90: list[str], topo_dirs: list[str], qc: dict
) -> Path:
    with rasterio.open(dem5) as s:
        d5 = s.read(1, masked=True).filled(np.nan).astype("float64")
        tr5, crs5 = s.transform, s.crs
    with rasterio.open(dem5_contours) as s:
        dc = s.read(1, masked=True).filled(np.nan).astype("float64")
    d90, tr90, crs90 = read_dem(dem90)
    d90on5 = np.full(d5.shape, np.nan)
    reproject(
        d90,
        d90on5,
        src_transform=tr90,
        src_crs=crs90,
        src_nodata=np.nan,
        dst_transform=tr5,
        dst_crs=crs5,
        dst_nodata=np.nan,
        resampling=Resampling.nearest,
    )  # 90m 칸이 그대로 보이게
    P = pd.concat([gpd.read_file(f"{d}/{SPOT_LAYER}.shp") for d in topo_dirs], ignore_index=True)
    C = pd.concat([gpd.read_file(f"{d}/{CONTOUR_LAYER}.shp") for d in topo_dirs], ignore_index=True)
    W, gs = 900, c.gs
    wx0, wx1, wy0, wy1 = gs.x - W, gs.x + W, gs.y - W, gs.y + W
    ext = [tr5.c, tr5.c + tr5.a * d5.shape[1], tr5.f + tr5.e * d5.shape[0], tr5.f]
    P = P[(P.geometry.x > wx0) & (P.geometry.x < wx1) & (P.geometry.y > wy0) & (P.geometry.y < wy1)]
    C = C[C.intersects(gpd.GeoSeries.from_xy([gs.x], [gs.y]).buffer(W * 1.5).iloc[0])]
    ls = LightSource(azdeg=315, altdeg=45)
    cmap, vmin, vmax = plt.get_cmap("Blues_r"), 12, 45
    b = qc["below_lowest_contour"]
    fig, axs = plt.subplots(
        1, 3, figsize=(17, 6.2), gridspec_kw=dict(left=0.03, right=0.93, top=0.86, bottom=0.15, wspace=0.05)
    )
    panels = [
        (d90on5, "(가) 공개DEM 90m", "칸 하나가 90m — 강남역 골목 단위 높낮이는 안 보임"),
        (
            dc,
            "(나) 5m TIN · 등고선만",
            f"가장 낮은 등고선({b['lowest_contour_in_graph_m']:.0f}m) 안쪽이 평평 — 해당 면적의 "
            f"{b['contours_only_flat_at_lowest_pct']:.0f}%",
        ),
        (
            d5,
            "(다) 5m TIN · 등고선 + 표고점 (사용)",
            f"{b['lowest_contour_in_graph_m']:.0f}m 아래 바닥을 "
            f"표고점 {b['spots_below_lowest_contour']}개로 복원",
        ),
    ]
    for k, (ax, (arr, _, sub)) in enumerate(zip(axs, panels, strict=True)):
        a = np.clip(np.nan_to_num(arr, nan=vmax), vmin, vmax)
        rgb = ls.shade(a, cmap=cmap, vmin=vmin, vmax=vmax, vert_exag=3, dx=5, dy=5, blend_mode="soft")
        ax.imshow(rgb, extent=ext, origin="upper", interpolation="nearest")
        for lv, lw in ((15, 1.2), (20, 0.6)):
            for g in C[C[CONTOUR_Z] == lv].geometry:
                xy = np.asarray(g.coords)
                ax.plot(xy[:, 0], xy[:, 1], color=INK, lw=lw, alpha=0.8)
        if k == 2:
            ax.scatter(P.geometry.x, P.geometry.y, s=7, color="#ffffff", edgecolor=INK, lw=0.5, zorder=5)
        ax.plot(gs.x, gs.y, marker="*", ms=15, mfc="#ffd400", mec=INK, mew=0.9, zorder=10)
        ax.set_xlim(wx0, wx1), ax.set_ylim(wy0, wy1)
        ax.set_aspect("equal"), ax.set_xticks([]), ax.set_yticks([])
        ax.text(0, -0.03, sub, transform=ax.transAxes, fontsize=9.5, color=INK, va="top")
        ax.plot([wx0 + 60, wx0 + 560], [wy0 + 60, wy0 + 60], color=INK, lw=2.5, solid_capstyle="butt")
        ax.text(wx0 + 310, wy0 + 90, "500 m", ha="center", fontsize=9, path_effects=HALO)
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=plt.Normalize(vmin, vmax))
    cb = fig.colorbar(sm, cax=fig.add_axes([0.94, 0.15, 0.008, 0.71]))
    cb.set_label("고도 (m)", fontsize=9)
    cb.outline.set_visible(False)
    hs = [
        Line2D([], [], color=INK, lw=1.2),
        Line2D([], [], color=INK, lw=0.6),
        Line2D([], [], marker="o", ls="", mfc="white", mec=INK, ms=4),
    ]
    axs[2].legend(hs, ["15m 등고선", "20m 등고선", "표고점"], loc="upper right", fontsize=8.5, framealpha=0.9)
    cv = qc["spot_cv_5fold"]["graph_extent"]
    titles(fig, list(axs), [p[1] for p in panels])
    fig.text(0.03, 0.975, "DEM 품질 확인 — 강남역 반경 약 900m", ha="left", va="top", fontsize=15)
    fig.text(
        0.03,
        0.035,
        f"표고점 교차검증(5겹, 보행망 범위 {cv['n']}개): 평균오차 {cv['mae_m']}m · RMSE {cv['rmse_m']}m. "
        f"강남역 고도 5m {qc['gangnam_z']['with_spots']}m / 90m {qc['gangnam_z'].get('dem90', '-')}m. "
        f"음영은 고도 3배 과장. 출처: {SRC_TOPO}, {SRC_90}.",
        fontsize=8,
        color=INK2,
    )
    return save(c, fig, "dem_quality.png")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="저지대(L) 사전 분석 그림")
    p.add_argument("--gpkg", default="data/segments.gpkg")
    p.add_argument("--results", default=str(RESULTS_DIR), help="python -m experiments.lowland 결과 폴더")
    p.add_argument("--dem5", default="data/dem5.tif")
    p.add_argument("--dem5-contours", default="data/dem5_contours_only.tif")
    p.add_argument("--dem90", default="data/raw/dem90/*/*.img")
    p.add_argument("--topo", default="data/raw/topo5000/*")
    p.add_argument("--dpi", type=int, default=150, help="발표 슬라이드용은 200")
    args = p.parse_args(argv)

    set_korean_font()
    plt.rcParams.update(
        {
            "axes.unicode_minus": False,
            "font.size": 10,
            "text.color": INK,
            "axes.labelcolor": "#444444",
            "xtick.color": INK2,
            "ytick.color": INK2,
            "axes.edgecolor": "#bbbbbb",
        }
    )
    res = Path(args.results)
    seg = gpd.read_file(args.gpkg, layer="segments")
    tables = {
        k: pd.read_csv(res / f"segment_L_{k}.csv")
        .set_index("segment_id")
        .loc[seg["segment_id"]]
        .reset_index()
        for k in ("90m", "5m")
    }
    c = Ctx(seg, tables, json.loads((res / "summary.json").read_text()), res, args.dpi)
    made = [three_panel(c, "5m"), three_panel(c, "90m"), compare_fig(c)]
    topo_dirs = sorted(d for d in glob.glob(args.topo) if Path(d, f"{CONTOUR_LAYER}.shp").exists())
    dem90 = sorted(glob.glob(args.dem90))
    if topo_dirs and dem90 and Path(args.dem5).exists() and Path(args.dem5_contours).exists():
        qc = json.loads((res / "dem5_qc.json").read_text())
        made.append(dem_quality_fig(c, args.dem5, args.dem5_contours, dem90, topo_dirs, qc))
    else:
        print("원본 DEM·지형도가 없어 dem_quality.png 는 건너뜀 (docs/lowland.md 1장)")
    for f in made:
        print(f"저장: {f}")


if __name__ == "__main__":
    main()
