# 媒体知识化平台 · 插件化基础平台

> 面向多人协作的基础框架。平台负责契约、装配、调度、存储与设置；
> 业务功能以插件形式实现，按统一契约接入。
>
> **基线版本 `v1.0.0`**：内核 + 9 个扩展点 + W1–W6 核心插件 + 协作工具链。
> 既有业务功能按课程要求全部废止（原实现保留于本地，处置方式见
> [既有功能处置与复用说明](平台化/03-既有功能处置与复用说明.md)）。
>
> **W1–W6 均为 `main` 的核心插件**：知识库（W1）、资料库（W2）、视频知识化（W3）、作业辅导（W4）、复习（W5）、学习看板（W6），随主干提供，无需单独下载或合并其他分支。
>
> **示例插件已移至参考分支**：原 9 个示例/演示插件（`demo.*`）已从 `main` 移除，完整内容保留在 `reference/1.0.0-dev`（1.0.0 开发参考分支，基线提交 `19da266`）。`main` 仅包含 W1–W6 的 21 个核心插件。

## ⚠️ 已知问题警告：知识库问答可能误判“无覆盖”（DEF-07，暂未修复）

> **使用知识库问答（`POST /api/plugins/kb.entry/ask` 或 `kb_ask`）前请阅读本节。**
>
> 在当前版本中，知识库问答可能把**实际可以回答**的问题错误地返回为 `covered=false`（“知识库暂无覆盖”）。这通常发生在使用者用自然中文意译术语提问、而课件原文主要使用英文术语时：即使检索上下文已经包含答案，模型仍可能判断资料不足。
>
> 第四轮测试实测：提问“根据课件，边界值分析的五值法取哪五个值？”时，平台两次均返回无覆盖；但本次检索的前 5 条命中中实际包含课件 07 第 9 页，原文完整列出了 `Min:0`、`Min+:1`、`Nom:56`、`Max-:99`、`Max:100`。改用课件原文术语（`Normal Boundary Values` / `Example1` / `Min、Min+、Nom、Max-、Max`）提问后，同一模型可以正确回答并引用该页。
>
> **该问题尚未修复（不属于“资料未入库”或“密钥未配置”）。在修复前，请使用者务必自行检查，不要仅凭“知识库暂无覆盖”就认定没有相关内容：**
>
> 1. 查看本次问答的检索命中或直接使用知识库检索/资料预览，人工核对原文是否已经包含答案；
> 2. 若为自然中文问法被拒答，改用课件中出现的英文术语、示例名称或具体数值重新提问；
> 3. 对问答结论自行复核引用出处；无法确认时，以检索到的原始课件内容为准。
>
> 其他类似的“中文意译术语与英文课件表述不一致、正确页面排名靠后”的问题也可能受到影响。本警告仅说明 DEF-07；使用问答时仍应遵守知识库问答的无覆盖提示与引用核对要求。

---

## 核心插件（W1–W6）

W1–W6 均为 `main` 的核心插件，随主干 `main` 提供。各组由入口插件与能力插件组成，HTTP 接口统一位于 `/api/plugins/...` 下（成功返回 `{success, data}`，失败返回 `{success:false, error, code}`）。

### W1 · 知识库（组 `kb`）

**功能**：知识条目与向量的存储、本地模型向量化、语义检索、检索增强问答（带引用，无覆盖时如实告知）、知识库浏览与索引重建；向 W2/W3/W4 提供公共写入（`kb_ingest_chunks`）与检索（`kb_search`）工具。

