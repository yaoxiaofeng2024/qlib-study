"""把季度财务与日频估值因子写成 qlib bin 字段，供自定义 handler 使用。

写入 cn_data_ext/features/{code}/FUND_*.day.bin（不动原有价量字段）。

PIT 规则：
- 季度字段以「最新公告日期」为可得日，从其后第一个交易日开始生效，只向未来填充；
- 日频估值（PB/PE）由当日收盘计算，做主模型特征时滞后一个交易日；
- 分位数只用该股票过去 756 个交易日计算，不足 252 个观测记缺失。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
QLIB = Path.home() / ".qlib" / "qlib_data" / "cn_data_ext"
YJBB = ROOT / "data" / "fundamentals" / "yjbb"
VAL = ROOT / "data" / "valuation_baidu"

QUARTER_FIELDS = {
    "FUND_ROE": "净资产收益率",
    "FUND_GPM": "销售毛利率",
    "FUND_NPYOY": "净利润-同比增长",
    "FUND_REVYOY": "营业总收入-同比增长",
    "FUND_CFPS": "每股经营现金流量",
}


def load_calendar() -> list[str]:
    return (QLIB / "calendars" / "day.txt").read_text().split()


def load_instruments() -> dict[str, tuple[str, str]]:
    out = {}
    for line in (QLIB / "instruments" / "all.txt").read_text().splitlines():
        p = line.split()
        if p:
            out[p[0]] = (p[1], p[2])
    return out


def write_bin(path: Path, start_idx: int, values: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.hstack([[start_idx], values.astype("<f4")]).astype("<f4").tofile(path)


def disclosure_deadline(period: str) -> pd.Timestamp:
    """A 股法定披露截止日：一季报/年报 4-30，半年报 8-31，三季报 10-31。

    用截止日作为可得日：实际披露只会更早，因此不构成未来函数（保守 PIT）。
    """
    year = int(period[:4])
    md = period[4:]
    if md == "0331":
        return pd.Timestamp(f"{year}-04-30")
    if md == "0630":
        return pd.Timestamp(f"{year}-08-31")
    if md == "0930":
        return pd.Timestamp(f"{year}-10-31")
    return pd.Timestamp(f"{year + 1}-04-30")


def build_quarter_fields(cal: list[str], inst: dict[str, tuple[str, str]]) -> None:
    frames = []
    for f in sorted(YJBB.glob("*.parquet")):
        df = pd.read_parquet(f)
        df = df[["股票代码", *QUARTER_FIELDS.values()]].copy()
        df["pub"] = disclosure_deadline(f.stem)
        frames.append(df)
    raw = pd.concat(frames, ignore_index=True)
    raw["code"] = raw["股票代码"].astype(str).str.zfill(6)
    raw = raw.drop_duplicates(subset=["code", "pub"], keep="last")
    # ROE 恰为 0 基本是缺失值的占位写法，置缺失
    raw["净资产收益率"] = pd.to_numeric(raw["净资产收益率"], errors="coerce").replace(0.0, np.nan)

    cal_ts = pd.to_datetime(cal)
    pool = {c for c in inst}
    raw["qlib_code"] = np.where(raw["code"].str.startswith("6"), "SH" + raw["code"], "SZ" + raw["code"])
    raw = raw[raw["qlib_code"].isin(pool)]

    for code, (start, end) in inst.items():
        sub = raw[raw["qlib_code"] == code]
        if sub.empty:
            continue
        start_idx = cal_ts.searchsorted(pd.Timestamp(start))
        end_idx = cal_ts.searchsorted(pd.Timestamp(end), side="right") - 1
        n = end_idx - start_idx + 1
        if n <= 0:
            continue
        sub = sub.sort_values("pub")
        avail_idx = cal_ts.searchsorted(sub["pub"].to_numpy(), side="right")
        for field, col in QUARTER_FIELDS.items():
            vals = pd.to_numeric(sub[col], errors="coerce").to_numpy(dtype=float)
            arr = np.full(n, np.nan, dtype=float)
            for j, (a, v) in enumerate(zip(avail_idx, vals)):
                if a >= n:
                    continue
                nxt = avail_idx[j + 1] if j + 1 < len(avail_idx) else n
                nxt = min(nxt, n)
                if a < nxt:
                    arr[a:nxt] = v
            write_bin(QLIB / "features" / code / f"{field}.day.bin", start_idx, arr)
    print("季度字段写入完成", flush=True)


def build_valuation_fields(cal: list[str], inst: dict[str, tuple[str, str]]) -> None:
    cal_ts = pd.to_datetime(cal)
    done = 0
    for code, (start, end) in inst.items():
        csv = VAL / f"{code}.csv"
        if not csv.exists():
            continue
        df = pd.read_csv(csv, parse_dates=["date"])
        if df.empty:
            continue
        df = df.sort_values("date").set_index("date")
        start_idx = cal_ts.searchsorted(pd.Timestamp(start))
        end_idx = cal_ts.searchsorted(pd.Timestamp(end), side="right") - 1
        n = end_idx - start_idx + 1
        if n <= 0:
            continue
        # 先按日历前向填充（季度/月度披露点 → 日频），再做滚动分位
        aligned = df.reindex(cal_ts[start_idx : end_idx + 1]).ffill()

        for field, src in (("FUND_PB", "pb"), ("FUND_PE", "pe")):
            series = pd.to_numeric(aligned[src], errors="coerce")
            write_bin(QLIB / "features" / code / f"{field}.day.bin", start_idx, series.shift(1).to_numpy())

        for field, src in (("FUND_PB_PCT", "pb"), ("FUND_PE_PCT", "pe")):
            series = pd.to_numeric(aligned[src], errors="coerce")
            pct = series.rolling(756, min_periods=252).apply(lambda x: (x[-1] > x[:-1]).mean(), raw=True)
            write_bin(QLIB / "features" / code / f"{field}.day.bin", start_idx, pct.shift(1).to_numpy())
        done += 1
    print(f"估值字段写入完成 {done} 只", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["quarter", "valuation", "all"], default="all")
    args = parser.parse_args()

    cal = load_calendar()
    inst = load_instruments()
    if args.only in ("quarter", "all"):
        build_quarter_fields(cal, inst)
    if args.only in ("valuation", "all"):
        build_valuation_fields(cal, inst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
