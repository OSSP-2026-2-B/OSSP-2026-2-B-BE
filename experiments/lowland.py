"""저지대(L) 사전 분석 — DEM 으로 구간별 L 을 계산해 침수이력 H 와 비교한다 (발표 디펜스용).

서비스 위험도에는 넣지 않는다 (시연 수치·α 를 다시 맞춰야 하고, 3m 기준이 이 분지에서 포화).
교수님 피드백 '침수 이유와 위험 선정의 설득력'에 답하려고, 침수흔적(H)이 지형적으로 낮은 곳에
몰려 있는지, 기록이 없던 곳의 2022년 침수를 저지대가 미리 가리켰는지 확인한다.

    L(e) = clip( max(반경 200m 평균고도 - z, 반경 1km 평균고도 - z) / 3m , 0, 1 )   (수정 기획서 5장)

- z: 구간 중점 고도 (DEM 양선형 보간)
- 원형 반경 평균은 FFT 합성곱 (5m 격자 1km 반경 = 약 12만 칸이어도 1~2초)
- 두 DEM 을 같은 방법으로 돌려 비교한다: 공개DEM 90m / 1:5000 수치지형도 TIN 5m (experiments/lowland_dem5.py)

실행 (레포 최상위 폴더에서, 데이터 준비는 docs/lowland.md)
    python -m experiments.lowland_dem5      # 먼저 5m DEM → data/dem5.tif
    python -m experiments.lowland
결과: experiments/results/lowland/ 에 구간별 CSV(90m·5m), 요약 JSON, 기준값 표 CSV
"""

import argparse
import glob
import json
import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.merge import merge
from scipy import ndimage, signal

RESULTS_DIR = Path("experiments/results/lowland")
NODATA = -9999.0
RADIUS_LOCAL_M = 200.0
RADIUS_WIDE_M = 1000.0
FULL_M = 3.0  # 주변보다 3m 낮으면 L = 1
LOWLAND_L = 0.5  # 저지대 판정 (= 주변보다 1.5m 이상 낮음)
THRESHOLDS_M = (1.5, 3.0, 5.0, 8.0, 10.0)
LANDMARKS = {  # 기준점 (위경도는 대략)
    "강남역": (127.0276, 37.4979),
    "역삼역": (127.0365, 37.5006),
    "신논현역": (127.0251, 37.5046),
    "교대역": (127.0141, 37.4934),
    "양재역": (127.0346, 37.4841),
}


# ---------- 계산 (순수 함수) ----------


def read_dem(paths: list[str]) -> tuple[np.ndarray, "rasterio.Affine", "rasterio.crs.CRS"]:
    """DEM 도엽 여러 장을 합쳐 (고도 배열[nodata=NaN], transform, crs)"""
    srcs = [rasterio.open(p) for p in paths]
    try:
        dem, transform = merge(srcs, nodata=NODATA)
        crs = srcs[0].crs
    finally:
        for s in srcs:
            s.close()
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
    s = signal.fftconvolve(filled, k, mode="same")
    c = signal.fftconvolve(w, k, mode="same")
    return s / np.maximum(c, 1e-9), int(k.sum())


def sample(arr: np.ndarray, transform, xs, ys) -> np.ndarray:
    """좌표(DEM 좌표계) → 픽셀 중심 기준 양선형 보간"""
    inv = ~transform
    xs, ys = np.atleast_1d(xs).astype(float), np.atleast_1d(ys).astype(float)
    cols, rows = inv.a * xs + inv.b * ys + inv.c, inv.d * xs + inv.e * ys + inv.f
    return ndimage.map_coordinates(arr, [rows - 0.5, cols - 0.5], order=1, mode="nearest")


def lowland_score(diff_m, full_m: float = FULL_M):
    """주변보다 낮은 정도(m) → L (0~1)"""
    return np.clip(np.asarray(diff_m) / full_m, 0, 1)


def segment_lowland(seg: gpd.GeoDataFrame, dem: np.ndarray, transform, crs) -> tuple[pd.DataFrame, dict]:
    """구간마다 z·diff200·diff1k·L. 반환: (구간 표, DEM 정보·기준점 고도)"""
    res = transform.a
    m_local, k_local = focal_mean(dem, RADIUS_LOCAL_M, res)
    m_wide, k_wide = focal_mean(dem, RADIUS_WIDE_M, res)
    mid = gpd.GeoSeries(seg.geometry.interpolate(0.5, normalized=True), crs=seg.crs).to_crs(crs)
    xs, ys = mid.x.values, mid.y.values
    z = sample(dem, transform, xs, ys)
    diff200 = sample(m_local, transform, xs, ys) - z
    diff1k = sample(m_wide, transform, xs, ys) - z
    diff = np.maximum(diff200, diff1k)
    df = pd.DataFrame(
        {
            "segment_id": seg["segment_id"].values,
            "z": z,
            "diff200": diff200,
            "diff1k": diff1k,
            "L": lowland_score(diff),
            "L_diff_m": diff,
        }
    )
    lm = gpd.GeoSeries(
        gpd.points_from_xy([v[0] for v in LANDMARKS.values()], [v[1] for v in LANDMARKS.values()]), crs=4326
    ).to_crs(crs)
    lz = sample(dem, transform, lm.x.values, lm.y.values)
    lw = sample(m_wide, transform, lm.x.values, lm.y.values)
    info = {
        "dem": {"res_m": res, "crs": str(crs), "kernel_px_200m": k_local, "kernel_px_1km": k_wide},
        "landmarks": {
            k: {"z": round(float(a), 1), "mean1km_minus_z": round(float(b - a), 1)}
            for k, a, b in zip(LANDMARKS, lz, lw, strict=True)
        },
    }
    return df, info


