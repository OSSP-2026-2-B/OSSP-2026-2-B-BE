"""1:5000 수치지형도 등고선·표고점 → TIN(Delaunay 선형 보간) → 5m DEM + 품질 확인 (저지대 L 의 입력).

입력 (docs/lowland.md 1장): 국토정보플랫폼 1:5000 수치지형도 v2.0 SHP, 도엽마다 폴더 하나
- 등고선 N3L_F0010000 (속성 등고수치, 주곡선·계곡선 5m 간격)
- 표고점 N3P_F0020000 (속성 수치, 0.1m)
- 좌표계 EPSG:5186 (보행 구간 data/segments.gpkg 와 같음)

방법
1. 등고선 꼭짓점을 5m 간격으로 채운다 → 삼각형이 등고선을 가로지르지 않게
2. 표고점을 더한다 → 가장 낮은 등고선 안쪽(= 강남역 분지 바닥)이 평평해지지 않게
3. Delaunay 삼각망 + 삼각형 안 평면 보간 → 5m 격자 (측정값을 그대로 지나고, 없는 봉우리·웅덩이를 만들지 않음)

실행 (레포 최상위 폴더에서)
    python -m preprocess.dem5
결과: data/dem5.tif · data/dem5_contours_only.tif (git 에 안 올라감), experiments/results/lowland/dem5_qc.json
"""

import argparse
import glob
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import shapely
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject
from scipy.interpolate import LinearNDInterpolator
from scipy.spatial import Delaunay

from preprocess.lowland import NODATA, read_dem, sample

RES_M = 5.0  # DEM 격자 — 1:5000 주곡선 간격과 같음 (1m 는 새 정보 없이 계산만 무거움)
DENSIFY_M = 5.0  # 등고선 꼭짓점 최대 간격
DEM_PAD_M = 1100.0  # 그래프 범위 + 1.1km 까지 (반경 1km 평균에 필요한 범위 + 여유)
PT_PAD_M = 1600.0  # TIN 점은 더 넓게 (가장자리 삼각형 불안정 방지)
CONTOUR_LAYER, SPOT_LAYER = "N3L_F0010000", "N3P_F0020000"
CONTOUR_Z, SPOT_Z = "등고수치", "수치"
GANGNAM = (127.0276, 37.4979)   # 품질 확인 기준점 (강남역)
QC_PATH = "experiments/results/lowland/dem5_qc.json"


# ---------- 계산 (순수 함수) ----------


def read_topo(dirs: list[str]) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """도엽 폴더들에서 등고선·표고점 레이어를 읽어 합친다 (EPSG:5186)"""
    c = pd.concat([gpd.read_file(f"{d}/{CONTOUR_LAYER}.shp") for d in dirs], ignore_index=True)
    p = pd.concat([gpd.read_file(f"{d}/{SPOT_LAYER}.shp") for d in dirs], ignore_index=True)
    c, p = gpd.GeoDataFrame(c, geometry="geometry"), gpd.GeoDataFrame(p, geometry="geometry")
    for g in (c, p):
        if g.crs is None or g.crs.to_epsg() != 5186:
            raise ValueError(f"좌표계가 EPSG:5186 이 아닙니다: {g.crs}")
    return c, p


def contour_points(contours: gpd.GeoDataFrame, step_m: float = DENSIFY_M) -> tuple[np.ndarray, np.ndarray]:
    """등고선을 step_m 이하 간격으로 촘촘히 한 꼭짓점 (xy, z)"""
    dense = shapely.segmentize(contours.geometry.values, step_m)
    xy, idx = shapely.get_coordinates(dense, return_index=True)
    return xy, contours[CONTOUR_Z].to_numpy(dtype=float)[idx]


