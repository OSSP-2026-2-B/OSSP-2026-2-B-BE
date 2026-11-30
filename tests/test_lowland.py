"""저지대(L) 사전 분석: 가상 지형으로 계산 함수 확인 (실제 DEM·지형도 없이)"""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString

from experiments.lowland import (
    agreement,
    focal_mean,
    lowland_score,
    sample,
    segment_lowland,
    summarize,
    threshold_table,
)
from experiments.lowland_dem5 import contour_points, dedupe, spot_cross_validation, tin_grid, triangle_stats


def bowl(n=81, res=10.0, depth=6.0, radius_m=150.0):
    """가운데가 depth 만큼 오목한 평지 (n×n 칸, 칸 크기 res). 바깥은 고도 20m"""
    yy, xx = np.mgrid[0:n, 0:n]
    c = (n - 1) / 2
    r = np.hypot(xx - c, yy - c) * res
    z = 20.0 - depth * np.clip(1 - r / radius_m, 0, 1)
    return z, from_origin(0, n * res, res, res)


def test_lowland_score_clip():
    assert lowland_score([-2.0, 0.0, 1.5, 3.0, 6.0]).tolist() == [0.0, 0.0, 0.5, 1.0, 1.0]


def test_focal_mean_flat_and_nan():
    z = np.full((30, 30), 12.0)
    z[0, :] = np.nan  # NaN 칸은 평균에서 빠짐
    m, k = focal_mean(z, 50, 10)
    assert k == 81  # 반경 5칸 원 안 칸 수
    assert np.allclose(m[1:], 12.0)


def test_focal_mean_bowl_center_is_lower_than_surroundings():
    z, tr = bowl()
    m, _ = focal_mean(z, 200, tr.a)
    c = z.shape[0] // 2
    assert m[c, c] - z[c, c] > 3.0  # 가운데는 주변 평균보다 3m 넘게 낮음 → L = 1
    assert abs(m[2, 2] - z[2, 2]) < 0.5  # 가장자리 평지는 주변과 비슷


def test_sample_bilinear_on_plane():
    tr = from_origin(0, 100, 10, 10)  # 10×10 칸, 칸 중심 x = 5, 15, ...
    cols = np.arange(10) * 10 + 5.0
    z = np.tile(cols, (10, 1))  # 고도 = x
    assert np.allclose(sample(z, tr, [5.0, 20.0, 47.5], [50.0, 50.0, 50.0]), [5.0, 20.0, 47.5])


def segments_on_bowl(tr, n):
    """오목한 곳 가운데 구간(H=1, 2011·2022 침수)과 가장자리 구간(기록 없음 / 2022 처음 침수)"""
    size = n * tr.a
    mid = size / 2
    lines = [
        LineString([(mid - 10, mid), (mid + 10, mid)]),  # 가운데 (낮음)
        LineString([(20, 20), (40, 20)]),  # 가장자리 (평지)
        LineString([(size - 40, size - 20), (size - 20, size - 20)]),
    ]
    return gpd.GeoDataFrame(
        {
            "segment_id": [1, 2, 3],
            "H": [1.0, 0.0, 0.5],
            "H_years": ["2011,2022", "", "2022"],
            "U_flag": [0, 0, 1],
            "length": [20.0, 20.0, 20.0],
        },
        geometry=lines,
        crs=5186,
    )


def test_segment_lowland_and_summary():
    z, tr = bowl()
    seg = segments_on_bowl(tr, z.shape[0])
    df, info = segment_lowland(seg, z, tr, "EPSG:5186")
    assert df["segment_id"].tolist() == [1, 2, 3]
    assert df.loc[0, "L"] == 1.0 and df.loc[0, "L_diff_m"] > 3.0
    assert df.loc[1, "L"] < 0.5 and df.loc[2, "L"] < 0.5
    assert info["dem"]["res_m"] == 10.0
    s = summarize(seg, df)
    assert s["groups"]["H=1"]["L>=0.5 %"] == 100.0
    assert s["H=1 % among L<0.5"] == 0.0
    # 2010~2019 기록이 없던 구간(2·3번) 중 2022 침수: 저지대 없음 / 그 외 2개 중 1개
    assert s["among no pre-2022 record: flooded2022 % | L>=0.5"] is None
    assert s["among no pre-2022 record: flooded2022 % | L<0.5"] == 50.0


