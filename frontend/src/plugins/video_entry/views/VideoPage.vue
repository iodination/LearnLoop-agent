<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

import { clientFetch, describeError, get, post, request } from '../../../api/request'
import { createTaskStream } from '../../../api/sse'
import { health } from '../../../api/system'
import { getTask, listTurns } from '../../../api/tasks'

/**
 * 视频知识化页面（组 video 的入口界面）。
 *
 * 区块：输入（链接或本地文件）→ 进度（抓取/转写/分块/入库四段，走任务与 SSE）→
 * 来源列表 → 时间轴（[mm:ss] + 段落文本）与质量标记 → 加入知识库/删除。
 */
const API = '/plugins/video.entry'

const STAGE_DEFS = [
  { key: 'fetch', label: '抓取', tool: 'video_fetch' },
  { key: 'transcribe', label: '转写', tool: 'video_transcribe' },
  { key: 'chunk', label: '分块', tool: 'video_chunk' },
  { key: 'ingest', label: '入库', tool: 'kb_ingest_chunks' },
]

const ERROR_TEXT = {
  VIDEO_FETCH_BAD_INPUT: '输入不合法：请输入有效的视频链接，或选择本地文件',
  VIDEO_FETCH_FAILED: '视频抓取失败：请检查链接是否可访问、网络是否正常，以及 yt-dlp/ffmpeg 是否可用',
  VIDEO_FETCH_TOO_LONG: '视频超过配置的最长时长上限（video.max_duration_minutes）',
  VIDEO_TRANSCRIBE_MODEL_MISSING:
    '本地转写模型不可用：请到设置页配置 video.whisper_dir / video.whisper_fallback_dir（需含 model.bin）',
  VIDEO_TRANSCRIBE_DEPENDENCY_MISSING: '转写依赖缺失：请安装 faster-whisper / ffmpeg',
  VIDEO_TRANSCRIBE_FAILED: '语音转写失败：请检查音频文件、模型与运行环境',
  VIDEO_TRANSCRIBE_LOW_QUALITY:
    '转写质量偏低：已显式标记并停止写入知识库，请更换模型或检查音源',
  VIDEO_ENTRY_BAD_PARAMS: '参数不合法：请检查链接/文件与分页参数',
  VIDEO_ENTRY_NOT_FOUND: '该视频来源不存在或已被删除',
  VIDEO_ENTRY_STATE_CONFLICT: '任务仍在排队或执行中，请等待结束或先中止任务后再删除',
}

function makeStages() {
  return STAGE_DEFS.map((item) => ({ ...item, status: 'pending', detail: '', calls: 0 }))
}

const url = ref('')
const fileInput = ref(null)
const selectedFile = ref(null)
const submitting = ref(false)
const submitError = ref('')

const sources = ref([])
const listLoading = ref(false)
const listError = ref('')

const detail = ref(null)
const detailError = ref('')
const deleteError = ref('')

const activeTaskId = ref('')
const activeSourceId = ref('')
const taskState = ref('')
const taskError = ref('')
const streamNote = ref('')
const stages = ref(makeStages())
const healthItem = ref(null)

let stream = null

const STATUS_TEXT = {
  pending: '等待',
  running: '进行中',
  ok: '完成',
  failed: '失败',
  queued: '排队中',
  fetching: '抓取中',
  fetched: '已抓取',
  transcribing: '转写中',
  transcribed: '已转写',
  chunking: '分块中',
  chunked: '已分块',
  ingesting: '入库中',
  succeeded: '已完成',
  low_quality: '质量偏低',
  failed_state: '失败',
}

function stateLabel(state) {
  return STATUS_TEXT[state] || state || '—'
}

function friendlyError(code, fallback) {
  return ERROR_TEXT[code] || fallback || code || '处理失败'
}

function fmtTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0))
  const m = String(Math.floor(total / 60)).padStart(2, '0')
  const s = String(total % 60).padStart(2, '0')
  return `${m}:${s}`
}

function fmtDuration(seconds) {
  const total = Math.max(0, Number(seconds) || 0)
  if (!total) return '—'
  if (total < 60) return `${total.toFixed(0)} 秒`
  const m = Math.floor(total / 60)
  const s = Math.floor(total % 60)
  return `${m}分${String(s).padStart(2, '0')}秒`
}

function stageOf(tool) {
  return stages.value.find((item) => item.tool === tool) || null
}

