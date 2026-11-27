"""按 qlib workflow 配置跑一次实验，统一输出「绝对 + 超额」两套口径的指标。

为什么需要它：qlib 的 PortAnaRecord 只落盘超额收益分析，策略自身的绝对收益
不在 artifact 里。本脚本从 report_normal_1day.pkl 补算绝对口径，并把结果写成
reports/summary_<experiment>.json，供横向对比。

用法：
    .venv/bin/python scripts/run_experiment.py configs/exp/e01_xxx.yaml
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import qlib  # noqa: E402
from qlib.config import C  # noqa: E402
from qlib.contrib.evaluate import risk_analysis  # noqa: E402
from qlib.model.trainer import task_train  # noqa: E402

REPORT_ARTIFACT = "portfolio_analysis/report_normal_1day.pkl"


def risk(series: pd.Series) -> dict:
    """qlib 口径的风险分析：日收益均值 × 238 年化，累计和口径算回撤。"""
    return risk_analysis(series, freq="day")["risk"].to_dict()


def summarize(report: pd.DataFrame) -> dict:
    """把回测报告拆成四套口径。return 为未扣成本的策略收益。"""
    return {
        "absolute_with_cost": risk(report["return"] - report["cost"]),
        "absolute_without_cost": risk(report["return"]),
        "excess_with_cost": risk(report["return"] - report["bench"] - report["cost"]),
        "excess_without_cost": risk(report["return"] - report["bench"]),
        "benchmark": risk(report["bench"]),
    }


def format_table(result: dict, signal: dict) -> str:
    rows = []
    for name, m in result.items():
        rows.append(
            {
                "口径": name,
                "年化": f"{m['annualized_return']:.2%}",
                "IR": f"{m['information_ratio']:.2f}",
                "最大回撤": f"{m['max_drawdown']:.2%}",
            }
        )
    table = pd.DataFrame(rows).to_string(index=False)
    sig = " | ".join(f"{k}={v:.4f}" for k, v in signal.items())
    return f"{table}\n\n信号质量：{sig}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("config", help="workflow yaml 路径")
    parser.add_argument("--experiment", default=None, help="实验名，默认取配置文件名")
    parser.add_argument("--uri-folder", default="mlruns", help="mlflow 落盘目录")
    parser.add_argument("--seed", type=int, default=None, help="固定随机种子（DoubleEnsemble 的特征筛选含随机置换）")
    parser.add_argument("--topk", type=int, default=None, help="覆盖持仓数量（集中度实验用）")
    parser.add_argument("--n-drop", type=int, default=None, help="覆盖每期换出数量")
    parser.add_argument("--market", default=None, help="覆盖股票池（如 csi300 / csi500）")
    parser.add_argument("--benchmark", default=None, help="覆盖基准（如 SH000300 / SH000905）")
    parser.add_argument("--label-horizon", type=int, default=None, help="标签持有期（天），默认 1；如 5 表示未来 5 日收益")
    args = parser.parse_args()

    config = YAML(typ="safe", pure=True).load(Path(args.config))
    experiment = args.experiment or config.get("experiment_name") or Path(args.config).stem

    strategy_kwargs = config["port_analysis_config"]["strategy"]["kwargs"]
    if args.topk is not None:
        strategy_kwargs["topk"] = args.topk
    if args.n_drop is not None:
        strategy_kwargs["n_drop"] = args.n_drop
    if args.market is not None:
        config["data_handler_config"]["instruments"] = args.market
    if args.benchmark is not None:
        config["port_analysis_config"]["backtest"]["benchmark"] = args.benchmark
    if args.label_horizon is not None:
        label = f"Ref($close, -{args.label_horizon + 1}) / Ref($close, -1) - 1"
        config["task"]["dataset"]["kwargs"]["handler"]["kwargs"]["label"] = [label]

    if args.seed is not None:
        import random

        import numpy as np

        np.random.seed(args.seed)
        random.seed(args.seed)
        model_kwargs = config["task"]["model"]["kwargs"]
        # CatBoost 只认 random_seed，其它模型用 seed
        model_kwargs["random_seed" if "random_seed" in model_kwargs else "seed"] = args.seed

    exp_manager = C["exp_manager"]
    exp_manager["kwargs"]["uri"] = "file:" + str(ROOT / args.uri_folder)
    qlib.init(**config["qlib_init"], exp_manager=exp_manager)

    recorder = task_train(config["task"], experiment_name=experiment)
    recorder.save_objects(config=config)

    report = recorder.load_object(REPORT_ARTIFACT, trusted=True)
    result = summarize(report)

    logged = recorder.list_metrics()
    signal = {
        "IC": logged.get("IC", float("nan")),
        "ICIR": logged.get("ICIR", float("nan")),
        "RankIC": logged.get("Rank IC", float("nan")),
        "RankICIR": logged.get("Rank ICIR", float("nan")),
    }

    print(f"\n===== {experiment} =====")
    print(format_table(result, signal))

    summary = {
        "experiment": experiment,
        "config": str(args.config),
        "overrides": {
            "seed": args.seed,
            "topk": args.topk,
            "n_drop": args.n_drop,
            "market": args.market,
            "benchmark": args.benchmark,
            "label_horizon": args.label_horizon,
        },
        "signal": signal,
        **result,
    }
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"summary_{experiment}.json"
    out_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")


if __name__ == "__main__":
    main()