- 入口插件：`kb.entry`（页面 `/kb`）；能力插件：`kb.store` / `kb.embed` / `kb.search` / `kb.qa`
- 设置组：`kb`（由 `kb.embed` 声明，`kb.embedding_dir` 指向本地 ONNX 模型目录）
- 接口前缀：`/api/plugins/kb.entry`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/items` | 条目列表；支持 `source_ref`、`source_type`、`limit`、`offset` |
| GET | `/items/<item_id>` | 条目详情 |
| POST | `/search` | 语义检索（请求/响应同 `kb_search`） |
| POST | `/ask` | 检索增强问答（请求/响应同 `kb_ask`） |
| POST | `/reindex` | 重建向量索引（`force` 布尔值） |
| GET | `/stats` | 条目数 / 向量数 / 向量维数 / 最近索引时间 |

**对外工具**：`kb_ingest_chunks`（批量写入文本块）、`kb_search`（语义检索）、`kb_ask`（带引用问答）、`kb_reindex`（重建索引）、`kb_lookup_items`（按 provenance / source_ref 只读查询）。

### W2 · 资料库（组 `ingest`）

**功能**：上传 docx / pptx / pdf / md / txt 课件，解析为带位置的文本块，清洗分块后通过 `kb_ingest_chunks` 写入知识库；页面支持上传、列表、详情预览、重新入库与删除。PDF/PPTX 的图片页需先做文字识别。

- 入口插件：`ingest.entry`（页面 `/ingest`）；能力插件：`ingest.parse` / `ingest.chunk`
- 设置组：`ingest`（由 `ingest.parse` 声明）
- 接口前缀：`/api/plugins/ingest`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/upload` | 上传文件（multipart 字段 `file`）；返回 202 与 `material_id`、`file_id`、`task_id`、`state` |
| GET | `/materials` | 资料列表（`limit` 1–100、`offset`） |
| GET | `/materials/<id>` | 资料详情：已写入块数、告警、带原文位置的文本块、失败原因 |
| DELETE | `/materials/<id>` | 删除本插件记录及预览（处理中返回 409；平台原始上传与已入库条目保留） |

**工具**：`ingest_parse`（解析）、`ingest_chunk`（分块）；**任务类型**：`ingest_document`（parse → chunk → `kb_ingest_chunks`，分批续跑）。
**额外依赖**（按需安装）：`python-docx`、`python-pptx`、`pdfplumber`；向量化依赖见 W1。

### W3 · 视频知识化（组 `video`）

**功能**：接收视频链接或本地文件 → 抓取 → 本地语音转写 → 质量校验 → 按时间戳分块 → 写入知识库；任务分批断点续跑，低置信度内容显式告警。