def flood_flags(seg: pd.DataFrame) -> dict[str, np.ndarray]:
    """침수흔적 열(H·H_years·U_flag)에서 비교용 구분값"""
    years = [set(y for y in str(s).split(",") if y) for s in seg["H_years"].fillna("")]
    H = seg["H"].fillna(0).to_numpy(dtype=float)
    return {
        "H": H,
        "U": seg["U_flag"].fillna(0).to_numpy(dtype=int),
        "length": seg["length"].to_numpy(dtype=float),
        "fl22": np.array(["2022" in y for y in years]),
        "only22": np.array([y == {"2022"} for y in years]),
        "repeat": np.array(["2022" in y and bool(y & {"2010", "2011"}) for y in years]),
        "pre22": np.array([any(2010 <= int(v) <= 2019 for v in y) for y in years]),  # 2010~2019 기록
        "never": H <= 0,
    }


def _share(mask, cond):
    m = np.asarray(mask, bool)
    return round(float(np.asarray(cond)[m].mean()) * 100, 1) if m.sum() else None


def _mean(mask, v):
    m = np.asarray(mask, bool)
    return round(float(np.mean(np.asarray(v)[m])), 2) if m.sum() else None


def summarize(seg: pd.DataFrame, df: pd.DataFrame) -> dict:
    """노션 90m 결과 표와 같은 항목"""
    f = flood_flags(seg)
    H, z, L = f["H"], df["z"].to_numpy(), df["L"].to_numpy()
    diff200, diff1k = df["diff200"].to_numpy(), df["diff1k"].to_numpy()
    low = L >= LOWLAND_L
    out = {
        "segments": int(len(df)),
        "z_range": [round(float(z.min()), 1), round(float(z.max()), 1)],
        "diff200_range": [round(float(diff200.min()), 2), round(float(diff200.max()), 2)],
        "diff1k_range": [round(float(diff1k.min()), 2), round(float(diff1k.max()), 2)],
        "which_scale_wins_1k_share": round(float((diff1k >= diff200).mean()) * 100, 1),
        "L_gt0": int((L > 0).sum()),
        "L_ge05": int(low.sum()),
        "L_eq1": int((L >= 1).sum()),
        "L_ge05_len_m": round(float(f["length"][low].sum())),
        "groups": {},
    }
    groups = {
        "H=1": H >= 1,
        "0<H<1": (H > 0) & (H < 1),
        "H=0 (never)": f["never"],
        "2022 only (new in 2022)": f["only22"],
        "2022 & 2010/2011 (repeat)": f["repeat"],
        "U=1 (underground)": f["U"] == 1,
        "all": np.ones(len(df), bool),
    }
    for name, m in groups.items():
        out["groups"][name] = {
            "n": int(m.sum()),
            "z_mean": _mean(m, z),
            "diff1k_mean": _mean(m, diff1k),
            "L_mean": _mean(m, L),
            "L>=0.5 %": _share(m, low),
            "L=1 %": _share(m, L >= 1),
        }
    out["H>0 % among L>=0.5"] = _share(low, H > 0)
    out["H>0 % among L<0.5"] = _share(~low, H > 0)
    out["H=1 % among L>=0.5"] = _share(low, H >= 1)
    out["H=1 % among L<0.5"] = _share(~low, H >= 1)
    out["L>=0.5 & H=0 (new risk only from L)"] = int((low & f["never"]).sum())
    no_pre = ~f["pre22"]
    out["among no pre-2022 record: flooded2022 % | L>=0.5"] = _share(no_pre & low, f["fl22"])
    out["among no pre-2022 record: flooded2022 % | L<0.5"] = _share(no_pre & ~low, f["fl22"])
    return out


