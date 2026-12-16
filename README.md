# 媒体知识化平台 · 插件化基础平台

> 面向多人协作的基础框架。平台负责契约、装配、调度、存储与设置；
> 业务功能以插件形式实现，按统一契约接入。
>
> **基线版本 `v1.0.0`**：内核 + 9 个扩展点 + 9 个示例插件 + 协作工具链。
> 既有业务功能按课程要求全部废止（原实现保留于本地，处置方式见
> [既有功能处置与复用说明](平台化/03-既有功能处置与复用说明.md)）。

> **可选分支说明**：当前分支 `feat/video-impl` 是**外置可选插件分支**，在基础平台与 W1 知识库内核之上额外包含
> **W3 视频知识化**（`video.fetch` / `video.transcribe` / `video.entry` 与 `/video` 页面）。
> 主干 `main` 默认**不包含**本插件；不需要视频知识化的用户请直接使用 `main`，无需下载或合并本分支。
> 需要视频知识化的用户可下载本分支 ZIP，或按下方说明只检出 W3 相关文件到自己的主干工作区。

---

## 外置可选插件（按需下载）

**主干 `main` 的默认下载 / 默认构建只包含基础框架与 W1 知识库内核**，不包含 W3 视频知识化。
W3 作为**外置可选插件**单独维护在可选分支，需要该功能的用户按需下载，不需要的用户无需下载任何 W3 文件：

| 外置可选插件 | 内容 | 按需获取方式 | 额外依赖（不写入 `backend/requirements.txt`） |
| --- | --- | --- | --- |
| W3 视频知识化（插件组 `video`：`video.fetch` / `video.transcribe` / `video.entry`，页面 `/video`） | 视频链接或本地文件 → 抓取 → 本地语音转写 → 时间戳分块 → 写入知识库 | GitHub 切换/下载分支 [`feat/video-impl`](https://github.com/iodination/LearnLoop-agent/tree/feat/video-impl) 的 ZIP；或本地 `git fetch origin feat/video-impl` 后按需检出（见下） | `yt-dlp`、`faster-whisper`，系统 `ffmpeg`/`ffprobe`；本地 Whisper 模型目录（设置项 `video.whisper_dir` 等） |

> 说明：W3 的接口、任务、错误码、表名、设置与界面要求见其分支内 `backend/plugins/video_*/README.md`；本仓库工作包文档（`工作包/`）不进版本库。

按需安装到现有工作区（只取 W3 相关文件；不需要时不要执行）：

```bash
git fetch origin feat/video-impl
git checkout origin/feat/video-impl -- \
  backend/plugins/video_fetch backend/plugins/video_transcribe backend/plugins/video_entry \
  frontend/src/plugins/video_entry \
  backend/tests/test_contract_video.py backend/tests/test_video_real_model.py
pip install yt-dlp faster-whisper        # 可选依赖：仅启用 W3 时需要
```

下载整包也可以直接使用 GitHub 上 `feat/video-impl` 分支的 Download ZIP；**不使用该分支时，主干 `main` 的下载与启动不包含 W3 插件，也不会注册 `video_ingest` 任务或 `/video` 页面**。
启用 W3 后在设置页填写 `video.whisper_dir`（faster-whisper/CTranslate2 本地模型目录，含 `model.bin`）与 `video.whisper_fallback_dir` 即可。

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
| `GET /api/health` | `status = ok`，`checks.plugins.summary.enabled = 9` |
| 前端侧栏 | 三个平台页 + 3 个组入口（空白功能 A / 依赖链演示 / 示例页），无分组标题 |
| 设置页 | 含平台三组（模型服务 / 预算与上限 / 运行日志）与插件两组（demo.settings / demo.full） |
| 平台总览页 | 9 个插件状态均为 `enabled`；有前端路由的插件显示「打开页面 →」入口 |

> 涉及模型调用的能力（`llm_chat`）须在 `backend/.env` 中配置 `MKAP_LLM_API_KEY`。
> 未配置不影响启动：示例任务 `demo_run` 采用脚本决策，不调用模型。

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
├── plugins/               全部功能实现（含 9 个示例插件）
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

课程项目，未声明开源许可证。仓库内示例插件可作为插件实现的参考基线。
