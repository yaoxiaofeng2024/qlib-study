"""构建 B 方向因子：市场/行业残差动量、残差反转、特质波动。

实现要点：
- 个股日收益来自 cn_data_ext 的 close bin（后复权，直接读二进制，内存轻）；
- 市场收益用 SH000300；
- 行业收益按东方财富业绩报表的「所处行业」（按报告期前向填充，近似 PIT），
  计算时做 leave-one-out，避免自身收益进入解释变量；
- 每只股票做 252 日滚动二元回归，残差用于构造因子：
    RES_MOM126_21 = 过去 126 日残差累计（跳过最近 21 日）
    RES_REV5      = 最近 5 日残差累计取负
    RES_IDIOVOL60 = 过去 60 日残差标准差
- 所有因子只使用截至 t 的数据，写入 bin 时再滞后 1 个交易日。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
QLIB = Path.home() / ".qlib" / "qlib_data" / "cn_data_ext"
YJBB = ROOT / "data" / "fundamentals" / "yjbb"
WINDOW = 252
MIN_OBS = 200


def read_bin(path: Path) -> tuple[int, np.ndarray]:
    arr = np.fromfile(path, dtype="<f4")
    return int(arr[0]), arr[1:]


def load_calendar() -> list[str]:
    return (QLIB / "calendars" / "day.txt").read_text().split()


def load_pool() -> list[str]:
    codes: set[str] = set()
    for name in ("csi300.txt", "csi500.txt"):
        p = QLIB / "instruments" / name
        if p.exists():
            for line in p.read_text().splitlines():
                parts = line.split()
                if parts:
                    codes.add(parts[0])
    return sorted(codes)


def load_industry(cal_ts: pd.DatetimeIndex, codes: list[str]) -> pd.DataFrame:
    frames = []
    for f in sorted(YJBB.glob("*.parquet")):
        df = pd.read_parquet(f)[["股票代码", "所处行业"]].copy()
        df["pub"] = pd.Timestamp(f"{f.stem[:4]}-{f.stem[4:6]}-{f.stem[6:]}")
        frames.append(df)
    raw = pd.concat(frames, ignore_index=True)
    raw["code"] = raw["股票代码"].astype(str).str.zfill(6)
    raw["qlib"] = np.where(raw["code"].str.startswith("6"), "SH" + raw["code"], "SZ" + raw["code"])
    raw = raw[raw["qlib"].isin(codes)].dropna(subset=["所处行业"])
    raw = raw.sort_values("pub")

    out = pd.DataFrame(index=cal_ts, columns=codes, dtype=object)
    for code, sub in raw.groupby("qlib"):
        s = sub.set_index("pub")["所处行业"]
        out[code] = s.reindex(cal_ts, method="ffill")
    return out


def main() -> int:
    cal = load_calendar()
    cal_ts = pd.to_datetime(cal)
    codes = load_pool()
    print(f"股票池 {len(codes)}", flush=True)

    idx_m, m_close = read_bin(QLIB / "features" / "SH000300" / "close.day.bin")
    m_ret = pd.Series(np.diff(np.log(m_close), prepend=np.nan), index=cal_ts[idx_m : idx_m + len(m_close)])

    rets = {}
    meta = {}
    for code in codes:
        path = QLIB / "features" / code / "close.day.bin"
        if not path.exists():
            continue
        idx, close = read_bin(path)
        s = pd.Series(close, index=cal_ts[idx : idx + len(close)])
        r = np.diff(np.log(s.to_numpy()), prepend=np.nan)
        rets[code] = pd.Series(r, index=s.index)
        meta[code] = (idx, len(close))

    R = pd.DataFrame(rets).reindex(cal_ts)
    print("收益矩阵", R.shape, flush=True)

    ind = load_industry(cal_ts, list(R.columns))
    ind_sum = pd.DataFrame(0.0, index=cal_ts, columns=sorted(ind.stack().dropna().unique()))
    ind_cnt = ind_sum.copy()
    for industry in ind_sum.columns:
        cols = [c for c in R.columns if (ind[c] == industry).any()]
        if not cols:
            continue
        sub = R[cols].where(ind[cols] == industry)
        ind_sum[industry] = sub.sum(axis=1, min_count=1)
        ind_cnt[industry] = sub.notna().sum(axis=1)
    print("行业收益聚合完成", flush=True)

    M = m_ret.reindex(cal_ts)
    ind_pos = {name: j for j, name in enumerate(ind_sum.columns)}
    sums_arr, cnts_arr = ind_sum.to_numpy(), ind_cnt.to_numpy()
    rows = np.arange(len(cal_ts))
    r_all = R.to_numpy()

    for col, code in enumerate(R.columns):
        r = R[code]
        ind_arr = ind[code].map(ind_pos).to_numpy()
        pos = np.where(pd.notna(ind_arr), ind_arr, 0).astype(int)
        s = sums_arr[rows, pos]
        n = cnts_arr[rows, pos]
        valid = pd.notna(ind_arr) & (n > 1) & np.isfinite(s) & np.isfinite(r_all[:, col])
        with np.errstate(invalid="ignore", divide="ignore"):
            iv = (s - r_all[:, col]) / (n - 1)
        I = pd.Series(np.where(valid, iv, np.nan), index=cal_ts)

        df = pd.DataFrame({"r": r, "m": M, "i": I}).dropna()
        if len(df) < MIN_OBS:
            continue

        roll = df.rolling(WINDOW, min_periods=MIN_OBS)
        var_m = roll["m"].var()
        var_i = roll["i"].var()
        cov_mi = roll["m"].cov(df["i"])
        cov_rm = roll["r"].cov(df["m"])
        cov_ri = roll["r"].cov(df["i"])
        mean_r, mean_m, mean_i = roll["r"].mean(), roll["m"].mean(), roll["i"].mean()

        det = var_m * var_i - cov_mi ** 2
        det = det.where(det > 1e-12)
        b_m = (cov_rm * var_i - cov_ri * cov_mi) / det
        b_i = (cov_ri * var_m - cov_rm * cov_mi) / det
        resid = df["r"] - mean_r - b_m * (df["m"] - mean_m) - b_i * (df["i"] - mean_i)
        resid = resid.reindex(cal_ts)

        mom = resid.rolling(126, min_periods=100).sum().shift(21)
        rev = -resid.rolling(5, min_periods=5).sum()
        vol = resid.rolling(60, min_periods=40).std()

        idx, n = meta[code]
        n_days = len(cal_ts)
        for name, series in (("RES_MOM126_21", mom), ("RES_REV5", rev), ("RES_IDIOVOL60", vol)):
            arr = np.full(n, np.nan, dtype=float)
            seg = series.reindex(cal_ts[idx : idx + n]).to_numpy()
            arr[: len(seg)] = seg
            arr = np.roll(arr, 1)
            arr[0] = np.nan
            out = np.hstack([[idx], arr]).astype("<f4")
            out.tofile(QLIB / "features" / code / f"{name}.day.bin")

    print("残差因子写入完成", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
