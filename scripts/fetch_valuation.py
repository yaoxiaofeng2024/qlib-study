"""下载股票池的日频估值字段（PE/PB/PS/换手/是否 ST）。

数据源：baostock `query_history_k_data_plus`，字段
date,peTTM,pbMRQ,psTTM,turn,tradestatus,isST，区间 2008-01-01 ~ 2026-11-27。

股票池取 csi300 ∪ csi500 历史成分（约 1700 只）。
输出 data/valuation/{SH600000}.csv，已存在则跳过；多进程并行，每进程单独登录。
"""

from __future__ import annotations

import sys
from multiprocessing import Pool
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
QLIB = Path.home() / ".qlib" / "qlib_data" / "cn_data_ext"
OUT = ROOT / "data" / "valuation"

FIELDS = "date,peTTM,pbMRQ,psTTM,turn,tradestatus,isST"
START, END = "2008-01-01", "2026-11-27"
WORKERS = 6

_BS = None


def _login() -> None:
    global _BS
    import baostock as bs

    _BS = bs
    bs.login()


def _init() -> None:
    _login()


def read_codes() -> list[str]:
    codes: set[str] = set()
    for name in ("csi300.txt", "csi500.txt"):
        path = QLIB / "instruments" / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            parts = line.split()
            if parts:
                codes.add(parts[0])
    return sorted(codes)


def fetch_one(code: str) -> tuple[str, str]:
    path = OUT / f"{code}.csv"
    if path.exists():
        return code, "skip"
    bs_code = f"{code[:2].lower()}.{code[2:]}"
    for _ in range(3):
        try:
            rs = _BS.query_history_k_data_plus(
                bs_code, FIELDS, start_date=START, end_date=END, frequency="d", adjustflag="2"
            )
            rows = []
            while rs.error_code == "0" and rs.next():
                rows.append(rs.get_row_data())
            if not rows:
                return code, "empty"
            pd.DataFrame(rows, columns=rs.fields).to_csv(path, index=False)
            return code, "ok"
        except Exception:  # noqa: BLE001
            continue
    return code, "fail"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    codes = read_codes()
    print(f"股票池 {len(codes)}", flush=True)

    with Pool(WORKERS, initializer=_init) as pool:
        for i, (code, status) in enumerate(pool.imap_unordered(fetch_one, codes, chunksize=1), 1):
            if i % 100 == 0 or status not in ("ok", "skip"):
                print(f"[{i}/{len(codes)}] {code} {status}", flush=True)

    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
