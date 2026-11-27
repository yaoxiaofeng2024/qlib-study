# Phase 0 审计与基准复现

> 执行时间：2026-11-27；代码版本 `4e7b266`（工作区含未提交的实验脚本与 journal）。

## 1. 环境

| 项 | 值 |
|---|---|
| Python | 3.11 |
| Qlib | vendored（`vendor/qlib`），`provider_uri=~/.qlib/qlib_data/cn_data_ext` |
| LightGBM / XGBoost / CatBoost | 已装（CatBoost 用 `bootstrap_type=Bernoulli`，CPU 不支持 Poisson） |
| 内存 / GPU | 约 6GB 可用 / 无 |

## 2. 时间戳审计（结论：无同日未来函数，存在 1 日执行滞后）

信号链条：

1. **特征**：`Alpha158` 的表达式在日期 `t` 使用截至 `t` 收盘的 OHLCV
   （如 `KMID=(close-open)/open`），标签为 `Ref($close,-6)/Ref($close,-1)-1`，
   即 `t` 日预测的是 `close(t+1) → close(t+6)` 的收益。
2. **下单**：`TopkDropoutStrategy.generate_trade_decision` 中
   `pred_start_time, pred_end_time = self.trade_calendar.get_step_time(trade_step, shift=1)`
   （[signal_strategy.py](../../vendor/qlib/qlib/contrib/strategy/signal_strategy.py)），
   `shift=1` 表示**使用上一交易日的信号**。
3. **成交**：`backtest_daily` 固定 `freq="day"`、`deal_price="close"`，
   即 `t` 日信号在 `t+1` 日收盘成交。

`get_step_time` 的实现（[utils.py](../../vendor/qlib/qlib/backtest/utils.py)）：
`calendar_index = start_index + trade_step - shift`，确认 `shift=1` 取的是前一日。

因此：**特征截止 `t-1` 收盘 → 预测 `t-1` → `t` 日收盘成交**，没有使用 `t` 日收盘价去成交
`t` 日的单，不存在同日未来函数。代价是信号比可交易时点早一天，属于保守口径。

首日特例：`trade_step=0` 时 `shift=1` 指向测试区间前一日，该日无预测 → 不下单，不影响结论。

## 3. 归一化与切分

- `RobustZScoreNorm` / `Fillna` 的 `fit_start_time=2008-01-01, fit_end_time=2014-12-31`，
  仅用 2008–2014 拟合后固定，**不随滚动折更新**（已知偏差：统计量偏旧，但无未来信息）。
- 训练/验证/测试按年向前滚动，无随机打乱；5 日标签在折边界存在最多 5 日的标签重叠，
  未做 purge（已知轻微乐观，记录在案）。

## 4. 数据审计

| 项 | 结果 |
|---|---|
| 日历 | 2008-01-01 ~ 2026-11-27，4549 个交易日 |
| all.txt 标的 | 3875（含指数与退市） |
| bin 与日历对齐 | 3874/3875 对齐；异常 1 只：`SH000905`（未延长，benchmark 改用 SH000300） |
| 成分重建 | csi300/csi500 按季度快照，2021–2026 每年恰好 300/500 只 |
| 复权 | 以重叠期收盘比例对齐（CV 阈值 5e-3），1 只失败 |

### 4.1 新增基本面数据的关键缺陷（已处理）

东方财富业绩报表（`stock_yjbb_em`）的「最新公告日期」经核验**不能代表该报告期的披露日**：
2023Q1 样本中位数是 2024-04-30（即下一年年报的公告日），96.4% 的样本滞后超过 180 天。

处理方式：改用**法定披露截止日**作为可得日——一季报/年报 4-30、半年报 8-31、三季报 10-31。
A 股实际披露只会早于截止日，因此该规则**不构成未来函数**，代价是信息平均滞后数周，
在报告中一律标注为「保守 PIT（截止日口径）」，不宣称严格 PIT。

另：ROE 恰为 0 视为缺失（银行等行业毛利率为空，保持 NaN 由 Fillna 处理）。

## 5. 基准复现

| 配置 | 2021 绝对 | 2022 | 2023 | 2024 | 2025 | 2026 YTD | 全期年化 | 超额 | 回撤 | RankIC |
|---|---|---|---|---|---|---|---|---|---|---|
| 三模共识 + 5 日标签（r8） | +0.31% | −4.01% | −8.81% | +20.74% | +26.17% | −2.01% | 5.40% | 8.67% | −38.67% | 0.0320 |

与 `reports/summary_r8_ens_label5_ext.json` 一致（同一预测文件回放，差异 0）。

## 6. 结论

1. 未发现可确认的未来函数；旧结果 5.40% 可作为**已审计基准**，不需要滞后特征重跑。
2. 唯一已知乐观项：5 日标签跨折未 purge；影响有限，将在 Phase 1 的敏感性中单独记录。
3. 数据可用于后续 A/B/C 三方向实验。