- 入口插件：`video.entry`（页面 `/video`）；能力插件：`video.fetch` / `video.transcribe`
- 设置组：`video`（由 `video.transcribe` 声明）
- 接口前缀：`/api/plugins/video.entry`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/sources` | 提交 `{url}` 或 `{file_id}`，创建来源记录与 `video_ingest` 任务，返回 202 `{source_id, task_id, state}` |
| GET | `/sources` | 来源分页列表（`limit`、`offset`） |
| GET | `/sources/<id>` | 来源详情（含 `segments` 与任务快照） |
| DELETE | `/sources/<id>` | 删除本插件来源与段落记录（任务排队/执行中返回 409；不删已入库知识条目） |

**工具**：`video_fetch`、`video_transcribe`（`video_chunk` 为组内工具）；**任务类型**：`video_ingest`（抓取 → 转写 → 分块 → `kb_ingest_chunks`）。
**额外依赖**：`yt-dlp`、`faster-whisper`，系统 `ffmpeg` / `ffprobe`；本地 Whisper 模型目录（设置项 `video.whisper_dir` / `video.whisper_fallback_dir`）。未安装依赖或未选择模型目录时插件仍可加载，但对应健康项报不可用，相关工具/任务返回可读错误，不影响平台与知识库基础功能。
**启用方式**：`pip install yt-dlp faster-whisper`，先把 faster-whisper/CTranslate2 格式的模型下载到本机项目外部的目录，再在设置页「视频知识化」的 **本地转写模型** 下拉中选择（兜底模型可选，同样来自已下载的本地模型），随后在「视频知识化」页面提交链接或本地文件。详细契约见 `backend/plugins/video_fetch/README.md`、`backend/plugins/video_transcribe/README.md`、`backend/plugins/video_entry/README.md`。
**本地转写模型外置（不随项目分发）**：本项目只提供模型格式说明、目录发现与保存/健康校验，**不会在安装包、压缩包、前端静态资源或 Git 仓库中附带任何模型权重，也不会自动下载模型或替用户选中默认模型**；未选择前 `video.whisper_dir` 为空，健康项提示先下载再选择。设置页下拉实时只读扫描本机已下载的模型目录（根目录的直接子目录本身须含 `model.bin`）：可用环境变量 `MKAP_VIDEO_MODEL_DIRS`（多个目录用系统路径分隔符分隔）指定自定义模型仓库；程序同时查看当前已保存目录及其父目录，以及常见外部目录 `D:\Models`（Windows）、用户主目录下 `Models` / `models`。把已下载的模型目录放入任一扫描根（或设置该环境变量）后刷新/重新打开设置页，即可在「本地转写模型」中自行选择；列表只展示既有目录，不会复制或上传模型文件。保存时校验目录存在且含 `model.bin`，无效目录整体拒绝；模型权重不进入本仓库或构建产物。
**用户须自行选择合适模型**：这是使用视频转写的质量前提。中文技术课程建议在 GPU 环境优先评估多语种 `large-v3`（质量优先）或 `large-v3-turbo`（速度优先），CPU 环境建议至少 `medium` 级或性能可承受的 `large-v3-turbo` 低精度版本；`tiny`／`base` 及只支持英语的蒸馏模型不建议用于本课程最终入库转写。请同时选择与设备匹配的 `video.compute`（CUDA：`float16`／`int8_float16`；CPU：`int8`／`int8_float16`）。模型选择不替代质量门禁；换模型后请用小样本检查术语、繁简一致性、置信度与结尾完整性，不合格时更换更合适模型并重新转写，不达标内容不得入库。详细说明与除换模型外的解码提示、音频预处理、领域质量门禁、句子边界分块、低质隔离重转写与检索证据门槛见 [video.transcribe README](backend/plugins/video_transcribe/README.md)。
**临时工作目录**：抓取下载与转写切片的中间文件统一放平台受控目录（默认 `MKAP_DATA_DIR/work/video`），不依赖系统 TEMP 或 `tempfile.mkdtemp`。如默认目录不可写，可把环境变量 `MKAP_VIDEO_WORK_DIR` 指向服务进程可写的目录；`MKAP_WORK_DIR` 可为所有使用该能力的工作域指定共享工作根。

### W4 · 作业辅导（组 `tutor`）

**功能**：解析作业要求（文本/文档/截图）→ 拆解步骤并关联知识点（`kb_search`，空命中标记未覆盖、不编造）→ L1–L4 分级指导与级别留痕 → 草稿只做问题检查、不改写 → 弱项汇总供 W5 读取。空命中时可联网搜索 / 扩充知识库（作业级两个独立开关，默认关闭）。

- 入口插件：`tutor.entry`（页面 `/tutor`）；能力插件：`tutor.parse` / `tutor.plan` / `tutor.guide` / `tutor.draft`
- 设置组：`tutor`（由 `tutor.parse` 声明）
- 接口前缀：`/api/plugins/tutor.entry` 与 `/api/plugins/tutor.guide`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/assignments` | 提交作业要求（成功 201） |
| GET | `/assignments` | 作业列表（`limit` / `offset`） |
| GET | `/assignments/<id>` | 作业详情（含作业级开关） |
| POST | `/assignments/<id>/options` | 保存双开关 `{web_search_enabled, kb_expand_enabled}` |
| POST | `/assignments/<id>/plan` | 拆步骤并关联知识点/联网参考（返回 `warnings`） |
| GET | `/assignments/<id>/steps` | 读取步骤与覆盖自检 |
| POST | `/assignments/<id>/steps/<seq>/draft` | 草稿检查（L3+），返回问题与追问，不返回改写结果 |
| POST | `/assignments/<id>/level`（`tutor.guide`） | 切换 L1–L4 并留痕 |
| POST | `/assignments/<id>/guide`（`tutor.guide`） | 生成对应级别的指导 |
| GET | `/assignments/<id>/levels`（`tutor.guide`） | 读取级别留痕 |

**工具**：`tutor_parse_assignment`、`tutor_plan_steps`、`tutor_guide`、`tutor_review_draft`、`tutor_expose_weakpoints`（供 W5 只读消费）；**任务类型**：`tutoring`。L1 不调用模型；L4 结果带「AI 生成，不可提交」标注且 `submittable=false`。

### W5 · 复习（组 `review`）

**功能**：基于知识库条目做间隔重复复习：加入复习、到期列表、记住/忘记标记与下次复习时间计算（起始间隔与每日上限可配置），并把 W4 的薄弱点汇总为复习薄弱点列表（来源可追溯）；W4 未启用时薄弱点区提示依赖未就绪，其余功能可用。

