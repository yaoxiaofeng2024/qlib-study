"""审计 cn_data_ext 的 bin 与日历/成分文件是否对齐。

qlib 的 .day.bin 结构：第 0 个 float32 是全局起始索引，其余为逐日数值。
若 len(bin)-1 与 instruments 声明区间对不上，说明拼接错位。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
QLIB = Path.home() / ".qlib" / "qlib_data" / "cn_data_ext"


def main() -> int:
    cal = (QLIB / "calendars" / "day.txt").read_text().split()
    rows = []
    for line in (QLIB / "instruments" / "all.txt").read_text().splitlines():
        p = line.split()
        if p:
            rows.append(p[:3])

    bad = []
    for code, start, end in rows:
        path = QLIB / "features" / code / "close.day.bin"
        if not path.exists():
            bad.append((code, "缺文件", start, end, ""))
            continue
        arr = np.fromfile(path, dtype="<f4")
        idx, n = int(arr[0]), arr.size - 1
        first = cal[idx] if 0 <= idx < len(cal) else "越界"
        last = cal[idx + n - 1] if idx + n - 1 < len(cal) else "越界"
        if first != start or last != end:
            bad.append((code, "错位", start, end, f"{first}~{last}"))

    print(f"总股票 {len(rows)}，异常 {len(bad)}")
    for b in bad[:20]:
        print(b)
    return 0


if __name__ == "__main__":
    sys.exit(main())