function closeStream() {
  if (stream) {
    stream.close()
    stream = null
  }
}

function handleEvent({ type, data }) {
  if (type === 'tool_start') {
    const stage = stageOf(data.tool)
    if (stage) {
      stage.status = 'running'
      stage.calls += 1
      stage.detail = data.reason || ''
    }
  } else if (type === 'turn') {
    const stage = stageOf(data.tool)
    if (stage) {
      stage.status = data.outcome === 'ok' ? 'ok' : 'failed'
      stage.detail = data.result || data.error || data.decision || ''
    }
  } else if (type === 'done') {
    taskState.value = data.state || taskState.value
    if (data.summary) taskError.value = data.summary
    if (data.error) taskError.value = data.error
    closeStream()
    loadSources()
    if (activeSourceId.value) loadDetail(activeSourceId.value)
  } else if (type === 'poll') {
    const task = data.task || {}
    taskState.value = task.state || taskState.value
    if (task.state_meta?.terminal) {
      closeStream()
      loadSources()
      if (activeSourceId.value) loadDetail(activeSourceId.value)
    }
  }
}

function subscribeTask(taskId, sourceId) {
  closeStream()
  activeTaskId.value = taskId
  activeSourceId.value = sourceId || activeSourceId.value
  stages.value = makeStages()
  taskError.value = ''
  streamNote.value = 'connecting'
  stream = createTaskStream(taskId, {
    onEvent: handleEvent,
    onStatus: ({ status, reason }) => {
      streamNote.value = status === 'fallback' ? (reason || '事件流不可用，已切换轮询') : status
    },
    onError: (err) => { taskError.value = describeError(err) },
  })
}

async function loadSources() {
  listLoading.value = true
  listError.value = ''
  try {
    const data = await get(`${API}/sources`, { query: { limit: 50, offset: 0 } })
    sources.value = data.items || []
  } catch (err) {
    listError.value = describeError(err)
  } finally {
    listLoading.value = false
  }
}

async function restoreStagesFromHistory(taskId) {
  if (!taskId || stream) return
  try {
    const [task, turns] = await Promise.all([getTask(taskId), listTurns(taskId)])
    if (activeTaskId.value !== taskId) return
    taskState.value = task.state || ''
    const restored = makeStages()
    for (const turn of turns.items || []) {
      const stage = restored.find((item) => item.tool === turn.tool)
      if (!stage) continue
      stage.calls += 1
      stage.status = turn.outcome === 'ok' ? 'ok' : 'failed'
      stage.detail = turn.output || turn.decision || ''
    }
    stages.value = restored
  } catch {
    /* 历史轨迹读不到不影响来源详情 */
  }
}

async function loadDetail(sourceId) {
  detailError.value = ''
  deleteError.value = ''
  try {
    const data = await get(`${API}/sources/${sourceId}`)
    detail.value = data
    activeSourceId.value = sourceId
    const task = data.task
    if (task && task.id) {
      if (task.id !== activeTaskId.value) {
        closeStream()
        activeTaskId.value = task.id
      }
      taskState.value = task.state || taskState.value
      if (!stream) restoreStagesFromHistory(task.id)
    }
  } catch (err) {
    detailError.value = describeError(err)
  }
}

async function selectSource(item) {
  await loadDetail(item.id)
}

function onFileChange(event) {
  const file = event.target.files?.[0] || null
  selectedFile.value = file
}

function clearFile() {
  selectedFile.value = null
  if (fileInput.value) fileInput.value.value = ''
}

async function uploadSelectedFile() {
  const file = selectedFile.value
  const form = new FormData()
  form.append('file', file)
  const response = await clientFetch('/api/files', { method: 'POST', body: form })
  let payload = null
  try {
    payload = await response.json()
  } catch {
    payload = null
  }
  if (!response.ok || payload?.success === false) {
    throw new Error(payload?.error || `文件上传失败（HTTP ${response.status}）`)
  }
  return payload?.data?.id
}

