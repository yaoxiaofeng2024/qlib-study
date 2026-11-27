"""周频调仓版 TopkDropout。

在原策略外面加一层调仓日过滤：只有指定星期几才生成订单，其余交易日返回空决策。
目的：降低换手和交易成本，同时保持持仓数严格等于 topk（不在非调仓日买卖）。
"""

from __future__ import annotations

import pandas as pd

from qlib.backtest.decision import TradeDecisionWO
from qlib.contrib.strategy.signal_strategy import TopkDropoutStrategy


class WeeklyRebalanceStrategy(TopkDropoutStrategy):
    """每周固定一天调仓，其余交易日不产生任何订单。

    参数 rebalance_weekday 用 pandas 约定：0=周一，4=周五。
    """

    def __init__(self, *args, rebalance_weekday: int = 0, **kwargs):
        super().__init__(*args, **kwargs)
        self.rebalance_weekday = rebalance_weekday

    def generate_trade_decision(self, execute_result=None):
        trade_step = self.trade_calendar.get_trade_step()
        trade_start_time, _ = self.trade_calendar.get_step_time(trade_step)
        if pd.Timestamp(trade_start_time).weekday() != self.rebalance_weekday:
            return TradeDecisionWO([], self)
        return super().generate_trade_decision(execute_result)
