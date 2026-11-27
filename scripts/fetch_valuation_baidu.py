"""下载股票池的日频估值（PE-TTM、PB），来源：百度股市通（akshare）。

每个代码两次请求（peTTM / pb），按日期外连接后存 data/valuation_baidu/{code}.csv。
字段稀疏（约每月几个点），后续做 756 日滚动分位时先按交易日重采样再前向填充。
"""

from __future__ import annotations

import sys
from multiprocessing import Pool
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
QLIB = Path.home() / ".qlib" / "qlib_data" / "cn_data_ext"
OUT = ROOT / "data" / "valuation_baidu"
WORKERS = 4


def read_codes() -> list[str]:
    codes: set[str] = set()
    for name in ("csi300.txt", "csi500.txt"):
        path = QLIB / "instruments" / name
        if path.exists():
            for line in path.read_text().splitlines():
                p = line.split()
                if p:
                    codes.add(p[0])
    return sorted(codes)


def fetch_one(code: str) -> tuple[str, str]:
    import akshare as ak

    path = OUT / f"{code}.csv"
    if path.exists():
        return code, "skip"
    frames = []
    for indicator, col in (("市盈率(TTM)", "pe"), ("市净率", "pb")):
        for _ in range(3):
            try:
                df = ak.stock_zh_valuation_baidu(symbol=code[2:], indicator=indicator, period="全部")
                if df is not None and not df.empty:
                    frames.append(df.rename(columns={"value": col}).set_index("date")[[col]])
                    break
            except Exception:  # noqa: BLE001
                continue
    if not frames:
        return code, "empty"
    merged = pd.concat(frames, axis=1).sort_index()
    merged.index.name = "date"
    merged.to_csv(path)
    return code, "ok"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    codes = read_codes()
    print(f"股票池 {len(codes)}", flush=True)
    with Pool(WORKERS) as pool:
        for i, (code, status) in enumerate(pool.imap_unordered(fetch_one, codes, chunksize=2), 1):
            if i % 100 == 0 or status not in ("ok", "skip"):
                print(f"[{i}/{len(codes)}] {code} {status}", flush=True)
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