async function submitSource() {
  if (submitting.value) return
  submitError.value = ''
  const link = url.value.trim()
  const file = selectedFile.value
  if (!link && !file) {
    submitError.value = '请输入视频链接或选择本地文件'
    return
  }
  if (link && file) {
    submitError.value = '链接与本地文件请二选一'
    return
  }
  submitting.value = true
  try {
    let body
    if (file) {
      const fileId = await uploadSelectedFile()
      if (!fileId) throw new Error('文件上传成功但未返回 file_id')
      body = { file_id: fileId }
    } else {
      body = { url: link }
    }
    const data = await post(`${API}/sources`, body)
    activeSourceId.value = data.source_id
    activeTaskId.value = data.task_id
    taskState.value = data.state || 'queued'
    stages.value = makeStages()
    subscribeTask(data.task_id, data.source_id)
    await loadSources()
    await loadDetail(data.source_id)
  } catch (err) {
    submitError.value = friendlyError(err?.code, err?.message || String(err))
  } finally {
    submitting.value = false
  }
}

async function removeSource(item) {
  if (!item?.id) return
  const label = item.title || item.id
  if (!window.confirm(`删除来源「${label}」的记录？已写入知识库的条目不会被删除。`)) return
  deleteError.value = ''
  try {
    await request(`${API}/sources/${item.id}`, { method: 'DELETE' })
    if (detail.value?.id === item.id) detail.value = null
    await loadSources()
  } catch (err) {
    deleteError.value = friendlyError(err?.code, err?.message || String(err))
  }
}

async function loadHealth() {
  try {
    const payload = await health()
    const items = payload?.checks?.plugin_items || {}
    healthItem.value = items.video_transcribe_model || null
  } catch {
    healthItem.value = null
  }
}

function refreshAll() {
  loadHealth()
  loadSources()
  if (activeSourceId.value) loadDetail(activeSourceId.value)
}

onMounted(refreshAll)
onBeforeUnmount(closeStream)
</script>