def threshold_table(seg: pd.DataFrame, diff_m) -> list[dict]:
    """'주변보다 t m 이상 낮음' 기준값별: 구간 비율·그중 H=1·H=1 포착률·2022 새 침수율(이상/미만)"""
    f = flood_flags(seg)
    diff_m = np.asarray(diff_m)
    no_pre, all_ = ~f["pre22"], np.ones(len(diff_m), bool)
    rows = []
    for t in THRESHOLDS_M:
        hi = diff_m >= t
        rows.append(
            {
                "t_m": t,
                "share_pct": _share(all_, hi),
                "H1_among_pct": _share(hi, f["H"] >= 1),
                "H1_capture_pct": _share(f["H"] >= 1, hi),
                "new22_hi_pct": _share(no_pre & hi, f["fl22"]),
                "new22_lo_pct": _share(no_pre & ~hi, f["fl22"]),
            }
        )
    return rows


def agreement(seg: pd.DataFrame, a: pd.DataFrame, b: pd.DataFrame) -> dict:
    """두 해상도(a 기준, b 비교)의 구간 단위 일치도"""
    H = flood_flags(seg)["H"]
    da, db = a["L_diff_m"].to_numpy(), b["L_diff_m"].to_numpy()
    za, zb = a["z"].to_numpy(), b["z"].to_numpy()
    la, lb = a["L"].to_numpy() >= LOWLAND_L, b["L"].to_numpy() >= LOWLAND_L
    dz, dd = zb - za, db - da
    return {
        "corr_L_diff": round(float(np.corrcoef(da, db)[0, 1]), 3),
        "corr_z": round(float(np.corrcoef(za, zb)[0, 1]), 3),
        "z_diff_b_minus_a": {
            "mean": round(float(dz.mean()), 2),
            "mae": round(float(np.abs(dz).mean()), 2),
            "rmse": round(float(np.sqrt((dz**2).mean())), 2),
        },
        "L_diff_b_minus_a": {
            "mean": round(float(dd.mean()), 2),
            "mae": round(float(np.abs(dd).mean()), 2),
            "p95_abs": round(float(np.percentile(np.abs(dd), 95)), 2),
        },
        "lowland_same_class_pct": round(float((la == lb).mean()) * 100, 1),
        "lowland_only_a": int((la & ~lb).sum()),
        "lowland_only_b": int((~la & lb).sum()),
        "H1_among_only_a": int((la & ~lb & (H >= 1)).sum()),
        "H1_among_only_b": int((~la & lb & (H >= 1)).sum()),
        "diff200_ge_1.5m_pct": [
            round(float((a["diff200"] >= 1.5).mean()) * 100, 1),
            round(float((b["diff200"] >= 1.5).mean()) * 100, 1),
        ],
    }


# ---------- 실행 ----------


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="저지대(L) 사전 분석: 90m·5m DEM 비교")
    p.add_argument("--gpkg", default="data/segments.gpkg")
    p.add_argument("--dem90", default="data/raw/dem90/*/*.img", help="공개DEM 90m 도엽 (glob 또는 쉼표 목록)")
    p.add_argument("--dem5", default="data/dem5.tif", help="python -m experiments.lowland_dem5 결과")
    p.add_argument("--out", default=str(RESULTS_DIR))
    args = p.parse_args(argv)

    def paths(spec: str) -> list[str]:
        found = sorted(q for s in spec.split(",") for q in (glob.glob(s) or [s]))
        missing = [q for q in found if not Path(q).exists()]
        if missing:
            raise SystemExit(f"DEM 파일이 없습니다: {missing} (docs/lowland.md 1장)")
        return found

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    seg = gpd.read_file(args.gpkg, layer="segments")
    tables, summary = {}, {}
    for label, spec in (("90m", args.dem90), ("5m", args.dem5)):
        dem, transform, crs = read_dem(paths(spec))
        df, info = segment_lowland(seg, dem, transform, crs)
        tables[label] = df
        summary[label] = {**info, **summarize(seg, df)}
        df.round(3).to_csv(out / f"segment_L_{label}.csv", index=False)
    summary["thresholds"] = {k: threshold_table(seg, v["L_diff_m"]) for k, v in tables.items()}
    summary["agreement_90m_vs_5m"] = agreement(seg, tables["90m"], tables["5m"])
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    pd.concat([pd.DataFrame(v).assign(dem=k) for k, v in summary["thresholds"].items()]).to_csv(
        out / "thresholds.csv", index=False
    )

    for label in ("90m", "5m"):
        s = summary[label]
        new_hi = s["among no pre-2022 record: flooded2022 % | L>=0.5"]
        new_lo = s["among no pre-2022 record: flooded2022 % | L<0.5"]
        print(
            f"[{label}] H=1 중 저지대 {s['groups']['H=1']['L>=0.5 %']}% · 저지대 아닌 곳 중 H=1 "
            f"{s['H=1 % among L<0.5']}% · 2022 새 침수 {new_hi}% / {new_lo}%"
            f" · 강남역 {s['landmarks']['강남역']}"
        )
    ag = summary["agreement_90m_vs_5m"]
    print(f"구간 일치: 상관 {ag['corr_L_diff']} · 저지대 판정 일치 {ag['lowland_same_class_pct']}%")
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
