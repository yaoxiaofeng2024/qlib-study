"""信号平滑叠加：对子模型的每日预测做按股票的时间序列滚动平均。

动机见 journal/06_signal_smoothing.md：模型本身的截面排序有日间抖动，
直接喂给 TopkDropout 会产生大量边缘换手。对每只股票的历史预测做短窗口均值，
使排序更稳定、换手更低，从而减少成本拖累。只能使用过去与当日预测，无未来信息。

用法（yaml）：
    model:
        class: SmoothSignalModel
        module_path: models.signal_smooth
        kwargs:
            window: 5
            model:
                class: ...
                module_path: ...
                kwargs: {...}
"""

from __future__ import annotations

import pandas as pd

from qlib.model.base import Model
from qlib.utils import init_instance_by_config


class SmoothSignalModel(Model):
    def __init__(self, model, window: int = 5, seed=None, **kwargs):
        self.model_config = model
        self.window = window
        self.seed = seed
        self.model: Model | None = None

    def fit(self, dataset, **kwargs) -> "SmoothSignalModel":
        if self.seed is not None:
            sub_kwargs = self.model_config.setdefault("kwargs", {})
            key = "random_seed" if "random_seed" in sub_kwargs else "seed"
            sub_kwargs[key] = self.seed
        self.model = init_instance_by_config(self.model_config)
        self.model.fit(dataset=dataset)
        return self

    def predict(self, dataset, segment="test") -> pd.Series:
        if self.model is None:
            raise ValueError("model is not fitted yet!")
        raw = self.model.predict(dataset, segment)
        if isinstance(raw, pd.DataFrame):
            raw = raw.iloc[:, 0] if raw.shape[1] == 1 else raw.mean(axis=1)
        pred = pd.Series(raw).sort_index()
        # index = (datetime, instrument)；按 instrument 分组做时间序滚动均值
        smoothed = pred.groupby(level="instrument").transform(
            lambda s: s.rolling(self.window, min_periods=1).mean()
        )
        return smoothed