<template>
  <div class="video-page">
    <section class="card">
      <div class="card-head">
        <h2>视频知识化</h2>
        <span class="tag">组 video · 入口 video.entry</span>
        <button class="btn btn-sm" @click="refreshAll">刷新</button>
      </div>
      <p class="muted small">
        粘贴视频链接或选择本地文件 → 抓取 → 本地语音转写 → 按时间戳分块 → 写入知识库。
        长时间转写走任务队列与 SSE 进度，不阻塞请求；质量偏低时会显式标记并停止入库。
      </p>
      <p v-if="healthItem && !healthItem.ok" class="alert warn">
        转写模型不可用：{{ healthItem.detail }}
        （请到 <code>设置</code> 页配置 <code>video.whisper_dir</code> /
        <code>video.whisper_fallback_dir</code>）
      </p>
    </section>

    <div class="grid">
      <!-- 输入 -->
      <section class="card">
        <h2>① 输入</h2>
        <div class="row">
          <input
            v-model="url"
            class="input"
            placeholder="粘贴视频链接（http/https），如 https://www.bilibili.com/video/BV..."
            :disabled="submitting"
            @keyup.enter="submitSource"
          />
        </div>
        <div class="row">
          <input ref="fileInput" type="file" accept="video/*,audio/*" :disabled="submitting" @change="onFileChange" />
          <button v-if="selectedFile" class="btn btn-sm" :disabled="submitting" @click="clearFile">清除文件</button>
        </div>
        <p v-if="selectedFile" class="muted small">
          已选择：{{ selectedFile.name }}（{{ (selectedFile.size / 1024 / 1024).toFixed(1) }} MB）。
          提交时先上传到平台文件存储；默认单文件上限 50MB，可在设置中调高 <code>storage.max_upload_mb</code>。
        </p>
        <p class="muted small">链接与本地文件二选一。提交后立即返回任务 id，下载/转写在后台任务中执行。</p>
        <p v-if="submitError" class="alert">{{ submitError }}</p>
        <div class="row">
          <button class="btn btn-primary" :disabled="submitting" @click="submitSource">
            {{ submitting ? '提交中…' : '加入知识库' }}
          </button>
        </div>
      </section>

      <!-- 进度 -->
      <section class="card">
        <h2>② 进度</h2>
        <div class="row">
          <span class="tag">任务 {{ activeTaskId || '—' }}</span>
          <span class="tag">{{ stateLabel(taskState) }}</span>
          <span class="muted small">事件流：{{ streamNote || 'idle' }}</span>
        </div>
        <p v-if="taskError" class="alert">{{ taskError }}</p>
        <div class="stages">
          <div
            v-for="stage in stages"
            :key="stage.key"
            class="stage"
            :class="stage.status"
          >
            <div class="stage-head">
              <strong>{{ stage.label }}</strong>
              <span class="stage-state">
                {{ stage.status === 'running' ? '进行中…' : stage.status === 'ok' ? '完成' : stage.status === 'failed' ? '失败' : '等待' }}
              </span>
            </div>
            <p v-if="stage.detail" class="muted small stage-detail">{{ stage.detail }}</p>
            <p v-if="stage.calls > 1" class="muted small">已执行 {{ stage.calls }} 次（分批续跑）</p>
          </div>
        </div>
      </section>
    </div>

    <div class="grid">
      <!-- 来源列表 -->
      <section class="card">
        <h2>来源列表</h2>
        <p v-if="listError" class="alert">{{ listError }}</p>
        <table v-if="sources.length" class="table">
          <thead>
            <tr>
              <th>标题 / 链接</th>
              <th>状态</th>
              <th>质量</th>
              <th>时长</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in sources"
              :key="item.id"
              class="clickable"
              :class="{ selected: detail && detail.id === item.id }"
              @click="selectSource(item)"
            >
              <td class="clip">
                <div>{{ item.title || '（未命名）' }}</div>
                <div class="muted small">{{ item.url || item.file_id || '—' }}</div>
              </td>
              <td>{{ stateLabel(item.state) }}</td>
              <td>
                <span v-if="item.quality === 'low' || item.state === 'low_quality'" class="tag warn-tag">low</span>
                <span v-else-if="item.quality === 'ok'" class="tag ok-tag">ok</span>
                <span v-else class="muted">—</span>
              </td>
              <td>{{ fmtDuration(item.duration) }}</td>
              <td>
                <button class="btn btn-sm danger" @click.stop="removeSource(item)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else-if="!listLoading" class="empty">暂无视频来源。提交一个链接或本地文件开始。</div>
        <p v-if="deleteError" class="alert">{{ deleteError }}</p>
      </section>

      <!-- 详情：时间轴 + 质量 + 操作 -->
      <section class="card">
        <h2>③ 时间轴与质量</h2>
        <p v-if="detailError" class="alert">{{ detailError }}</p>
        <div v-if="detail">
          <div class="row">
            <strong>{{ detail.title || '（未命名）' }}</strong>
            <span class="tag">{{ stateLabel(detail.state) }}</span>
            <span v-if="detail.quality === 'low' || detail.state === 'low_quality'" class="tag warn-tag">质量 low</span>
            <span v-else-if="detail.quality === 'ok'" class="tag ok-tag">质量 ok</span>
          </div>
          <p class="muted small">
            时长 {{ fmtDuration(detail.duration) }} · 分块 {{ detail.chunks_count }} ·
            入库 {{ detail.indexed_count }}（跳过 {{ detail.skipped_count }}）
          </p>
          <p v-if="detail.error_code" class="alert">
            {{ friendlyError(detail.error_code, detail.error_code) }}（{{ detail.error_code }}）
          </p>
          <div v-if="detail.quality === 'low' || detail.state === 'low_quality'" class="alert warn">
            <strong>转写质量偏低，已显式标记并停止入库</strong>
            <ul v-if="detail.warnings && detail.warnings.length" class="warn-list">
              <li v-for="(warn, idx) in detail.warnings" :key="idx">{{ warn }}</li>
            </ul>
          </div>
          <div v-else-if="detail.warnings && detail.warnings.length" class="note-box">
            <p class="muted small">降级/质量说明：</p>
            <ul class="warn-list">
              <li v-for="(warn, idx) in detail.warnings" :key="idx">{{ warn }}</li>
            </ul>
          </div>

          <h3>转写时间轴（{{ (detail.segments || []).length }} 段）</h3>
          <div v-if="(detail.segments || []).length" class="timeline">
            <div
              v-for="seg in detail.segments"
              :key="seg.id || seg.seq"
              class="segment"
              :class="{ low: seg.low_confidence }"
            >
              <div class="seg-time">
                <span class="mono">[{{ fmtTime(seg.start_sec) }}]</span>
                <span class="muted small">{{ fmtTime(seg.end_sec) }}</span>
                <span v-if="seg.low_confidence" class="tag warn-tag">低置信</span>
                <span class="muted small">置信度 {{ Number(seg.confidence || 0).toFixed(2) }}</span>
              </div>
              <p class="seg-text">{{ seg.text }}</p>
            </div>
          </div>
          <div v-else class="empty">暂无转写段落（任务尚未完成或转写未产生有效内容）。</div>

          <div class="row actions">
            <button class="btn btn-sm danger" @click="removeSource(detail)">删除该来源</button>
            <span class="muted small">删除只删本插件记录；已入库知识条目保留。</span>
          </div>
        </div>
        <div v-else-if="!detailError" class="empty">点击左侧来源查看时间轴、质量标记与操作。</div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.video-page { display: flex; flex-direction: column; gap: 14px; max-width: 1180px; }
