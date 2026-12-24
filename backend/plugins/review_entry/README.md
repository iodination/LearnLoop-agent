# W5 · 复习

从侧栏进入「复习」页面 `/review`。在「从知识库加入复习」中检索，选择一个已有条目加入。新条目立即到期，重复加入会保留原有进度。标记记住或忘记后，可在「复习记录」核对最近一次结果和下次复习时间。

- 首次复习使用 `review.interval_start`（默认 1 天）。后续记住时按当前难度系数延长间隔，忘记时回到初始间隔并记录一次遗忘。
- `review.daily_limit`（默认 20）控制每日可见的待复习数量，每天按 UTC 计算。
- 「薄弱点」按严重度排序，从 W4 的 `tutor_expose_weakpoints` 读取，可回到来源作业，也可以检索相关知识条目。W4 关闭时该区提示「作业辅导依赖未就绪」，其他复习功能仍然可用。
- W5 通过工具读取知识库和作业辅导。原文和向量由 W1 管理，W5 只写自己的复习表。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/plugins/review/items` | `view=due\|all\|history`，支持 `limit` 和 `offset` |
| POST | `/api/plugins/review/items` | 传入 `item_id`，将已有知识条目加入复习 |
| POST | `/api/plugins/review/items/<id>/mark` | 传入布尔值 `remembered` |
| GET | `/api/plugins/review/weakpoints` | 从作业辅导刷新薄弱点快照 |

## 验证

进入 `backend` 执行 `python -m pytest tests/contract_review.py`。回到仓库根目录执行 `python scripts/check_boundaries.py`。现场验证时，先确认知识库中已有可检索的条目。