- 入口插件：`review.entry`（页面 `/review`）；能力插件：`review.schedule` / `review.weakpoint`
- 设置组：`review`（由 `review.schedule` 声明）
- 接口前缀：`/api/plugins/review`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/items` | 复习项/记录列表：`view=due\|all\|history`，支持 `limit`、`offset` |
| POST | `/items` | 传入 `item_id`，将已有知识条目加入复习（重复加入保留原进度） |
| POST | `/items/<id>/mark` | 标记记住/忘记（布尔值 `remembered`）并更新下次复习时间 |
| GET | `/weakpoints` | 从作业辅导刷新薄弱点快照 |

**工具**：`review_due`、`review_mark`、`review_add_item`、`review_list_items`、`review_list_weakpoints`。

### W6 · 学习看板（组 `insight`）

**功能**：只读聚合平台任务与执行轨迹，展示任务总数、成功率、平均耗时、失败原因分布、工具调用分布与最近任务；支持按时间窗口筛选，不依赖其他业务组、不保存统计数据。

- 入口插件：`insight.entry`（页面 `/insight`）；能力插件：`insight.stats`
- 设置组：`insight`（由 `insight.stats` 声明，`insight.window_days` 默认 7，范围 1–90）
- 接口前缀：`/api/plugins/insight`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/stats` | 学习统计；查询参数 `days`（1–90）、`limit`（1–1000，默认 200）；返回任务/失败/工具统计与 `recent_tasks` |

**工具**：`insight_stats`（同样的统计口径）。

---

## 本机访问保护与出站限制

平台默认面向本机单用户运行（`server.host=127.0.0.1`），并启用以下保护：

- **本机会话**：除 `GET /api/health` 与 `POST /api/auth/session` 外，`/api/*` 需要先建立会话（`HttpOnly` + `SameSite=Strict` 的进程级随机 Cookie，后端重启后失效；前端 `request.js` 已自动建立并处理 401 重试）。非浏览器客户端需先 `POST /api/auth/session` 保存 Cookie；非安全方法还必须带请求头 `X-MKAP-Client: web`，且 `Origin`（若有）须为同源、本机 Vite 开发地址（`http://127.0.0.1:5173` / `http://localhost:5173` / `http://[::1]:5173`）或 `MKAP_ALLOWED_ORIGINS` 中列出的来源。pytest 的 `TESTING=True` 夹具跳过本会话/CSRF 校验。
- **Host 白名单**：只接受回环主机名、`server.host`（非通配）以及 `MKAP_ALLOWED_HOSTS`（逗号分隔的主机名），用于阻止 DNS rebinding。
- **模型/搜索地址白名单**：`model.llm_base_url` 与 `search.base_url` 只允许 `https://` 白名单主机（默认仅 `api.deepseek.com`）；使用其他兼容服务时设置 `MKAP_LLM_ALLOWED_HOSTS` 追加主机名；内网/回环端点还需显式设置 `MKAP_ALLOW_PRIVATE_ENDPOINTS=1`。在校验与实际发请求前都会检查，避免把 `MKAP_LLM_API_KEY` 发往任意地址。
- **任务参数校验**：创建任务时（`/api/tasks` 与 `Host.create_task`）按任务声明的 `params_schema` 校验，参数不合法直接返回 400 `BAD_PARAMS`。
- **视频下载**：`video_fetch` 只接受公网 `http(s)` 链接，拒绝本机/内网/保留地址与带凭据的 URL（`MKAP_ALLOW_PRIVATE_ENDPOINTS=1` 可显式放开内网限制）；单次下载上限 512 MB，`socket_timeout=20s`；中止信号会在下载进度回调/转写检查点生效。

---

## 环境构建与启动

### 后端

```bash
cd backend
pip install -r requirements.txt
python app.py                      # http://127.0.0.1:5000/api/health
```

### 前端

```bash
cd frontend
npm install
npm run dev                        # http://127.0.0.1:5173
```

### Windows 一键启动

```powershell
.\start.cmd                          # 后端 + 前端，就绪后打开浏览器
.\start.cmd -BackendOnly             # 仅后端
.\start.cmd -Stop                    # 停止前后端
.\start.cmd -DataDir D:\mkapp-dev    # 独立数据目录
.\start.cmd -NoBrowser               # 不自动打开浏览器
.\start.cmd -Python D:\path\python.exe   # 显式指定后端解释器
```

启动器（`scripts/launch.py`）按以下顺序探测可用的后端解释器，并逐个验证
`flask / flask_sqlalchemy / dotenv` 是否可导入：`.venv` → `MKAPP_PYTHON` → 本机 conda 环境 →
`PATH` 中的 `python`。全部不可用时打印各候选的失败原因与安装指引，不会停在
`ModuleNotFoundError`。

首次启动若 `frontend/node_modules` 不存在，将自动执行 `npm install`。
后端与前端日志分别写入 `data/logs/backend.log`、`data/logs/frontend.log`。

