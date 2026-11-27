"""滚动训练（walk-forward）回测入口。

为什么需要它：qlib 官方 workflow 只做一次 train/valid/test 切分，模型在测试期
完全不更新。真实策略必须定期重训。本脚本按年滚动：

    测试年 Y：训练 = [Y-N-1, Y-2] 共 N 年，验证 = Y-1，预测 = Y

把每一折的测试期预测拼接起来，再用与 run_experiment.py 完全相同的口径做一次
连续回测，输出「绝对 + 超额」指标、逐年收益与 IC。

用法：
    .venv/bin/python scripts/run_rolling.py configs/exp/e11_de_a158_roll.yaml \
        --experiment r1_de_a158_roll --start 2016-01-01 --end 2020-08-01
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import pandas as pd
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import qlib  # noqa: E402
from qlib.contrib.eva.alpha import calc_ic  # noqa: E402
from qlib.contrib.evaluate import backtest_daily  # noqa: E402
from qlib.data.dataset import DatasetH  # noqa: E402
from qlib.data.dataset.handler import DataHandlerLP  # noqa: E402
from qlib.utils import init_instance_by_config  # noqa: E402

from run_experiment import summarize  # noqa: E402


def build_folds(start: pd.Timestamp, end: pd.Timestamp, train_years: int, valid_years: int) -> list[dict]:
    """按测试年份生成滚动窗口。训练窗口定长、整体前移。"""
    folds = []
    for year in range(start.year, end.year + 1):
        test_start = max(pd.Timestamp(f"{year}-01-01"), start)
        test_end = min(pd.Timestamp(f"{year}-12-31"), end)
        if test_start > test_end:
            continue
        valid_end_year = year - 1
        valid_start_year = valid_end_year - valid_years + 1
        train_end_year = valid_start_year - 1
        train_start_year = train_end_year - train_years + 1
        folds.append(
            {
                "train": [f"{train_start_year}-01-01", f"{train_end_year}-12-31"],
                "valid": [f"{valid_start_year}-01-01", f"{valid_end_year}-12-31"],
                "test": [test_start.strftime("%Y-%m-%d"), test_end.strftime("%Y-%m-%d")],
            }
        )
    return folds


def inject_seed(model_cfg: dict, seed: int | None) -> None:
    """只覆盖模型自己声明的种子参数，避免给 LinearModel 这类无 seed 参数的模型注入。"""
    if seed is None:
        return
    kwargs = model_cfg.setdefault("kwargs", {})
    if "random_seed" in kwargs:
        kwargs["random_seed"] = seed
    elif "seed" in kwargs:
        kwargs["seed"] = seed


def to_series(pred) -> pd.Series:
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0] if pred.shape[1] == 1 else pred.mean(axis=1)
    series = pd.Series(pred)
    series.index.names = ["datetime", "instrument"]
    return series.sort_index()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("config", help="workflow yaml 路径（只用到 qlib_init / model / handler / 组合配置）")
    parser.add_argument("--experiment", default=None, help="实验名，默认取配置文件名")
    parser.add_argument("--start", default="2016-01-01", help="回测开始日")
    parser.add_argument("--end", default="2020-08-01", help="回测结束日")
    parser.add_argument("--train-years", type=int, default=5, help="滚动训练窗口年数")
    parser.add_argument("--valid-years", type=int, default=1, help="验证窗口年数")
    parser.add_argument("--seed", type=int, default=None, help="覆盖模型种子（模型需自带 seed/random_seed 参数）")
    parser.add_argument("--market", default=None, help="覆盖股票池（如 csi300 / csi500）")
    parser.add_argument("--benchmark", default=None, help="覆盖基准（如 SH000300 / SH000905）")
    parser.add_argument("--label-horizon", type=int, default=None, help="标签持有期（天），默认 1")
    parser.add_argument("--provider-uri", default=None, help="覆盖数据目录（如延长后的 cn_data_ext）")
    parser.add_argument("--handler-end", default=None, help="覆盖 handler 的 end_time（延长数据时用）")
    args = parser.parse_args()

    config = YAML(typ="safe", pure=True).load(Path(args.config))
    experiment = args.experiment or Path(args.config).stem
    start_ts, end_ts = pd.Timestamp(args.start), pd.Timestamp(args.end)

    if args.provider_uri is not None:
        config["qlib_init"]["provider_uri"] = args.provider_uri
    if args.handler_end is not None:
        config["data_handler_config"]["end_time"] = args.handler_end

    if args.market is not None:
        config["data_handler_config"]["instruments"] = args.market
    if args.benchmark is not None:
        config["port_analysis_config"]["backtest"]["benchmark"] = args.benchmark
    if args.label_horizon is not None:
        label = f"Ref($close, -{args.label_horizon + 1}) / Ref($close, -1) - 1"
        config["task"]["dataset"]["kwargs"]["handler"]["kwargs"]["label"] = [label]

    qlib.init(**config["qlib_init"])

    # 回测最后一天需要「下一天」取成交价，若 end 正好是日历末日会越界，回退一天
    from qlib.data import D

    cal = D.calendar(start_time=start_ts, end_time=end_ts)
    if len(cal) >= 2 and pd.Timestamp(cal[-1]) == end_ts:
        end_ts = pd.Timestamp(cal[-2])
        print(f"[rolling] 末日不可回测，结束日回退到 {end_ts.date()}")

    handler = init_instance_by_config(config["task"]["dataset"]["kwargs"]["handler"])
    model_cfg = copy.deepcopy(config["task"]["model"])
    inject_seed(model_cfg, args.seed)

    folds = build_folds(start_ts, end_ts, args.train_years, args.valid_years)
    print(f"[rolling] {len(folds)} 折：")
    for fold in folds:
        print(f"  train {fold['train'][0]}~{fold['train'][1]} | valid {fold['valid'][0]}~{fold['valid'][1]} | test {fold['test'][0]}~{fold['test'][1]}")

    preds, labels = [], []
    for i, fold in enumerate(folds, 1):
        dataset = DatasetH(handler=handler, segments=fold)
        model = init_instance_by_config(copy.deepcopy(model_cfg))
        model.fit(dataset=dataset)
        pred = to_series(model.predict(dataset, segment="test"))
        label = dataset.prepare("test", col_set="label", data_key=DataHandlerLP.DK_R)

        preds.append(pred)
        labels.append(pd.Series(label.iloc[:, 0], index=pred.index))

        ic, ric = calc_ic(pred, labels[-1], dropna=True)
        print(
            f"  折 {i} 完成：{fold['test'][0]}~{fold['test'][1]}，"
            f"样本 {len(pred)}，IC={ic.mean():.4f}，RankIC={ric.mean():.4f}"
        )

    pred_all = pd.concat(preds).sort_index()
    label_all = pd.concat(labels).sort_index()
    ic, ric = calc_ic(pred_all, label_all, dropna=True)
    signal = {
        "IC": float(ic.mean()),
        "ICIR": float(ic.mean() / ic.std()),
        "RankIC": float(ric.mean()),
        "RankICIR": float(ric.mean() / ric.std()),
    }

    strategy_cfg = copy.deepcopy(config["port_analysis_config"]["strategy"])
    strategy_cfg["kwargs"]["signal"] = pred_all
    strategy = init_instance_by_config(strategy_cfg)
    backtest_cfg = config["port_analysis_config"]["backtest"]
    report, _ = backtest_daily(
        start_time=str(start_ts.date()),
        end_time=str(end_ts.date()),
        strategy=strategy,
        account=backtest_cfg["account"],
        benchmark=backtest_cfg["benchmark"],
        exchange_kwargs=backtest_cfg["exchange_kwargs"],
    )

    result = summarize(report)

    # 逐年绝对收益（含成本）：qlib 用日收益求和口径，与 risk_analysis 一致
    net = report["return"] - report["cost"]
    yearly = {}
    for year, chunk in net.groupby(net.index.year):
        yearly[str(year)] = {
            "absolute_with_cost": float(chunk.sum()),
            "trading_days": int(len(chunk)),
        }

    print(f"\n===== {experiment}（滚动 {args.train_years} 年训练 / {args.valid_years} 年验证） =====")
    print("逐年含成本绝对收益：")
    for year, m in yearly.items():
        print(f"  {year}: {m['absolute_with_cost']:+.2%}（{m['trading_days']} 天）")
    print("\n全区间：")
    for name, m in result.items():
        print(
            f"  {name:22s} 年化={m['annualized_return']:+.2%}  "
            f"IR={m['information_ratio']:.2f}  最大回撤={m['max_drawdown']:.2%}"
        )
    print("\n信号质量：" + " | ".join(f"{k}={v:.4f}" for k, v in signal.items()))

    summary = {
        "experiment": experiment,
        "config": str(args.config),
        "overrides": {
            "seed": args.seed,
            "market": args.market,
            "benchmark": args.benchmark,
            "label_horizon": args.label_horizon,
            "provider_uri": args.provider_uri,
            "handler_end": args.handler_end,
        },
        "rolling": {
            "start": str(start_ts.date()),
            "end": str(end_ts.date()),
            "train_years": args.train_years,
            "valid_years": args.valid_years,
            "folds": folds,
        },
        "signal": signal,
        "yearly_absolute_with_cost": yearly,
        **result,
    }
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"summary_{experiment}.json"
    out_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    pred_all.to_frame("score").to_pickle(out_dir / f"pred_{experiment}.pkl")
    print(f"\n结果已写入 {out_path}")


if __name__ == "__main__":
    main()