def test_threshold_table_and_agreement():
    seg = pd.DataFrame(
        {"H": [1.0, 1.0, 0.0, 0.0], "H_years": ["2022", "2010,2022", "", "2022"], "U_flag": 0, "length": 25.0}
    )
    rows = threshold_table(seg, [9.0, 4.0, 0.0, 2.0])
    r15 = rows[0]
    assert r15["t_m"] == 1.5 and r15["share_pct"] == 75.0 and r15["H1_capture_pct"] == 100.0
    assert r15["new22_hi_pct"] == 100.0 and r15["new22_lo_pct"] == 0.0  # 2010 기록 구간은 제외
    a = pd.DataFrame(
        {
            "z": [10.0, 11, 12, 13],
            "diff200": [0.0, 2, 0, 0],
            "L_diff_m": [9.0, 4, 0, 2],
            "L": [1.0, 1, 0, 0.67],
        }
    )
    b = a.assign(L=[1.0, 1, 0.6, 0.67], L_diff_m=[9.0, 4, 1.8, 2])
    ag = agreement(seg, a, b)
    assert ag["lowland_same_class_pct"] == 75.0
    assert ag["lowland_only_a"] == 0 and ag["lowland_only_b"] == 1 and ag["H1_among_only_b"] == 0


def test_contour_points_densify_to_5m():
    c = gpd.GeoDataFrame({"등고수치": [15.0]}, geometry=[LineString([(0, 0), (20, 0)])], crs=5186)
    xy, z = contour_points(c, 5.0)
    assert len(xy) == 5 and np.allclose(np.diff(xy[:, 0]), 5.0) and (z == 15.0).all()


def test_dedupe_averages_same_location():
    xy, z = dedupe(np.array([[1.0, 2.0], [1.0, 2.0], [3.0, 4.0]]), np.array([10.0, 12.0, 5.0]))
    assert len(xy) == 2 and sorted(z.tolist()) == [5.0, 11.0]


def test_tin_is_exact_on_a_plane():
    rng = np.random.default_rng(0)
    pts = np.vstack([rng.uniform(0, 100, (200, 2)), [[0, 0], [100, 0], [0, 100], [100, 100]]])
    plane = lambda x, y: 0.2 * x - 0.1 * y + 15  # noqa: E731
    gx, gy = np.meshgrid(np.arange(10, 90, 5.0), np.arange(10, 90, 5.0))
    _, grid = tin_grid(pts, plane(pts[:, 0], pts[:, 1]), gx, gy)
    assert np.allclose(grid, plane(gx, gy))  # 선형 보간은 평면을 그대로 재현


def test_flat_triangles_without_spot_heights():
    """같은 높이 등고선(사각형 테두리)만 있으면 안쪽이 평평 → 표고점 하나로 사라짐"""
    ring = np.array([[0, 0], [100, 0], [100, 100], [0, 100]], float)
    ring_z = np.full(4, 15.0)
    tri, _ = tin_grid(ring, ring_z, np.array([50.0]), np.array([50.0]))
    flat, area, _, _ = triangle_stats(tri, ring_z)
    assert flat.all()
    pts, z = np.vstack([ring, [[50, 50]]]), np.append(ring_z, 12.0)
    tri2, center = tin_grid(pts, z, np.array([50.0]), np.array([50.0]))
    flat2, _, _, _ = triangle_stats(tri2, z)
    assert not flat2.any() and center[0] == pytest.approx(12.0)


def test_spot_cross_validation_on_plane():
    rng = np.random.default_rng(1)
    plane = lambda xy: 0.05 * xy[:, 0] + 0.02 * xy[:, 1] + 10  # noqa: E731
    cxy = np.array(
        [[x, y] for x in np.linspace(0, 100, 11) for y in (0.0, 100.0)]
        + [[x, y] for y in np.linspace(0, 100, 11) for x in (0.0, 100.0)]
    )
    pxy = rng.uniform(10, 90, (40, 2))
    err = spot_cross_validation(cxy, plane(cxy), pxy, plane(pxy))
    assert not np.isnan(err).any()
    assert (
        np.abs(err).max() < 1e-3
    )  # 평면이면 빠진 점도 맞힘 (중복 제거에서 좌표를 1cm 로 반올림한 만큼만 차이)