### 启动后应满足的判据

| 判据 | 预期 |
| --- | --- |
| `GET /api/health` | `status = ok`，`checks.plugins.summary.total = enabled = 21`、`failed = 0` |
| 前端侧栏 | 三个平台页 + 6 个核心组入口（知识库 `/kb`、资料库 `/ingest`、视频知识化 `/video`、作业辅导 `/tutor`、复习 `/review`、学习看板 `/insight`），无分组标题 |
| 设置页 | 含平台五组（模型服务 / 预算与上限 / 运行日志 / 文件存储 / 联网搜索）与核心插件六组（`kb` / `ingest` / `video` / `tutor` / `review` / `insight`）；不再有 demo 设置项 |
| 平台总览页 | 21 个插件状态均为 `enabled`；有前端路由的插件显示「打开页面 →」入口 |

> 涉及模型调用的能力（`llm_chat`）须在 `backend/.env` 中配置 `DEEPSEEK_API_KEY`（官方示例变量名；平台仍兼容旧的 `MKAP_LLM_API_KEY`，两者都有时旧变量名优先）。默认按官方示例接入：服务地址 `https://api.deepseek.com`（不带 `/v1`）、模型 `deepseek-flash`，并在网关中对 `deepseek-flash` 附带 `reasoning_effort="high"` 与 `extra_body={"thinking":{"type":"enabled"}}`。`deepseek-flash` 是思考模型，推理 token 也计入 `max_tokens`；连通性自检已为正文预留足够预算并拒绝把「HTTP 200 但 content 为空」误报为成功。
> 生成预算可在设置页「模型服务」中由用户调整：`model.generation_max_tokens` 为单次生成预算（默认 4096，范围 256–32768），`model.generation_retry_max_tokens` 为截断重试预算（默认 8192，范围 512–65536，且不得小于初始预算）。两项同时约束 L2～L4 指导与知识库问答的结构化生成；截断重试只提高预算一次，不会把半截内容当成功。
> 未配置不影响启动：知识库浏览/设置/统计等不依赖模型的功能仍可用，涉及模型的功能会返回可读错误并提示配置。

---

## 目录结构

```
backend/
├── app.py                 装配入口（8 步固定顺序，见 01 体系结构设计说明 4.1）
├── core/                  平台内核
│   ├── contracts/         插件契约（manifest / tool / settings / task / api）
│   ├── registry/          运行期注册表（tools / tasks / blueprints / settings / health / errors）
│   ├── loader.py          发现 → 校验 → 依赖排序 → 预检 → 提交（两阶段）
│   ├── host.py            Host API：插件唯一可用的能力面
│   ├── boundary.py        依赖边界扫描（CI 与本地共用同一实现）
│   └── errors.py          错误分类与错误码目录
├── infra/                 db / models（仅 5 张平台表）/ bus / state / runner / llm
├── agent/                 编排循环、决策源、预算控制
├── api/                   接入层：health / tasks / events / settings / platform
├── plugins/               W1–W6 核心插件（21 个；示例插件见参考分支 reference/1.0.0-dev）
└── tests/                 契约 / 加载器 / 接口 / 边界四组测试

frontend/src/
├── plugin-host/registry.js  前端插件注册表（Vite glob 构建期发现）
├── router/index.js          平台路由 + 插件路由（自动追加）
├── components/AppShell.vue  侧栏：三个平台页面（不含插件页面）
├── views/                   Home / TaskCenter / Settings / NotFound（均为平台能力）
└── plugins/                 前端插件（页面 / 设置面板）

scripts/
├── new_plugin.py           插件骨架生成
├── check_boundaries.py     依赖边界检查（CI 卡口 1）
├── check_commits.py        协作报表：提交次数、目录归属、越界改动
└── verify_platform.py      装配自检：插件 / 注册表 / 数据表

平台化/                     交付文档（总体设计 / 体系结构 / 公约 / 处置说明 / 协同规范 / 实施规程 / 平台接口规约）
工作包/                     W1–W6 工作包：目标、前置依赖、交接接口规约
.github/                    CI、PR 模板、CODEOWNERS、issue 模板
```

---

## 扩展点定义

