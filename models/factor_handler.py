"""在 Alpha158 之上追加外部因子字段的 handler。

外部字段（如 FUND_ROE）已由 scripts/build_factor_bins.py 写成 qlib bin，
这里只把它们作为 `$FUND_XXX` 表达式拼进特征列表。
"""

from __future__ import annotations

from qlib.contrib.data.handler import Alpha158


class Alpha158Fund(Alpha158):
    def __init__(self, *args, fund_fields=None, **kwargs):
        self.fund_fields = list(fund_fields or [])
        super().__init__(*args, **kwargs)

    def get_feature_config(self):
        exprs, names = super().get_feature_config()
        for field in self.fund_fields:
            if field not in names:
                exprs.append(f"${field}")
                names.append(field)
        return exprs, names