def dedupe(xy: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """같은 위치(1cm) 점은 평균 하나로 (도엽 경계에서 등고선 끝점이 겹침)"""
    df = pd.DataFrame({"x": np.round(xy[:, 0], 2), "y": np.round(xy[:, 1], 2), "z": z})
    g = df.groupby(["x", "y"], as_index=False)["z"].mean()
    return g[["x", "y"]].to_numpy(), g["z"].to_numpy()


def tin_grid(xy: np.ndarray, z: np.ndarray, gx: np.ndarray, gy: np.ndarray) -> tuple[Delaunay, np.ndarray]:
    """Delaunay 삼각망 + 선형 보간으로 격자 (gx, gy) 값. 삼각망 밖은 NaN"""
    tri = Delaunay(xy)
    return tri, LinearNDInterpolator(tri, z)(gx, gy)


def triangle_stats(tri: Delaunay, z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """삼각형마다 (평평 여부, 면적, 무게중심 x, y). 평평 = 세 꼭짓점 높이가 같음"""
    v = tri.points[tri.simplices]
    zz = z[tri.simplices]
    flat = (zz.max(1) - zz.min(1)) < 1e-6
    area = 0.5 * np.abs(
        (v[:, 1, 0] - v[:, 0, 0]) * (v[:, 2, 1] - v[:, 0, 1])
        - (v[:, 2, 0] - v[:, 0, 0]) * (v[:, 1, 1] - v[:, 0, 1])
    )
    return flat, area, v[:, :, 0].mean(1), v[:, :, 1].mean(1)


def spot_cross_validation(cxy, cz, pxy, pz, folds: int = 5, seed: int = 42) -> np.ndarray:
    """표고점 교차검증: 표고점 1/folds 를 빼고 TIN 을 만들어 빠진 점의 높이를 예측 (예측 - 실제)"""
    fold = np.random.default_rng(seed).integers(0, folds, len(pxy))
    pred = np.full(len(pxy), np.nan)
    for k in range(folds):
        keep = fold != k
        xy_k, z_k = dedupe(np.vstack([cxy, pxy[keep]]), np.concatenate([cz, pz[keep]]))
        pred[~keep] = LinearNDInterpolator(Delaunay(xy_k), z_k)(pxy[~keep])
    return pred - pz


def error_stats(err: np.ndarray) -> dict:
    e = err[~np.isnan(err)]
    return {
        "n": int(len(e)),
        "bias_m": round(float(e.mean()), 2),
        "mae_m": round(float(np.abs(e).mean()), 2),
        "rmse_m": round(float(np.sqrt((e**2).mean())), 2),
        "p95_abs_m": round(float(np.percentile(np.abs(e), 95)), 2),
    }


# ---------- 실행 ----------


def build(
    topo_dirs: list[str], seg: gpd.GeoDataFrame, dem90_paths: list[str], out_dir: Path, qc_path: Path
) -> dict:
    gx0, gy0, gx1, gy1 = seg.total_bounds
    x0, x1 = np.floor((gx0 - DEM_PAD_M) / RES_M) * RES_M, np.ceil((gx1 + DEM_PAD_M) / RES_M) * RES_M
    y0, y1 = np.floor((gy0 - DEM_PAD_M) / RES_M) * RES_M, np.ceil((gy1 + DEM_PAD_M) / RES_M) * RES_M
    pt_box = shapely.box(gx0 - PT_PAD_M, gy0 - PT_PAD_M, gx1 + PT_PAD_M, gy1 + PT_PAD_M)

    C, P = read_topo(topo_dirs)
    C = C[C.intersects(pt_box)].copy()
    C["geometry"] = C.geometry.intersection(pt_box)
    P = P[P.within(pt_box)].copy()

    cxy, cz = contour_points(C)
    pxy, pz = shapely.get_coordinates(P.geometry.values), P[SPOT_Z].to_numpy(dtype=float)
    xy_all, z_all = dedupe(np.vstack([cxy, pxy]), np.concatenate([cz, pz]))
    xy_con, z_con = dedupe(cxy, cz)

    xs = x0 + RES_M / 2 + RES_M * np.arange(int((x1 - x0) / RES_M))
    ys = y1 - RES_M / 2 - RES_M * np.arange(int((y1 - y0) / RES_M))
    GX, GY = np.meshgrid(xs, ys)
    tri, dem = tin_grid(xy_all, z_all, GX, GY)
    tri_c, dem_c = tin_grid(xy_con, z_con, GX, GY)  # 비교용: 등고선만 (표고점 없음)

    transform = from_origin(x0, y1, RES_M, RES_M)
    profile = dict(
        driver="GTiff",
        height=dem.shape[0],
        width=dem.shape[1],
        count=1,
        dtype="float32",
        crs="EPSG:5186",
        transform=transform,
        nodata=NODATA,
        compress="deflate",
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, arr in (("dem5.tif", dem), ("dem5_contours_only.tif", dem_c)):
        with rasterio.open(out_dir / name, "w", **profile) as dst:
            dst.write(np.where(np.isnan(arr), NODATA, arr).astype("float32"), 1)

    # ---- 품질 확인 ----
    gs = (
        gpd.GeoSeries.from_xy([GANGNAM[0]], [GANGNAM[1]], crs=4326)
        .to_crs(5186)
        .iloc[0]
    )
    dem_box, graph_box = shapely.box(x0, y0, x1, y1), shapely.box(gx0, gy0, gx1, gy1)

    def flat_share(t, z):
        flat, area, cx, cy = triangle_stats(t, z)
        near = (cx - gs.x) ** 2 + (cy - gs.y) ** 2 <= 500**2
        res = {
            k: round(float(area[m & flat].sum() / area[m].sum() * 100), 1)
            for k, m in (
                ("dem_extent", shapely.contains_xy(dem_box, cx, cy)),
                ("graph_extent", shapely.contains_xy(graph_box, cx, cy)),
                ("gangnam_500m", near),
            )
        }
        res["gangnam_500m_largest_flat_m2"] = (
            round(float(area[near & flat].max()), 0) if (near & flat).any() else 0
        )
        return res

    def at(arr, x, y):
        return round(float(sample(np.nan_to_num(arr), transform, x, y)[0]), 1)

    in_graph = (GX >= gx0) & (GX <= gx1) & (GY >= gy0) & (GY <= gy1)
    low = float(C[C.intersects(graph_box)][CONTOUR_Z].min())
    below = in_graph & (dem < low)
    Pg = P[P.within(graph_box)]
    err = spot_cross_validation(cxy, cz, pxy, pz)
    in_g = shapely.contains_xy(graph_box, pxy[:, 0], pxy[:, 1])
    qc = {
        "inputs": {
            "sheets": [Path(d).name for d in topo_dirs],
            "contours_in_box": int(len(C)),
            "contour_types": C["구분"].value_counts().to_dict() if "구분" in C else {},
            "spots_in_box": int(len(P)),
            "contour_levels_min_max": [float(C[CONTOUR_Z].min()), float(C[CONTOUR_Z].max())],
            "tin_points": int(len(xy_all)),
            "tin_points_from_contours": int(len(xy_con)),
            "tin_triangles": int(len(tri.simplices)),
        },
        "dem": {
            "res_m": RES_M,
            "crs": "EPSG:5186",
            "shape": list(dem.shape),
            "extent_5186": [x0, y0, x1, y1],
            "nan_cells": int(np.isnan(dem).sum()),
            "z_min_max": [round(float(np.nanmin(dem)), 1), round(float(np.nanmax(dem)), 1)],
        },
        "flat_triangles_area_pct": {
            "with_spots": flat_share(tri, z_all),
            "contours_only": flat_share(tri_c, z_con),
        },
        "gangnam_z": {"with_spots": at(dem, gs.x, gs.y), "contours_only": at(dem_c, gs.x, gs.y)},
        "below_lowest_contour": {
            "lowest_contour_in_graph_m": low,
            "area_km2": round(float(below.sum() * RES_M * RES_M / 1e6), 3),
            "share_of_graph_extent_pct": round(float(below.sum() / in_graph.sum() * 100), 1),
            "spots_below_lowest_contour": int((Pg[SPOT_Z] < low).sum()),
            "spots_in_graph_extent": int(len(Pg)),
            "contours_only_flat_at_lowest_pct": round(
                float((np.abs(dem_c[below] - low) < 1e-6).mean() * 100), 1
            ),
        },
        "spot_cv_5fold": {"all": error_stats(err), "graph_extent": error_stats(err[in_g])},
    }

    # 5m 를 90m 격자로 평균 → 공개DEM 90m 와 비교 (5m 가 90m 칸을 99% 이상 덮는 칸만)
    if dem90_paths:
        d90, tr90, crs90 = read_dem(dem90_paths)
        agg, cov = np.full(d90.shape, np.nan), np.zeros(d90.shape)
        reproject(
            dem,
            agg,
            src_transform=transform,
            src_crs="EPSG:5186",
            src_nodata=np.nan,
            dst_transform=tr90,
            dst_crs=crs90,
            dst_nodata=np.nan,
            resampling=Resampling.average,
        )
        reproject(
            (~np.isnan(dem)).astype("float64"),
            cov,
            src_transform=transform,
            src_crs="EPSG:5186",
            dst_transform=tr90,
            dst_crs=crs90,
            resampling=Resampling.average,
        )
        m = (cov >= 0.99) & ~np.isnan(agg) & ~np.isnan(d90)
        dd = agg[m] - d90[m]
        g90 = gpd.GeoSeries([gs], crs=5186).to_crs(crs90).iloc[0]
        qc["gangnam_z"]["dem90"] = round(float(sample(d90, tr90, g90.x, g90.y)[0]), 1)
        qc["vs_dem90"] = {
            "cells": int(m.sum()),
            "mean_diff_5m_minus_90m": round(float(dd.mean()), 2),
            "rmse_m": round(float(np.sqrt((dd**2).mean())), 2),
            "mae_m": round(float(np.abs(dd).mean()), 2),
            "p95_abs_m": round(float(np.percentile(np.abs(dd), 95)), 2),
            "max_abs_m": round(float(np.abs(dd).max()), 2),
            "corr": round(float(np.corrcoef(agg[m], d90[m])[0, 1]), 4),
        }

    qc_path.parent.mkdir(parents=True, exist_ok=True)
    qc_path.write_text(json.dumps(qc, ensure_ascii=False, indent=1))
    return qc


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="1:5000 수치지형도 → TIN 5m DEM")
    p.add_argument("--topo", default="data/raw/topo5000/*", help="도엽 폴더 glob (폴더마다 SHP 한 벌)")
    p.add_argument("--gpkg", default="data/segments.gpkg")
    p.add_argument("--dem90", default="data/raw/dem90/*/*.img", help="비교용 공개DEM 90m (없으면 비교 생략)")
    p.add_argument("--out", default="data", help="DEM GeoTIFF 저장 폴더")
    p.add_argument("--qc", default=QC_PATH)
    args = p.parse_args(argv)

    dirs = sorted(d for d in glob.glob(args.topo) if Path(d, f"{CONTOUR_LAYER}.shp").exists())
    if not dirs:
        raise SystemExit(
            f"등고선 레이어({CONTOUR_LAYER}.shp)가 있는 도엽 폴더가 없습니다: {args.topo} "
            "(docs/lowland.md 1장)"
        )
    seg = gpd.read_file(args.gpkg, layer="segments")
    qc = build(dirs, seg, sorted(glob.glob(args.dem90)), Path(args.out), Path(args.qc))
    cv = qc["spot_cv_5fold"]["graph_extent"]
    print(
        f"도엽 {len(dirs)}장 · TIN 점 {qc['inputs']['tin_points']:,}개 → 5m DEM {qc['dem']['shape']} "
        f"→ {Path(args.out) / 'dem5.tif'}"
    )
    print(f"표고점 교차검증(보행망 범위 {cv['n']}개): 평균오차 {cv['mae_m']}m · RMSE {cv['rmse_m']}m")
    flat = qc["flat_triangles_area_pct"]
    print(
        f"평평한 삼각형(강남역 500m): 등고선만 {flat['contours_only']['gangnam_500m']}%"
        f" → 표고점 포함 {flat['with_spots']['gangnam_500m']}%"
    )
    if "vs_dem90" in qc:
        v = qc["vs_dem90"]
        print(
            f"공개DEM 90m 와 비교: 평균 차 {v['mean_diff_5m_minus_90m']}m · RMSE {v['rmse_m']}m"
            f" · 상관 {v['corr']}"
        )
    print(f"품질 확인 저장: {args.qc}")


if __name__ == "__main__":
    main()