| # | 扩展点 | 插件声明位置 | 平台职责 | 命名空间约束 |
| --- | --- | --- | --- | --- |
| E1 | 工具 | `tools.py:TOOLS` | 注册、超时、重试、轨迹落库 | 工具名全局唯一 |
| E2 | 接口 | `api.py:bp` | 注册至 Flask | 必须位于 `/api/plugins/<id>` |
| E3 | 设置 | `settings.py:SETTINGS` | 合并白名单、渲染、校验、落盘 | 键 `<group>.<field>`，group 全局唯一 |
| E4 | 任务类型 | `tasks.py:TASKS` | 调度、状态机、SSE 进度 | 类型码为小写下划线 |
| E5 | 数据表 | `models.py:MODELS` | 建表时机（`create_all` 前导入） | 表名 `plg_<id下划线>_*` |
| E6 | 错误码 | `errors.py:ERRORS` | 分类、可重试判定、目录 | 码前缀 `<ID大写>_` |
| E7 | 前端页面 | `src/plugins/<id>/manifest.js` | 自动注册路由；入口在总览页插件表 | 路由不得与平台或其他插件重复 |
| E8 | 设置面板 | 前端 manifest 的 `settingsPanels` | 渲染于设置页固定插槽 | 面板名唯一 |
| E9 | 健康项 | `health.py:ITEMS` | 汇总至 `/api/health` | 名称唯一 |

完整契约见 [插件开发公约](平台化/02-插件开发公约.md)。

---

## 交付文档

| 文档 | 内容 |
| --- | --- |
| [00 平台总体设计](平台化/00-平台总体设计.md) | 定位、约束、分层、扩展点、数据流、接口一览、验收判据 |
| [01 体系结构设计说明](平台化/01-体系结构设计说明.md) | 设计目标、体系结构视图、装配机制、Host API、设置集成、可替换性论证、取舍与风险 |
| [02 插件开发公约](平台化/02-插件开发公约.md) | 契约、命名空间、目录规范、扩展点实现、测试要求、验收清单 |
| [03 既有功能处置与复用说明](平台化/03-既有功能处置与复用说明.md) | 原实现模块 → 建议插件 id → 可复用文件 → 改造步骤 |
| [04 协同开发与配置管理规范](平台化/04-协同开发与配置管理规范.md) | 角色、分支模型、提交规范、PR 流程、CI 卡口、冲突处置、记录导出 |
| [05 插件开发实施规程](平台化/05-插件开发实施规程.md) | 环境构建、基线验证、实施阶段、验证规程、失败处置、实施检查表 |
| [06 平台接口规约](平台化/06-平台接口规约.md) | Host API、HTTP 接口、错误码、设置、插件契约（平台自身提供的接口与规约） |

---

## 三条不可放宽的约束

1. **插件仅允许引用 `core.host` 与 `core.contracts.*`**。引用 `infra` / `agent` / `api` / `config` 等内核模块由 CI 拦截。
2. **业务数据表归属插件**。平台仅保留 5 张表（`task` / `agent_turn` / `tool` / `budget_log` / `plugin_state`），业务表统一使用 `plg_*` 前缀。
3. **设置项只声明，不渲染、不落盘**。插件提供字段定义，平台负责展示、校验与写入；插件不得直接修改 `settings.json`。

## 平台接口一览

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查（含插件健康项） |
| GET | `/api/platform/plugins` | 插件加载报告（启用 / 失败 / 原因） |
| GET | `/api/platform/contracts` | 扩展点目录 |
| GET | `/api/platform/errors` | 错误码目录 |
| GET | `/api/platform/summary` | 注册表规模统计 |
| POST | `/api/platform/plugins/<id>/disable` `/enable` | 启停（重启生效） |
| GET | `/api/meta/states` `/task-types` `/tools` | 元数据（前端唯一来源） |
| GET | `/api/settings` | 配置快照（分组 + 字段 + 值，不含密钥） |
| PUT | `/api/settings` | 保存（逐项校验，失败整体拒绝） |
| POST | `/api/settings/check` | 连通性校验（真实请求） |
| POST | `/api/tasks` | 创建任务（类型由插件注册） |
| GET | `/api/tasks` `/tasks/<id>` `/tasks/<id>/turns` | 列表 / 详情 / 轨迹回看 |
| GET | `/api/tasks/<id>/events` | SSE 事件流（支持 `Last-Event-ID` 补发） |
| POST | `/api/tasks/<id>/abort` `/resume` | 中止 / 续跑 |

## 许可

课程项目，未声明开源许可证。示例插件（`demo.*`）已移至参考分支 `reference/1.0.0-dev`，可作为插件实现的参考基线；`main` 仅保留 W1–W6 核心插件。
