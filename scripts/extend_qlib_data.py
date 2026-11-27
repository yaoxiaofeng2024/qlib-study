"""把 qlib 日线数据从 2020-09-25 延长到最新交易日（baostock 后复权）。

为什么不能直接重建：现有 2008–2020 数据是此前所有实验的基线，重建会改变历史值、
使 `01`–`07` 的结果不可复现。因此采用「增量拼接」：

    1. download：按股票拉 baostock 后复权日线，落到 staging CSV（可断点续传）；
    2. splice  ：用重叠期（2020-06~2020-09）估计 本地价/后复权价 的比例 k，
                 若 k 足够稳定，则新段价格 = 后复权价 × k，追加进 .bin。

用法：
    .venv/bin/python scripts/extend_qlib_data.py download --limit 20
    .venv/bin/python scripts/extend_qlib_data.py splice --src ~/.qlib/qlib_data/cn_data \
        --dst ~/.qlib/qlib_data/cn_data_ext
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

QLIB_DIR = Path.home() / ".qlib" / "qlib_data" / "cn_data"
STAGE_DIR = Path(os.environ.get("QLIB_EXT_STAGE", str(Path.home() / ".qlib" / "qlib_data" / "ext_stage")))
START = "2020-06-01"  # 重叠期起点，用于估计复权比例


def to_baostock(code: str) -> str:
    """SH600000 -> sh.600000；SZ000001 -> sz.000001；SH000300 -> sh.000300"""
    return f"{code[:2].lower()}.{code[2:]}"


def read_instruments(path: Path) -> list[tuple[str, str, str]]:
    rows = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
    return rows


def cmd_download(args) -> None:
    import baostock as bs

    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    instruments = read_instruments(QLIB_DIR / "instruments" / "all.txt")
    if args.codes_file:
        wanted = set(Path(args.codes_file).read_text().split())
        instruments = [r for r in instruments if r[0] in wanted]
    if args.limit:
        instruments = instruments[: args.limit]
    end = args.end or pd.Timestamp.today().strftime("%Y-%m-%d")

    lg = bs.login()
    if lg.error_code != "0":
        sys.exit(f"baostock 登录失败：{lg.error_msg}")

    ok = skip = empty = 0
    try:
        for i, (code, start, _) in enumerate(instruments, 1):
            out = STAGE_DIR / f"{code}.csv"
            if out.exists() and out.stat().st_size > 0:
                skip += 1
                continue
            rows: list = []
            # baostock 偶发返回空（限流/抖动），空结果重试 3 次
            for attempt in range(3):
                rs = bs.query_history_k_data_plus(
                    to_baostock(code),
                    "date,open,high,low,close,volume,amount",
                    start_date=START,
                    end_date=end,
                    frequency="d",
                    adjustflag="1",
                )
                rows = rs.data
                if rows:
                    break
                time.sleep(0.8 * (attempt + 1))
            if not rows:
                out.write_text("")
                empty += 1
                continue
            df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume", "amount"])
            df.to_csv(out, index=False)
            ok += 1
            if i % 100 == 0:
                print(f"  [{i}/{len(instruments)}] 新下载 {ok} / 跳过 {skip} / 空 {empty}", flush=True)
    finally:
        bs.logout()
    print(f"下载完成：新下载 {ok}，已存在跳过 {skip}，无数据 {empty}")


def read_bin(path: Path) -> np.ndarray:
    return np.fromfile(path, dtype="<f4")


def splice_one(
    dst_dir: Path,
    code: str,
    staged: pd.DataFrame,
    cal_old: list[str],
    cal_new: list[str],
    inst_start: str,
    min_overlap: int = 15,
    max_ratio_cv: float = 5e-3,
) -> tuple[bool, str]:
    feat_dir = dst_dir / "features" / code
    close_old = read_bin(feat_dir / "close.day.bin")
    if close_old.size < min_overlap:
        return False, "本地数据太短"

    # 用「起始日 + bin 长度」定位本地数据真正的最后一天，避免日历已延长后错位
    import bisect

    start_idx = bisect.bisect_left(cal_old, inst_start)
    end_idx = start_idx + close_old.size - 1
    if end_idx >= len(cal_old):
        return False, "bin 长度与日历不一致"
    boundary = cal_old[end_idx]

    tail_dates = cal_old[max(0, end_idx - min_overlap + 1) : end_idx + 1]
    local_close = pd.Series(close_old[-len(tail_dates):], index=pd.to_datetime(tail_dates))

    overlap = staged[staged["date"].isin(tail_dates)].copy()
    overlap["date"] = pd.to_datetime(overlap["date"])
    overlap = overlap.set_index("date")["close"].astype(float)
    common = local_close.index.intersection(overlap.index)
    if len(common) < min_overlap:
        return False, f"重叠日不足（{len(common)}）"

    ratio = local_close.loc[common] / overlap.loc[common]
    cv = ratio.std() / ratio.mean() if ratio.mean() != 0 else np.inf
    if cv > max_ratio_cv:
        return False, f"复权比例不稳定（CV={cv:.2e}）"
    k = float(ratio.mean())

    new = staged.copy()
    new["date"] = pd.to_datetime(new["date"])
    new = new[new["date"] > pd.Timestamp(boundary)]
    if new.empty:
        return False, "无新数据"

    # 体积单位：重叠期估计 baostock 成交量 / 本地成交量
    local_vol = pd.Series(read_bin(feat_dir / "volume.day.bin")[-len(tail_dates):], index=pd.to_datetime(tail_dates))
    ov_vol = staged[staged["date"].isin(tail_dates)].copy()
    ov_vol["date"] = pd.to_datetime(ov_vol["date"])
    ov_vol = ov_vol.set_index("date")["volume"].astype(float)
    vol_common = local_vol.index.intersection(ov_vol.index)
    vol_ratio = float(np.median(ov_vol.loc[vol_common] / local_vol.loc[vol_common])) if len(vol_common) else 1.0

    new = new.set_index("date")
    new["close"] = new["close"].astype(float) * k
    new["open"] = new["open"].astype(float) * k
    new["high"] = new["high"].astype(float) * k
    new["low"] = new["low"].astype(float) * k
    new["volume"] = new["volume"].astype(float) / vol_ratio

    # 对齐到扩展日历（本地最后一天之后的所有日期）
    tail_cal = cal_new[end_idx + 1 :]
    aligned = new.reindex(pd.to_datetime(tail_cal))
    prev_close = float(close_old[-1])
    aligned["pre_close"] = aligned["close"].shift(1).fillna(prev_close)
    aligned["change"] = aligned["close"] / aligned["pre_close"] - 1.0

    last_factor = read_bin(feat_dir / "factor.day.bin")[-1]

    for field, series in {
        "open": aligned["open"],
        "high": aligned["high"],
        "low": aligned["low"],
        "close": aligned["close"],
        "volume": aligned["volume"],
        "change": aligned["change"],
        "factor": pd.Series(last_factor, index=aligned.index),
    }.items():
        appended = np.concatenate([read_bin(feat_dir / f"{field}.day.bin"), series.to_numpy(dtype="<f4")])
        appended.astype("<f4").tofile(feat_dir / f"{field}.day.bin")

    return True, f"k={k:.6f} CV={cv:.1e} 新增 {len(aligned)} 行"


def cmd_splice(args) -> None:
    src = Path(args.src).expanduser()
    dst = Path(args.dst).expanduser()
    if not dst.exists():
        shutil.copytree(src, dst)
        print(f"已复制数据到 {dst}")
    else:
        print(f"目标已存在，直接复用 {dst}")

    cal_old = (dst / "calendars" / "day.txt").read_text().split()
    import baostock as bs

    bs.login()
    end = args.end or pd.Timestamp.today().strftime("%Y-%m-%d")
    # baostock 单次 query_trade_dates 有行数上限，按年分段查询再合并
    trade_days: list[str] = []
    for year in range(pd.Timestamp(cal_old[-1]).year, pd.Timestamp(end).year + 1):
        seg_start = max(pd.Timestamp(f"{year}-01-01"), pd.Timestamp(cal_old[-1])).strftime("%Y-%m-%d")
        seg_end = min(pd.Timestamp(f"{year}-12-31"), pd.Timestamp(end)).strftime("%Y-%m-%d")
        if seg_start > seg_end:
            continue
        rs = bs.query_trade_dates(start_date=seg_start, end_date=seg_end)
        trade_days.extend(r[0] for r in rs.data if r[1] == "1")
    bs.logout()
    trade_days = sorted(set(trade_days))

    cal_new = cal_old + [d for d in trade_days if d > cal_old[-1]]
    (dst / "calendars" / "day.txt").write_text("\n".join(cal_new) + "\n")
    print(f"日历：{cal_old[-1]} → {cal_new[-1]}，共新增 {len(cal_new) - len(cal_old)} 个交易日")

    instruments = read_instruments(dst / "instruments" / "all.txt")
    if args.codes_file:
        wanted = set(Path(args.codes_file).read_text().split())
        instruments = [r for r in instruments if r[0] in wanted]
    ok = 0
    ok_codes: set[str] = set()
    failures = []
    for code, start, _ in instruments:
        csv = STAGE_DIR / f"{code}.csv"
        if not csv.exists() or csv.stat().st_size == 0:
            continue
        staged = pd.read_csv(csv)
        done, msg = splice_one(dst, code, staged, cal_old, cal_new, start)
        if done:
            ok += 1
            ok_codes.add(code)
        else:
            failures.append((code, msg))

    print(f"拼接完成：成功 {ok}，失败/跳过 {len(failures)}")
    for code, msg in failures[:30]:
        print(f"  {code}: {msg}")

    # 只延长 all.txt；csi300/csi500 的成员期由 membership 子命令按真实成分快照重建
    path = dst / "instruments" / "all.txt"
    rows = read_instruments(path)
    out = [f"{c}\t{s}\t{cal_new[-1] if c in ok_codes else e}" for c, s, e in rows]
    path.write_text("\n".join(out) + "\n")
    print(f"all.txt 结束日已延长（{len(ok_codes)} 只）")


def cmd_membership(args) -> None:
    """用 baostock 的历史成分快照重建 csi300 / csi500 的成员期文件。

    为什么必须做：原 instruments 文件的成分期止于 2020-09-25（或 2022-03-21），
    若直接把结束日拉到 2026，等于假设 2020 年的成分股永不更换，会引入幸存者偏差。
    """
    import baostock as bs

    dst = Path(args.dst).expanduser()
    cal = (dst / "calendars" / "day.txt").read_text().split()
    last_day = cal[-1]

    bs.login()
    fn = bs.query_hs300_stocks if args.index == "csi300" else bs.query_zz500_stocks
    snaps: list[tuple[str, set[str]]] = []
    snap_dates_iter = ["2020-09-25"] + [
        d.strftime("%Y-%m-%d") for d in pd.date_range("2020-12-31", last_day, freq="QS")
    ]
    for ds in snap_dates_iter:
        rs = fn(ds)
        codes = {r[1].replace(".", "").upper() for r in rs.data}
        snaps.append((ds, codes))
        print(f"  {ds} {args.index}: {len(codes)} 只", flush=True)
    bs.logout()

    if not snaps:
        sys.exit("未取到任何成分快照")

    from collections import defaultdict

    presence: dict[str, list[str]] = defaultdict(list)
    for ds, codes in snaps:
        for c in codes:
            presence[c].append(ds)

    snap_dates = [ds for ds, _ in snaps]
    end_of = {}
    for i, ds in enumerate(snap_dates):
        if i + 1 < len(snap_dates):
            end_of[ds] = (pd.Timestamp(snap_dates[i + 1]) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        else:
            end_of[ds] = last_day

    rows: list[tuple[str, str, str]] = []
    for code, ds_list in presence.items():
        start = ds_list[0]
        prev_i = snap_dates.index(start)
        for ds in ds_list[1:]:
            i = snap_dates.index(ds)
            if i == prev_i + 1:
                prev_i = i
                continue
            rows.append((code, start, end_of[snap_dates[prev_i]]))
            start, prev_i = ds, i
        rows.append((code, start, end_of[snap_dates[prev_i]]))

    # 保留 2020-09-25 之前的历史成员期（跨越该日的老行截断到 2020-09-24，避免与新快照重叠）
    path = dst / "instruments" / f"{args.index}.txt"
    old_rows = [
        (c, s, "2020-09-24" if e > "2020-09-24" else e) for c, s, e in read_instruments(path)
    ]
    all_rows = sorted(old_rows + rows, key=lambda r: (r[0], r[1]))
    path.write_text("\n".join("\t".join(r) for r in all_rows) + "\n")
    print(f"{args.index}.txt 已重建：历史 {len(old_rows)} 行 + 新成分 {len(rows)} 行")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download")
    d.add_argument("--limit", type=int, default=None)
    d.add_argument("--end", default=None)
    d.add_argument("--codes-file", default=None, help="只下载该文件里列出的代码（每行一个）")
    d.set_defaults(func=cmd_download)
    s = sub.add_parser("splice")
    s.add_argument("--src", default=str(QLIB_DIR))
    s.add_argument("--dst", default=str(QLIB_DIR.parent / "cn_data_ext"))
    s.add_argument("--end", default=None)
    s.add_argument("--codes-file", default=None, help="只拼接该文件里列出的代码（增量补漏用）")
    s.set_defaults(func=cmd_splice)
    m = sub.add_parser("membership")
    m.add_argument("--dst", default=str(QLIB_DIR.parent / "cn_data_ext"))
    m.add_argument("--index", default="csi300", choices=["csi300", "csi500"])
    m.set_defaults(func=cmd_membership)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
