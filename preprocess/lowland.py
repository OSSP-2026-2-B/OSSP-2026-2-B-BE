"""저지대(L) 정적 요인: DEM 으로 구간별 L 을 계산해 data/segments.gpkg 에 열로 넣는다.

    L(e) = clip( max(반경 200m 평균고도 - z, 반경 1km 평균고도 - z) ÷ 3m , 0, 1 )   (수정 기획서 5장)

- z: 구간 중점 고도 (DEM 양선형 보간). 반경 평균은 원형 커널 FFT 합성곱 (NaN 칸은 빼고 평균)
- DEM: 1:5000 수치지형도 → TIN 5m (python -m preprocess.dem5 → data/dem5.tif). 받는 방법은 docs/lowland.md
- 결과 열: L (0~1), L_diff_m (주변 평균보다 낮은 정도, m). 보행망을 다시 받지 않으므로 구간 번호는 그대로
- 위험도에서 L 이 언제 깨어나는지(a·b)는 app/config.py risk_l_* (docs/lowland.md 7장)

실행 (레포 최상위 폴더에서)
    python -m preprocess.dem5       # 5m DEM (처음 한 번, 원본 지형도 필요)
    python -m preprocess.lowland    # data/segments.gpkg 에 L·L_diff_m 추가 (같은 파일을 고쳐 씀)
"""

import argparse
import math
import os
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.merge import merge
from scipy import ndimage, signal

from app.config import Settings, settings

NODATA = -9999.0


def read_dem(paths: list[str]) -> tuple[np.ndarray, "rasterio.Affine", "rasterio.crs.CRS"]:
    """DEM 도엽 여러 장을 합쳐 (고도 배열[nodata=NaN], transform, crs)"""
    srcs = [rasterio.open(p) for p in paths]
    try:
        dem, transform = merge(srcs, nodata=NODATA)
        crs = srcs[0].crs
    finally:
        for src in srcs:
            src.close()
    dem = dem[0].astype("float64")
    return np.where(dem > -9000, dem, np.nan), transform, crs


def focal_mean(arr: np.ndarray, radius_m: float, res: float) -> tuple[np.ndarray, int]:
    """원형 반경 안 평균 (NaN 칸은 빼고 평균). 반환: (평균 배열, 커널 칸 수)"""
    r = radius_m / res
    n = int(math.ceil(r))
    yy, xx = np.mgrid[-n : n + 1, -n : n + 1]
    k = ((xx**2 + yy**2) <= r**2).astype(float)
    filled = np.where(np.isnan(arr), 0, arr)
    w = (~np.isnan(arr)).astype(float)
    total = signal.fftconvolve(filled, k, mode="same")
    count = signal.fftconvolve(w, k, mode="same")
    return total / np.maximum(count, 1e-9), int(k.sum())


def sample(arr: np.ndarray, transform, xs, ys) -> np.ndarray:
    """좌표(DEM 좌표계) → 픽셀 중심 기준 양선형 보간"""
    inv = ~transform
    xs, ys = np.atleast_1d(xs).astype(float), np.atleast_1d(ys).astype(float)
    cols, rows = inv.a * xs + inv.b * ys + inv.c, inv.d * xs + inv.e * ys + inv.f
    return ndimage.map_coordinates(arr, [rows - 0.5, cols - 0.5], order=1, mode="nearest")


def lowland_score(diff_m, full_m: float | None = None, s: Settings = settings):
    """주변보다 낮은 정도(m) → L (0~1). full_m(기본 3m) 이상 낮으면 1"""
    full = s.lowland_full_m if full_m is None else full_m
    return np.clip(np.asarray(diff_m, dtype=float) / full, 0, 1)


def lowland_fields(dem: np.ndarray, res: float, s: Settings = settings) -> dict:
    """반경 200m·1km 평균고도 격자 (DEM 과 같은 모양)와 커널 칸 수"""
    m_local, k_local = focal_mean(dem, s.lowland_radius_local_m, res)
    m_wide, k_wide = focal_mean(dem, s.lowland_radius_wide_m, res)
    return {"local": m_local, "wide": m_wide, "kernel_px_local": k_local, "kernel_px_wide": k_wide}


def segment_values(seg: gpd.GeoDataFrame, dem: np.ndarray, fields: dict, transform, crs,
                   s: Settings = settings) -> pd.DataFrame:
    """구간마다 z·diff200·diff1k·L·L_diff_m (L_diff_m = max(diff200, diff1k))"""
    mid = gpd.GeoSeries(seg.geometry.interpolate(0.5, normalized=True), crs=seg.crs).to_crs(crs)
    xs, ys = mid.x.values, mid.y.values
    z = sample(dem, transform, xs, ys)
    diff200 = sample(fields["local"], transform, xs, ys) - z
    diff1k = sample(fields["wide"], transform, xs, ys) - z
    diff = np.maximum(diff200, diff1k)
    return pd.DataFrame({"segment_id": seg["segment_id"].values, "z": z, "diff200": diff200, "diff1k": diff1k,
                         "L": lowland_score(diff, s=s), "L_diff_m": diff})


def write_lowland_columns(gpkg: str | Path, values: pd.DataFrame) -> gpd.GeoDataFrame:
    """segments 레이어에 L·L_diff_m 열을 넣어 같은 파일로 저장 (nodes 레이어는 그대로).
    임시 파일에 두 레이어를 다 쓴 뒤 바꿔치기해서, 중간에 실패해도 원래 파일이 남는다."""
    gpkg = Path(gpkg)
    seg = gpd.read_file(gpkg, layer="segments")
    nodes = gpd.read_file(gpkg, layer="nodes")
    v = values.set_index("segment_id").reindex(seg["segment_id"])
    if v["L"].isna().any():
        raise ValueError(f"DEM 범위 밖이라 L 을 못 구한 구간이 {int(v['L'].isna().sum())}개 있습니다")
    seg = seg.drop(columns=[c for c in ("L", "L_diff_m") if c in seg.columns])
    geom = seg.pop("geometry")
    seg["L"] = v["L"].round(3).to_numpy()
    seg["L_diff_m"] = v["L_diff_m"].round(2).to_numpy()
    seg = gpd.GeoDataFrame(seg, geometry=geom, crs=geom.crs)
    fd, tmp = tempfile.mkstemp(suffix=".gpkg", dir=gpkg.parent)
    os.close(fd)
    os.remove(tmp)
    seg.to_file(tmp, layer="segments", driver="GPKG")
    nodes.to_file(tmp, layer="nodes", driver="GPKG", mode="a")
    os.replace(tmp, gpkg)
    return seg


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="저지대 L 을 data/segments.gpkg 에 추가")
    p.add_argument("--gpkg", default=settings.segments_path)
    p.add_argument("--dem", default=settings.lowland_dem_path,
                   help="python -m preprocess.dem5 결과 (쉼표로 여러 장)")
    args = p.parse_args(argv)

    dem, transform, crs = read_dem(args.dem.split(","))
    seg = gpd.read_file(args.gpkg, layer="segments")
    values = segment_values(seg, dem, lowland_fields(dem, transform.a), transform, crs)
    out = write_lowland_columns(args.gpkg, values)
    low = out["L"] >= settings.lowland_min_l
    print(f"구간 {len(out):,}개: 저지대(L≥{settings.lowland_min_l}) {int(low.sum()):,}개 "
          f"({low.mean() * 100:.1f}%), L=1 {int((out['L'] >= 1).sum()):,}개 → {args.gpkg}")


if __name__ == "__main__":
    main()
