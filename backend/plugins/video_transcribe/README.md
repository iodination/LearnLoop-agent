# video.transcribe（视频知识化 · 转写）

> **外置可选插件**：本插件属于 W3 视频知识化，仅随可选分支 `feat/video-impl` 提供；主干 `main` 默认不下载、不加载。

组 `video` 的能力插件（非入口），依赖 `video.fetch`。

## 负责什么

- 对外工具 `video_transcribe`：本地语音转写、质量校验、按时间窗分批续跑。
- 组内工具 `video_chunk`：把保留段落按时间戳合并为 `#t=<起>-<止>` 的入库分块。
- 设置组 `video`（全部 6 个字段，由本插件声明）：
  - `video.whisper_dir` / `video.whisper_fallback_dir`
  - `video.device`（cuda/cpu）/ `video.compute`
  - `video.language`
  - `video.max_duration_minutes`
- 健康项：`video_transcribe_model`、`video_transcribe_deps`。

## 关键行为

- 模型缓存按 `(目录, 设备, 精度)` 单例；回退链：主模型配置 → 主模型 cpu/int8 →
  兜底目录配置 → 兜底 cpu/int8；CUDA 首次推理失败会降级 CPU 重试一次。
- `local_files_only=True`：只读本地模型，不联网下载。
- 每次调用处理一个时间窗（CPU 首次 60 秒音频、GPU 首次 300 秒，之后按实测速度自适应，
  目标墙钟约 400 秒），返回 `done=false` 时由任务决策源继续调用；段落与 cursor 同事务落库。
- 质量口径：有效文本 < 50 字判 failed；丢弃字符占比 > 50% 或低置信度段占比 > 30% 判 low；
  低置信度段保留并标记供界面高亮；low 时 tool 成功返回 `quality="low"`，任务在入库前终止。
- 反幻觉参数：`compression_ratio_threshold=2.4`、`log_prob_threshold=-1.0`、
  `no_speech_threshold=0.6`、`condition_on_previous_text=False`、`vad_filter=True`。

## 依赖

- 系统：`ffmpeg` / `ffprobe` 在 PATH 中（切分转写时间窗）。
- Python（**不写入平台 requirements.txt**）：`faster-whisper`（自带 `ctranslate2` / `av` /
  `onnxruntime` 等）；GPU 可选 `nvidia-cublas-cu12`（Windows 下插件会自动加入 DLL 搜索路径）。

## 已知限制

- 模型目录为空 / 不存在 / 缺少 `model.bin` 时健康项报不可用，工具返回
  `VIDEO_TRANSCRIBE_MODEL_MISSING`（不崩溃）。
- 平台单工具硬超时 10 分钟，长视频需要多个转写回合；平台单任务预算上限 1800 秒 / 40 回合，
  超大视频任务可能进入 PARTIAL，可续跑。
- 质量阈值目前为代码常量（不提供设置项）。
