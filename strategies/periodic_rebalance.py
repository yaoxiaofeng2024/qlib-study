"""按固定交易日间隔调仓的 TopkDropout。

在非调仓日返回空决策，持仓不动；调仓日完全沿用 TopkDropout 的选股与下单逻辑。
与 WeeklyRebalanceStrategy 的区别是：按交易日步数计数，而不是按星期几。
"""

from __future__ import annotations

from qlib.backtest.decision import TradeDecisionWO
from qlib.contrib.strategy.signal_strategy import TopkDropoutStrategy


class PeriodicRebalanceStrategy(TopkDropoutStrategy):
    """每 rebalance_interval 个交易日调仓一次，其余交易日不产生订单。"""

    def __init__(self, *args, rebalance_interval: int = 2, **kwargs):
        super().__init__(*args, **kwargs)
        if rebalance_interval < 1:
            raise ValueError("rebalance_interval 必须 >= 1")
        self.rebalance_interval = rebalance_interval

    def generate_trade_decision(self, execute_result=None):
        trade_step = self.trade_calendar.get_trade_step()
        if trade_step % self.rebalance_interval != 0:
            return TradeDecisionWO([], self)
        return super().generate_trade_decision(execute_result)
