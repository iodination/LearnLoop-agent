# video.entry（视频知识化 · 入口）

> **外置可选插件**：本插件属于 W3 视频知识化，仅随可选分支 `feat/video-impl` 提供；主干 `main` 默认不下载、不加载、不注册 `/video` 页面。

组 `video` 的前端入口插件，依赖 `video.transcribe`（传递依赖 `video.fetch`）、
`kb.embed` 与 `kb.store`。

## 负责什么

- 接口（E2，前缀 `/api/plugins/video.entry`）：
  - `POST /sources`：提交 `{url}` 或 `{file_id}`，创建来源记录与 `video_ingest` 任务，立即返回
    `{source_id, task_id, state}`（HTTP 202）；
  - `GET /sources`：分页列表（`limit` 1–100、`offset` ≥0）；
  - `GET /sources/<id>`：详情（来源字段 + `segments` + `task` 快照）；
  - `DELETE /sources/<id>`：删除本插件来源与段落记录（任务排队/执行中返回 409）。
- 任务类型（E4）：`video_ingest`，流程
  `video_fetch → video_transcribe（多批）→ video_chunk → kb_ingest_chunks（分批）`；
  每步工具回合都会出现在任务轨迹与 SSE 的 `tool_start`/`turn` 事件中，前端据此展示四段进度。
- 健康项：`video_entry_api`（接口依赖的工具是否注册齐全）。
- 前端页面：`frontend/src/plugins/video_entry/`，路由 `/video`。

## 任务参数

```json
{"source_id": "…"}                  // POST /sources 预创建来源时使用（推荐）
{"url": "https://…"}               // 也可直接从任务台提交
{"file_id": "…"}                   // 平台上传文件 id
```

## 已知限制

- 平台单任务预算上限为 1800 秒 / 40 回合；超长视频任务可能进入 PARTIAL，可通过任务续跑
  （`POST /api/tasks/<id>/resume`）继续，进度保存在来源记录中。
- 平台工具失败不会自动终止任务，因此最终任务状态可能显示为 `FAILED` + `DECIDE_ERROR`，
  具体业务错误码（`VIDEO_*` / `KB_*`）记录在 `GET /sources/<id>` 的 `error_code` 与任务摘要中。
- 删除只删本插件记录：不删除平台上传文件，也不删除已写入知识库的条目。
- 入库 `kb_ingest_chunks` 失败时，来源的 `error_code` 会记录上游返回的 `KB_*` 码。
