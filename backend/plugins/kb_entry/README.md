# kb.entry · 知识库入口（接口 + 页面）

知识库内核（W1，组 `kb`）的前端入口插件：提供知识库的 HTTP 接口与 `/kb` 页面。

## 负责什么

- E2 接口（前缀 `/api/plugins/kb.entry`；统一响应 `{success, data}` / `{success:false, error, code}`）：

| 方法 | 路径 | 说明 | HTTP 状态映射 |
| --- | --- | --- | --- |
| GET | `/items` | 条目列表；查询参数 `source_ref`、`source_type`、`limit`（默认 20，1–100）、`offset`（默认 0） | 成功 `{items, total, limit, offset}` |
| GET | `/items/<item_id>` | 条目详情 | 不存在 → 404 `KB_STORE_NOT_FOUND` |
| POST | `/search` | 检索（请求/响应同 `kb_search`） | 空 query → 400 `KB_SEARCH_EMPTY_QUERY` |
| POST | `/ask` | 问答（请求/响应同 `kb_ask`） | 空问题 → 400 `KB_QA_EMPTY_QUESTION` |
| POST | `/reindex` | 重建索引（`force` 为布尔值） | 非法 force → 400 `KB_ENTRY_BAD_PARAMS` |
| GET | `/stats` | `{items, embeddings, dim, last_indexed_at}` | — |

  状态映射：input 类错误 → 400（`KB_STORE_NOT_FOUND` → 404）；capability / quality → 503；internal → 500。
  接口只做参数校验 → 调对应已注册工具（`resolve_tool`）→ 包装结果，不含业务逻辑。
- E7 前端页面：`frontend/src/plugins/kb_entry/`
  - `manifest.js`：`id: kb.entry`、`group: kb`、`nav` + 路由 `/kb`（`views/KbPage.vue`）。
  - `views/KbPage.vue` 四个区块：
    1. **检索**：输入问题 → 命中列表（文本片段、出处 provenance、来源类型、相关度分数）；空结果明确提示；
    2. **问答**：提问 → 回答 + 引用列表；无覆盖时突出显示"知识库暂无覆盖"及原因；
    3. **浏览**：按 `source_type` / `source_ref` 筛选、分页、点击条目查看全文与出处详情；
    4. **状态**：条目数、向量数、向量维数、最近索引时间、「重建索引」按钮与结果/错误提示。
     - **联网来源标注**：检索命中、问答引用、浏览列表与条目详情中，`provenance` 含 `#url=` 片段时显示
       「来源：联网搜索」+ 可点击 URL（仅 `http://` / `https://` 渲染为链接，其他按纯文本显示）；原有文档/视频出处保持原样。
- 错误码（E6）：`KB_ENTRY_BAD_PARAMS`。
- 健康项（E9）：`kb_entry_api`，检查入口依赖的工具是否都已注册。

## 扩展点

E2（6 条 HTTP 接口）、E6、E7（前端页面，manifest 声明 `frontend: "kb_entry"` + `frontend_entry: True`）、E9。

## 依赖

- 插件依赖：`kb.qa`、`kb.store`（传递包含 `kb.search`、`kb.embed`，满足组规则 C2）。
- 前端只通过 `frontend/src/api/request.js` 的 `get/post` 调 `/api/plugins/kb.entry/...`。

## 配置项

本插件不声明设置；知识库设置组 `kb` 由 `kb.embed` 声明。

## 已知限制

- 当前没有条目删除/编辑接口（知识条目来自写入方提交的 chunks，幂等更新由 provenance 控制）。
- 接口直接调用工具，不经过任务轨迹与预算（属于面向界面与调试的直接调用接口）。
- 分页上限 `limit ≤ 100`；`source_type` 只接受 `document` / `video` / `other`。
