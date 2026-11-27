"""多模型截面 rank 平均集成。

为什么用 rank 而不是直接平均预测值：不同模型输出的量纲/分布不同（例如
DEnsemble 是回归目标、XGBoost 是另一套损失），直接平均会被尺度大的模型主导。
按日截面做百分位排名后再平均，只保留「同日内的相对排序」信息，等价于对每个
模型做一次横截面标准化。

用法（yaml）：
    model:
        class: RankAvgEnsembleModel
        module_path: models.rank_ensemble
        kwargs:
            models:
                - class: ...
                  module_path: ...
                  kwargs: {...}
"""

from __future__ import annotations

import pandas as pd

from qlib.model.base import Model
from qlib.utils import init_instance_by_config


class RankAvgEnsembleModel(Model):
    def __init__(self, models, seed=None, **kwargs):
        self.model_configs = models
        self.seed = seed
        self.models: list[Model] = []

    def fit(self, dataset, **kwargs) -> "RankAvgEnsembleModel":
        self.models = []
        for cfg in self.model_configs:
            if self.seed is not None:
                sub_kwargs = cfg.setdefault("kwargs", {})
                key = "random_seed" if "random_seed" in sub_kwargs else "seed"
                sub_kwargs[key] = self.seed
            model = init_instance_by_config(cfg)
            model.fit(dataset=dataset)
            self.models.append(model)
        return self

    def predict(self, dataset, segment="test") -> pd.Series:
        if not self.models:
            raise ValueError("model is not fitted yet!")
        ranks = []
        for model in self.models:
            raw = model.predict(dataset, segment)
            if isinstance(raw, pd.DataFrame):
                raw = raw.iloc[:, 0] if raw.shape[1] == 1 else raw.mean(axis=1)
            pred = pd.Series(raw).sort_index()
            # 按 datatime 做截面百分位排名，再等权平均
            ranks.append(pred.groupby(level="datetime").rank(pct=True))
        return sum(ranks) / len(ranks)
