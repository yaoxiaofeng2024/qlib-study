"""下载东财业绩报表（季度，含公告日），用于 PIT 基本面因子。

数据源：akshare `stock_yjbb_em(date=YYYYMMDD)`，一次返回全市场某报告期的
ROE、毛利率、营收/净利同比、每股经营现金流、所处行业与「最新公告日期」。

输出：data/fundamentals/yjbb/{YYYYQn}.parquet（已存在则跳过，可断点续传）
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "fundamentals" / "yjbb"


def periods(start_year: int = 2008, end_year: int = 2026) -> list[str]:
    out = []
    for year in range(start_year, end_year + 1):
        for md in ("0331", "0630", "0930", "1231"):
            d = f"{year}{md}"
            if pd.Timestamp(f"{year}-{md[:2]}-{md[2:]}") > pd.Timestamp("2026-11-27"):
                continue
            out.append(d)
    return out


def main() -> None:
    import akshare as ak

    OUT.mkdir(parents=True, exist_ok=True)
    todo = [d for d in periods() if not (OUT / f"{d}.parquet").exists()]
    print(f"待下载 {len(todo)} 个报告期（已存在 {len(periods()) - len(todo)}）", flush=True)

    for i, d in enumerate(todo, 1):
        for attempt in range(3):
            try:
                df = ak.stock_yjbb_em(date=d)
                if df is None or df.empty:
                    raise RuntimeError("空表")
                df.to_parquet(OUT / f"{d}.parquet", index=False)
                print(f"[{i}/{len(todo)}] {d} rows={len(df)}", flush=True)
                break
            except Exception as exc:  # noqa: BLE001
                print(f"[{i}/{len(todo)}] {d} 失败({attempt + 1}/3): {exc}", flush=True)
                time.sleep(3)
        time.sleep(0.5)

    print("DONE", flush=True)


if __name__ == "__main__":
    sys.exit(main())
