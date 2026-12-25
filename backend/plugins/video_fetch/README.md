# video.fetch（视频知识化 · 抓取）

组 `video` 的数据层与抓取插件（非入口），随平台主干 `main` 提供。

## 负责什么

- 对外工具 `video_fetch`：解析视频链接下载音频，或登记已上传的本地文件，返回
  `{source_id, title, duration, local_path}`。
- 数据表（E5）：
  - `plg_video_fetch_source`：来源、状态、质量、转写/分块/入库进度；
  - `plg_video_fetch_segment`：保留的转写段落（时间轴与分块依据）。
- 组内数据工具（内部，仅 `resolve_tool` 使用）：来源/段落读写、批次原子落库、
  分块清单存取。

## 扩展点

- `errors`：`VIDEO_FETCH_*`
- `models`：`VideoSource` / `VideoSegment`
- `tools`：`video_fetch` + 组内数据工具
- `health`：`video_fetch`

## 依赖

- 系统：`ffmpeg` / `ffprobe` 在 PATH 中（媒体时长探测与转写音频切片）。
- Python（**不写入平台 requirements.txt**）：`yt-dlp`；`av`（可选，时长探测回退）。

## 设置（声明方为 video.transcribe）

读取 `video.max_duration_minutes`（默认 180）。

## 已知限制

- 下载/登记会先校验时长，超过上限返回 `VIDEO_FETCH_TOO_LONG`。
- 临时下载目录由 Host API `create_workdir("video")` 创建在平台受控工作目录（默认
  `MKAP_DATA_DIR/work/video`，不依赖系统 TEMP / `tempfile.mkdtemp`）；可用环境变量
  `MKAP_VIDEO_WORK_DIR` 指定专用可写目录，或 `MKAP_WORK_DIR` 指定共享工作根。
  每次抓取使用独立随机子目录并在结束/失败时清理；产物通过 Host API `save_upload` 存入平台文件存储。
- 删除来源只删本插件两张表的记录，不删除平台上传文件、不删除已入库知识条目。
- 本地文件经平台 `POST /api/files` 上传；平台默认 50MB 上限可在设置中调高。
- 抓取内容仅用于本地学习，不提供二次分发能力。