.card {
  background: var(--c-surface);
  border: 1px solid var(--c-border);
  border-radius: var(--radius);
  padding: 16px 18px;
}
.card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; flex-wrap: wrap; }
.card-head .btn { margin-left: auto; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 14px; align-items: start; }
h2 { margin: 0 0 10px; font-size: 14px; font-weight: 650; }
h3 { margin: 14px 0 8px; font-size: 13px; font-weight: 650; }
p { font-size: 13px; line-height: 1.75; margin: 0 0 8px; }
.row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
.tag { font-size: 11px; padding: 1px 8px; border-radius: 6px; background: #eef2ff; color: #4338ca; }
.ok-tag { background: var(--c-success-soft); color: var(--c-success); }
.warn-tag { background: var(--c-warn-soft); color: var(--c-warn); }
.input {
  flex: 1; min-width: 200px; padding: 7px 10px;
  border: 1px solid var(--c-border-strong); border-radius: var(--radius-sm);
  font-size: 13px; font-family: inherit; background: var(--c-surface); color: var(--c-text);
}
.input:focus { outline: 2px solid var(--c-primary-soft); border-color: var(--c-primary); }
.empty {
  padding: 12px 14px; border-radius: 8px; background: var(--c-warn-soft);
  color: var(--c-warn); font-size: 12.5px;
}
.alert {
  margin: 0 0 8px; padding: 9px 12px; border-radius: 8px;
  background: var(--c-danger-soft); color: var(--c-danger); font-size: 12.5px;
}
.alert.warn { background: var(--c-warn-soft); color: var(--c-warn); font-weight: 600; }
.note-box {
  margin: 0 0 8px; padding: 8px 12px; border-radius: 8px;
  background: var(--c-surface-2, #fafbfc); border: 1px dashed var(--c-border-strong);
}
.warn-list { margin: 4px 0 0; padding-left: 18px; font-size: 12.5px; line-height: 1.7; font-weight: 400; }
.stages { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.stage {
  border: 1px solid var(--c-border); border-radius: 8px; padding: 10px;
  background: #fafbfc; min-height: 74px;
}
.stage.running { border-color: var(--c-primary); background: var(--c-primary-soft); }
.stage.ok { border-color: var(--c-success); background: var(--c-success-soft); }
.stage.failed { border-color: var(--c-danger); background: var(--c-danger-soft); }
.stage-head { display: flex; justify-content: space-between; gap: 6px; font-size: 12.5px; margin-bottom: 4px; }
.stage-state { font-size: 11px; color: var(--c-muted); }
.stage-detail { margin: 0; word-break: break-word; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.table th, .table td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--c-border); vertical-align: top; }
.table th { color: var(--c-muted); font-weight: 500; font-size: 11.5px; }
.clickable { cursor: pointer; }
.clickable:hover { background: #f3f6fb; }
.clickable.selected { background: var(--c-primary-soft); }
.clip { max-width: 240px; word-break: break-word; }
.btn.danger { color: var(--c-danger); }
.timeline { display: flex; flex-direction: column; gap: 8px; max-height: 420px; overflow-y: auto; padding-right: 4px; }
.segment {
  border: 1px solid var(--c-border); border-radius: 8px; padding: 8px 10px;
  background: #fafbfc;
}
.segment.low { border-color: var(--c-warn); background: var(--c-warn-soft); }
.seg-time { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
.seg-text { white-space: pre-wrap; word-break: break-word; margin: 0; }
.mono { font-family: var(--mono); font-size: 12px; }
.actions { margin-top: 10px; margin-bottom: 0; }
.small { font-size: 11.5px; }
.muted { color: var(--c-muted); }
code { font-family: var(--mono); font-size: 12px; }
@media (max-width: 720px) {
  .stages { grid-template-columns: repeat(2, 1fr); }
}
</style>
