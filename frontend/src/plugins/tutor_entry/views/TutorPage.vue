<script setup>
import { computed, onMounted, ref, watch } from 'vue'

import { clientFetch, describeError, get, post } from '../../../api/request'
import { getSettings } from '../../../api/settings'
import { useRoute } from 'vue-router'

/**
 * 作业辅导页面（组 tutor 的入口 tutor.entry）。
 * 数据来源：
 *  - 作业/规划/草稿接口：/api/plugins/tutor.entry
 *  - 级别/指导/留痕接口：/api/plugins/tutor.guide
 * 前端不硬编码级别语义：allowed / forbidden / submittable 均由后端返回。
 */
const route = useRoute()
const ENTRY_API = '/plugins/tutor.entry'
const GUIDE_API = '/plugins/tutor.guide'
const LEVEL_CHOICES = ['L1', 'L2', 'L3', 'L4']

// ---- 设置（仅用于提示截图解析模型是否已配置）----
const settingsValues = ref({})
const multimodalConfigured = computed(
  () => String(settingsValues.value['tutor.multimodal_model'] || '').trim().length > 0,
)

async function loadSettings() {
  try {
    const snapshot = await getSettings()
    settingsValues.value = snapshot?.values || {}
  } catch {
    settingsValues.value = {}
  }
}

// ---- 作业列表 ----
const assignments = ref([])
const listLoading = ref(false)
const listError = ref('')

async function loadAssignments() {
  listLoading.value = true
  listError.value = ''
  try {
    const data = await get(`${ENTRY_API}/assignments`, { query: { limit: 50, offset: 0 } })
    assignments.value = data.items || []
  } catch (err) {
    listError.value = describeError(err)
    assignments.value = []
  } finally {
    listLoading.value = false
  }
}

// ---- 提交作业要求 ----
const rawKind = ref('text')
const rawInput = ref('')
const selectedFile = ref(null)
const fileInput = ref(null)
const submitLoading = ref(false)
const submitError = ref('')
const submitNote = ref('')

const fileAccept = computed(() =>
  rawKind.value === 'image' ? 'image/*' : '.txt,.md,.markdown,.text,text/plain',
)

function onFileChange(event) {
  selectedFile.value = event.target?.files?.[0] || null
}

async function uploadSelectedFile() {
  const file = selectedFile.value
  if (!file) throw new Error('请选择要上传的文件')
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
    const error = new Error(payload?.error || `上传失败（HTTP ${response.status}）`)
    error.code = payload?.code || `HTTP_${response.status}`
    throw error
  }
  return payload?.data?.id
}

async function submitAssignment() {
  submitError.value = ''
  submitNote.value = ''
  if (rawKind.value === 'text' && !rawInput.value.trim()) {
    submitError.value = '请粘贴作业要求文本'
    return
  }
  if (rawKind.value !== 'text' && !selectedFile.value) {
    submitError.value = `请选择要上传的${rawKind.value === 'doc' ? '文档' : '截图'}`
    return
  }
  submitLoading.value = true
  try {
    let fileId = ''
    if (rawKind.value !== 'text') fileId = await uploadSelectedFile()
    const payload = { raw_input: rawInput.value, raw_kind: rawKind.value }
    if (fileId) payload.file_id = fileId
    const data = await post(`${ENTRY_API}/assignments`, payload)
    submitNote.value = `已创建作业 ${data.assignment_id}：${(data.items || []).length} 项要求、${
      (data.constraints || []).length
    } 条约束`
    await loadAssignments()
    if (data.assignment_id) await selectAssignment(data.assignment_id)
  } catch (err) {
    if (
      err.code === 'TUTOR_PARSE_MULTIMODAL_MISSING' ||
      String(err.message || '').includes('多模态')
    ) {
      submitError.value =
        '未配置截图解析多模态模型（tutor.multimodal_model），请改粘贴文字，或在设置页配置模型'
    } else {
      submitError.value = describeError(err)
    }
  } finally {
    submitLoading.value = false
  }
}

// ---- 当前作业 / 步骤 / 覆盖 ----
const current = ref(null)
const currentError = ref('')
const steps = ref([])
const coverage = ref(null)
const requirementCoverage = ref(null)
const stepsError = ref('')
const expanded = ref({})
const planLoading = ref(false)
const planError = ref('')
const planNote = ref('')
const planWarnings = ref([])
const currentId = computed(() => current.value?.id || '')

// ---- 作业级开关：联网搜索 / 知识库扩充（两个独立开关，按作业保存）----
const webSearchEnabled = ref(false)
const kbExpandEnabled = ref(false)
const optionsLoading = ref(false)
const optionsError = ref('')

function syncOptionsFromCurrent() {
  webSearchEnabled.value = !!current.value?.web_search_enabled
  kbExpandEnabled.value = !!current.value?.kb_expand_enabled
}

async function saveOptions() {
  if (!currentId.value) return
  optionsLoading.value = true
  optionsError.value = ''
  try {
    const data = await post(`${ENTRY_API}/assignments/${currentId.value}/options`, {
      web_search_enabled: webSearchEnabled.value,
      kb_expand_enabled: kbExpandEnabled.value,
    })
    webSearchEnabled.value = !!data.web_search_enabled
    kbExpandEnabled.value = !!data.kb_expand_enabled
    if (current.value) {
      current.value.web_search_enabled = webSearchEnabled.value
      current.value.kb_expand_enabled = kbExpandEnabled.value
    }
  } catch (err) {
    optionsError.value = describeError(err)
    syncOptionsFromCurrent()
  } finally {
    optionsLoading.value = false
  }
}

function handleWebSearchChange(event) {
  webSearchEnabled.value = !!event.target.checked
  if (!webSearchEnabled.value) kbExpandEnabled.value = false
  saveOptions()
}

function handleKbExpandChange(event) {
  kbExpandEnabled.value = !!event.target.checked
  saveOptions()
}

const SOURCE_LABELS = { document: '文档', video: '视频', other: '其他' }

function kpSourceLabel(kp) {
  const type = String(kp?.source_type || '').trim()
  if (type) return SOURCE_LABELS[type] || type
  return ''
}

function kpUrl(kp) {
  const prov = String(kp?.provenance || '')
  const marker = '#url='
  const idx = prov.indexOf(marker)
  if (idx < 0) return ''
  const url = prov.slice(idx + marker.length)
  return /^https?:\/\//.test(url) ? url : ''
}

function stepBadge(step) {
  if ((step.knowledge_points || []).length) return { cls: 'ok', text: '已覆盖' }
  if ((step.web_sources || []).length) return { cls: 'warn', text: '联网参考' }
  return { cls: 'warn', text: '知识库暂无覆盖' }
}

function webSourceStatusLabel(src) {
  const status = src?.status || ''
  if (status === 'indexed') return '已写入知识库'
  if (status === 'existing') return '已在知识库（复用）'
  if (status === 'reference') return '仅联网参考（未写入知识库）'
  if (status === 'failed') return '未写入知识库'
  return status || '联网参考'
}

function toggleStep(seq) {
  expanded.value = { ...expanded.value, [seq]: !expanded.value[seq] }
}

function shortText(text, limit = 28) {
  const value = String(text || '')
  return value.length > limit ? `${value.slice(0, limit)}…` : value
}

async function selectAssignment(itemOrId) {
  const id = typeof itemOrId === 'string' ? itemOrId : itemOrId?.id
  if (!id) return
  currentError.value = ''
  try {
    current.value = await get(`${ENTRY_API}/assignments/${id}`)
    expanded.value = {}
    planNote.value = ''
    planError.value = ''
    planWarnings.value = []
    optionsError.value = ''
    syncOptionsFromCurrent()
    draftBody.value = ''
    draftResult.value = null
    draftError.value = ''
    levelError.value = ''
    levelNote.value = ''
    level.value = current.value?.assist_level || 'L1'
    guideStepSeq.value = null
    await loadSteps()
    await loadLevelLogs()
    draftStepSeq.value = steps.value.length ? steps.value[0].seq : null
    await fetchGuide()
  } catch (err) {
    currentError.value = describeError(err)
    current.value = null
    steps.value = []
    coverage.value = null
    requirementCoverage.value = null
  }
}

async function loadSteps() {
  if (!currentId.value) return
  stepsError.value = ''
  try {
    const data = await get(`${ENTRY_API}/assignments/${currentId.value}/steps`)
    steps.value = data.steps || []
    coverage.value = data.coverage || null
    requirementCoverage.value = data.requirement_coverage || null
  } catch (err) {
    stepsError.value = describeError(err)
    steps.value = []
    coverage.value = null
    requirementCoverage.value = null
  }
}

async function runPlan() {
  if (!currentId.value) return
  planLoading.value = true
  planError.value = ''
  planNote.value = ''
  try {
    const data = await post(`${ENTRY_API}/assignments/${currentId.value}/plan`, {})
    steps.value = data.steps || []
    coverage.value = data.coverage || null
    requirementCoverage.value = data.requirement_coverage || null
    planWarnings.value = data.warnings || []
    expanded.value = {}
    if (!steps.value.some((s) => s.seq === draftStepSeq.value)) {
      draftStepSeq.value = steps.value.length ? steps.value[0].seq : null
    }
    if (guideStepSeq.value !== null && !steps.value.some((s) => s.seq === guideStepSeq.value)) {
      guideStepSeq.value = null
    }
    const webRefSteps = steps.value.filter((s) => (s.web_sources || []).length).length
    const reqCov = requirementCoverage.value
    planNote.value =
      `已拆解 ${steps.value.length} 步；核心要求承接 ${reqCov?.covered ?? 0}/${reqCov?.total ?? 0}` +
      (reqCov?.stale ? '（旧解析结果已失效，请重新提交作业）' : '') +
      `；知识出处覆盖 ${coverage.value?.covered ?? 0}/${coverage.value?.total ?? 0}` +
      (webRefSteps ? `；其中联网参考步骤 ${webRefSteps} 个` : '')
  } catch (err) {
    planError.value = describeError(err)
    planWarnings.value = []
  } finally {
    planLoading.value = false
  }
}

// ---- 级别 / 指导 / 留痕 ----
const level = ref('L1')
const levelLoading = ref(false)
const levelError = ref('')
const levelNote = ref('')
const levelLogs = ref([])
const guideData = ref(null)
const guideError = ref('')
const guideLoading = ref(false)
const guideStepSeq = ref(null)

async function loadLevelLogs() {
  if (!currentId.value) return
  try {
    const data = await get(`${GUIDE_API}/assignments/${currentId.value}/levels`)
    levelLogs.value = data.logs || []
  } catch {
    levelLogs.value = []
  }
}

async function setLevel(next) {
  if (!currentId.value) return
  levelLoading.value = true
  levelError.value = ''
  levelNote.value = ''
  try {
    const data = await post(`${GUIDE_API}/assignments/${currentId.value}/level`, {
      level: next,
      reason: '界面切换',
    })
    level.value = data.level
    if (current.value) current.value.assist_level = data.level
    levelNote.value = data.logged
      ? `级别已从 ${data.from_level} 切换为 ${data.level}（已留痕）`
      : `当前级别已是 ${data.level}，未产生变更记录`
    await loadLevelLogs()
    await loadAssignments()
    await fetchGuide()
  } catch (err) {
    levelError.value = describeError(err)
  } finally {
    levelLoading.value = false
  }
}

async function fetchGuide() {
  if (!currentId.value) return
  guideLoading.value = true
  guideError.value = ''
  try {
    const payload = { level: level.value }
    if (guideStepSeq.value !== null && guideStepSeq.value !== undefined && guideStepSeq.value !== '') {
      payload.step_seq = guideStepSeq.value
    }
    guideData.value = await post(`${GUIDE_API}/assignments/${currentId.value}/guide`, payload)
  } catch (err) {
    guideError.value = describeError(err)
    guideData.value = null
  } finally {
    guideLoading.value = false
  }
}

// ---- 草稿检查 ----
const draftStepSeq = ref(null)
const draftBody = ref('')
const draftLoading = ref(false)
const draftError = ref('')
const draftResult = ref(null)

async function submitDraft() {
  if (!currentId.value) return
  draftError.value = ''
  draftResult.value = null
  const seq = draftStepSeq.value
  if (seq === null || seq === undefined || seq === '') {
    draftError.value = '请先拆解步骤并选择一个步骤'
    return
  }
  if (!draftBody.value.trim()) {
    draftError.value = '请先写下草稿内容'
    return
  }
  draftLoading.value = true
  try {
    draftResult.value = await post(
      `${ENTRY_API}/assignments/${currentId.value}/steps/${seq}/draft`,
      { body: draftBody.value },
    )
  } catch (err) {
    draftError.value = describeError(err)
  } finally {
    draftLoading.value = false
  }
}

function refreshAll() {
  loadSettings()
  loadAssignments()
  if (currentId.value) {
    selectAssignment(currentId.value)
  }
}

watch(() => [route.query.assignment, route.query.step], async ([assignment, step]) => {
  if (typeof assignment !== 'string' || !/^[a-z0-9]+$/i.test(assignment)) return
  await selectAssignment(assignment)
  if (currentId.value !== assignment || !steps.value.some(item => String(item.seq) === step)) return
  expanded.value = { ...expanded.value, [step]: true }
  draftStepSeq.value = Number(step)
}, { immediate: true })

onMounted(() => {
  loadSettings()
  loadAssignments()
})
</script>

<template>
  <div class="tutor-page">
    <section class="card">
      <div class="card-head">
        <h2 class="section-title">作业辅导</h2>
        <span class="tag">组 tutor · 入口 tutor.entry</span>
        <button class="btn btn-sm" @click="refreshAll">刷新</button>
      </div>
      <p class="muted small">
        提交作业要求 → 拆解步骤并关联知识点 → 按级别获取指导 → 草稿检查（只查不改）。
        知识点找不到时显示「知识库暂无覆盖」，不编造出处；可在选中作业后按作业开启联网搜索与知识库扩充；
        级别语义以后端返回为准。
      </p>
      <p v-if="listError" class="alert">{{ listError }}</p>
    </section>

    <div class="grid">
      <!-- 提交 -->
      <section class="card">
        <h2>提交作业要求</h2>
        <div class="row radios">
          <label class="radio">
            <input v-model="rawKind" type="radio" value="text" /> 粘贴文本
          </label>
          <label class="radio">
            <input v-model="rawKind" type="radio" value="doc" /> 上传文档
          </label>
          <label class="radio">
            <input v-model="rawKind" type="radio" value="image" /> 上传截图
          </label>
        </div>
        <p v-if="rawKind === 'image' && !multimodalConfigured" class="alert warn">
          未配置截图解析多模态模型（tutor.multimodal_model），请改粘贴文字，或先在设置页配置模型。
        </p>
        <textarea
          v-model="rawInput"
          class="textarea"
          rows="5"
          :placeholder="
            rawKind === 'text'
              ? '粘贴作业要求，如：1. 解释牛顿第二定律 2. 计算滑块加速度。要求：字数不超过500字'
              : '可选：补充说明（如作业标题）'
          "
        ></textarea>
        <div v-if="rawKind !== 'text'" class="row">
          <input ref="fileInput" type="file" :accept="fileAccept" @change="onFileChange" />
          <span class="muted small">{{ selectedFile ? selectedFile.name : '尚未选择文件' }}</span>
        </div>
        <p v-if="rawKind === 'doc'" class="muted small">
          支持 txt / md / markdown 等纯文本类文档（UTF-8 或 GBK），不支持 PDF/DOCX。
        </p>
        <div class="row">
          <button class="btn btn-primary" :disabled="submitLoading" @click="submitAssignment">
            {{ submitLoading ? '提交解析中…' : '提交并解析' }}
          </button>
        </div>
        <p v-if="submitError" class="alert">{{ submitError }}</p>
        <p v-if="submitNote" class="alert ok">{{ submitNote }}</p>
      </section>

      <!-- 作业列表 -->
      <section class="card">
        <div class="card-head">
          <h2>作业列表</h2>
          <span class="muted small">共 {{ assignments.length }} 条</span>
          <button class="btn btn-sm" :disabled="listLoading" @click="loadAssignments">刷新列表</button>
        </div>
        <p v-if="!assignments.length && !listLoading" class="empty">
          暂无作业。提交作业要求后出现在这里。
        </p>
        <ul v-if="assignments.length" class="assignment-list">
          <li
            v-for="a in assignments"
            :key="a.id"
            class="assignment-item"
            :class="{ selected: currentId === a.id }"
            @click="selectAssignment(a)"
          >
            <div class="item-head">
              <strong class="item-title">{{ a.title || '(无标题)' }}</strong>
              <span class="tag">{{ a.assist_level }}</span>
            </div>
            <div class="muted small">{{ a.raw_kind }} · {{ a.created_at }} · {{ a.id }}</div>
          </li>
        </ul>
        <p v-if="currentError" class="alert">{{ currentError }}</p>
      </section>
    </div>

    <template v-if="current">
      <!-- 步骤清单 + 覆盖自检 -->
      <section class="card">
        <div class="card-head">
          <h2>步骤清单 · {{ current.title || current.id }}</h2>
          <span class="tag">当前级别 {{ level }}</span>
          <button class="btn btn-primary btn-sm" :disabled="planLoading" @click="runPlan">
            {{ planLoading ? '拆解中…' : '拆解步骤' }}
          </button>
        </div>
        <div class="option-box">
          <p class="muted small">空命中处理（仅对当前作业生效，按作业保存）</p>
          <div class="row option-row">
            <label class="switch-label">
              <input
                type="checkbox"
                :checked="webSearchEnabled"
                :disabled="optionsLoading"
                @change="handleWebSearchChange"
              />
              联网搜索
            </label>
            <label class="switch-label" :class="{ disabled: !webSearchEnabled }">
              <input
                type="checkbox"
                :checked="kbExpandEnabled"
                :disabled="optionsLoading || !webSearchEnabled"
                @change="handleKbExpandChange"
              />
              知识库扩充
            </label>
            <span class="muted small">
              联网搜索：空命中时获取联网参考；知识库扩充：将联网结果按来源标注写入知识库（需先开启联网搜索）
            </span>
          </div>
          <p v-if="optionsError" class="alert">{{ optionsError }}</p>
        </div>
        <div class="parsed">
          <p class="muted small">作业要求</p>
          <ul class="req-list">
            <li v-for="(item, idx) in current.parsed?.items || []" :key="'i' + idx">{{ item }}</li>
          </ul>
          <template v-if="(current.parsed?.constraints || []).length">
            <p class="muted small">约束</p>
            <ul class="req-list constraints">
              <li v-for="(c, idx) in current.parsed.constraints" :key="'c' + idx">{{ c }}</li>
            </ul>
          </template>
          <details v-if="(current.parsed?.reference || []).length" class="reference-box">
            <summary class="muted small">
              题目背景／规则参考 {{ current.parsed.reference.length }} 条（不参与步骤拆解）
            </summary>
            <ul class="req-list constraints">
              <li v-for="(r, idx) in current.parsed.reference" :key="'r' + idx">{{ r }}</li>
            </ul>
          </details>
        </div>
        <p v-if="planError" class="alert">{{ planError }}</p>
        <p v-if="planNote" class="alert ok">{{ planNote }}</p>
        <div v-if="planWarnings && planWarnings.length" class="warn-list">
          <p v-for="(w, idx) in planWarnings" :key="'w' + idx" class="alert warn">{{ w }}</p>
        </div>
        <p v-if="stepsError" class="alert">{{ stepsError }}</p>
        <div v-if="coverage" class="coverage">
          <span
            v-if="requirementCoverage"
            class="badge"
            :class="requirementCoverage.complete ? 'ok' : 'warn'"
          >
            核心要求承接：{{ requirementCoverage.covered }}/{{ requirementCoverage.total }}
          </span>
          <span
            v-if="requirementCoverage && !requirementCoverage.complete"
            class="muted small"
          >
            {{ requirementCoverage.stale ? '旧版计划已失效，请重新拆解步骤' :
              `尚未承接的要求：${(requirementCoverage.missing || []).join('、') || '无'}` +
              ((requirementCoverage.unexpected_steps || []).length
                ? `；另有 ${requirementCoverage.unexpected_steps.length} 个无效／过期步骤（请重新拆解）`
                : '') + '（不会计为完整计划）' }}
          </span>
          <span class="badge" :class="coverage.missing && coverage.missing.length ? 'warn' : 'ok'">
            知识出处覆盖：{{ coverage.covered }}/{{ coverage.total }}
          </span>
          <span v-if="coverage.missing && coverage.missing.length" class="muted small">
            暂无知识出处的步骤：{{ coverage.missing.join('、') }}（不表示作业要求未承接）
          </span>
          <span v-else class="muted small">全部步骤已关联知识库／联网出处</span>
        </div>
        <p v-if="!steps.length && !stepsError" class="empty">
          尚未拆解步骤。点击「拆解步骤」生成步骤清单并关联知识库知识点。
        </p>
        <ul v-if="steps.length" class="step-list">
          <li v-for="step in steps" :key="step.seq" class="step">
            <div class="step-head" @click="toggleStep(step.seq)">
              <span class="step-seq">{{ step.seq }}</span>
              <span class="step-action">{{ step.action }}</span>
              <span class="badge" :class="stepBadge(step).cls">{{ stepBadge(step).text }}</span>
              <span class="muted small toggle">{{ expanded[step.seq] ? '收起 ▾' : '展开 ▸' }}</span>
            </div>
            <div v-if="expanded[step.seq]" class="step-body">
              <p><span class="muted small">产出物：</span>{{ step.deliverable || '—' }}</p>
              <div v-if="step.knowledge_points && step.knowledge_points.length">
                <p class="muted small">关联知识点与出处</p>
                <ul class="kp-list">
                  <li
                    v-for="(kp, idx) in step.knowledge_points"
                    :key="step.seq + '-' + idx"
                  >
                    <template v-if="kpUrl(kp)">
                      <span class="tag">联网搜索</span>
                      <a
                        class="source-link"
                        :href="kpUrl(kp)"
                        target="_blank"
                        rel="noopener noreferrer"
                      >{{ kpUrl(kp) }}</a>
                    </template>
                    <template v-else>
                      <span v-if="kpSourceLabel(kp)" class="tag">{{ kpSourceLabel(kp) }}</span>
                      <code class="mono">{{ kp.provenance }}</code>
                    </template>
                    <span class="muted small">
                      条目 {{ kp.item_id }} · 相关度 {{ Number(kp.score || 0).toFixed(3) }}
                    </span>
                  </li>
                </ul>
              </div>
              <p v-else-if="!(step.web_sources && step.web_sources.length)" class="muted small">
                知识库暂无覆盖：本步骤未能关联到知识点出处，不编造来源。
              </p>
              <div v-if="step.web_sources && step.web_sources.length" class="web-sources">
                <p class="muted small">联网搜索参考</p>
                <ul class="kp-list">
                  <li
                    v-for="(ws, idx) in step.web_sources"
                    :key="step.seq + '-w' + idx"
                    class="web-source"
                  >
                    <div class="web-line">
                      <a
                        class="source-link"
                        :href="ws.url"
                        target="_blank"
                        rel="noopener noreferrer"
                      >{{ ws.title || ws.url }}</a>
                      <span class="badge" :class="ws.status === 'failed' ? 'warn' : 'ok'">
                        {{ webSourceStatusLabel(ws) }}
                      </span>
                    </div>
                    <div class="muted small url-line">{{ ws.url }}</div>
                    <div v-if="ws.summary || ws.snippet" class="muted small">
                      {{ ws.summary || ws.snippet }}
                    </div>
                    <div v-if="ws.error" class="alert warn">{{ ws.error }}</div>
                  </li>
                </ul>
              </div>
            </div>
          </li>
        </ul>
      </section>

      <div class="grid">
        <!-- 级别与指导 -->
        <section class="card">
          <h2>分级指导</h2>
          <div class="row">
            <span class="muted small">帮助级别</span>
            <button
              v-for="lv in LEVEL_CHOICES"
              :key="lv"
              class="btn btn-sm"
              :class="{ 'btn-primary': lv === level }"
              :disabled="levelLoading"
              @click="setLevel(lv)"
            >
              {{ lv }}
            </button>
          </div>
          <p v-if="levelError" class="alert">{{ levelError }}</p>
          <p v-if="levelNote" class="alert ok">{{ levelNote }}</p>
          <div class="row">
            <select v-model="guideStepSeq" class="input select">
              <option :value="null">全部步骤</option>
              <option v-for="s in steps" :key="'g' + s.seq" :value="s.seq">步骤 {{ s.seq }}</option>
            </select>
            <button class="btn" :disabled="guideLoading" @click="fetchGuide">
              {{ guideLoading ? '生成中…' : '获取指导' }}
            </button>
          </div>
          <p v-if="guideError" class="alert">{{ guideError }}</p>
          <div v-if="guideData" class="guide-box">
            <div class="row">
              <span class="tag">{{ guideData.level }}</span>
              <span v-if="guideData.submittable === false" class="badge warn">不可提交</span>
            </div>
            <p v-if="guideData.submittable === false" class="alert warn">
              以上内容为模型生成，不可提交；请独立完成作业。
            </p>
            <pre class="guide-content">{{ guideData.content }}</pre>
            <p class="muted small">当前级别可用（后端返回）</p>
            <div class="chip-row">
              <span v-for="x in guideData.allowed || []" :key="'a' + x" class="chip">{{ x }}</span>
            </div>
            <p class="muted small">当前级别禁用（后端返回）</p>
            <div class="chip-row">
              <span v-for="x in guideData.forbidden || []" :key="'f' + x" class="chip chip-forbidden">
                {{ x }}
              </span>
            </div>
          </div>

          <div class="logs">
            <p class="muted small">级别变更留痕</p>
            <ul v-if="levelLogs.length" class="log-list">
              <li v-for="(log, idx) in levelLogs" :key="'l' + idx">
                <span class="tag">{{ log.from_level }} → {{ log.to_level }}</span>
                <span class="muted small">
                  {{ log.changed_at }}<template v-if="log.reason"> · {{ log.reason }}</template>
                </span>
              </li>
            </ul>
            <p v-else class="muted small">尚无级别变更记录</p>
          </div>
        </section>

        <!-- 草稿检查 -->
        <section class="card">
          <h2>草稿检查</h2>
          <p class="muted small">
            只给问题清单与追问，不改写草稿；草稿记录只追加不修改。提交是否可用由后端按当前级别判定。
          </p>
          <div class="row">
            <select v-model="draftStepSeq" class="input select">
              <option :value="null" disabled>选择步骤</option>
              <option v-for="s in steps" :key="'d' + s.seq" :value="s.seq">
                步骤 {{ s.seq }}：{{ shortText(s.action, 24) }}
              </option>
            </select>
          </div>
          <textarea
            v-model="draftBody"
            class="textarea"
            rows="6"
            placeholder="在这里写下你本步骤的草稿…"
          ></textarea>
          <div class="row">
            <button class="btn btn-primary" :disabled="draftLoading" @click="submitDraft">
              {{ draftLoading ? '检查中…' : '提交草稿检查' }}
            </button>
            <span class="muted small">不会生成或替换你的草稿</span>
          </div>
          <p v-if="draftError" class="alert">{{ draftError }}</p>
          <div v-if="draftResult" class="draft-result">
            <div>
              <p class="muted small">问题（problems）</p>
              <ul v-if="draftResult.problems && draftResult.problems.length" class="result-list">
                <li v-for="(p, idx) in draftResult.problems" :key="'p' + idx">{{ p }}</li>
              </ul>
              <p v-else class="muted small">暂无问题</p>
            </div>
            <div>
              <p class="muted small">追问（questions）</p>
              <ul v-if="draftResult.questions && draftResult.questions.length" class="result-list">
                <li v-for="(q, idx) in draftResult.questions" :key="'q' + idx">{{ q }}</li>
              </ul>
              <p v-else class="muted small">暂无追问</p>
            </div>
          </div>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.tutor-page { display: flex; flex-direction: column; gap: 14px; max-width: 1180px; }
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
p { font-size: 13px; line-height: 1.75; margin: 0 0 8px; }
.row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
.radios { gap: 14px; }
.radio { display: inline-flex; align-items: center; gap: 4px; font-size: 13px; cursor: pointer; }
.tag { font-size: 11px; padding: 1px 8px; border-radius: 6px; background: #eef2ff; color: #4338ca; }
.badge.ok { background: var(--c-success-soft); color: var(--c-success); }
.badge.warn { background: var(--c-warn-soft); color: var(--c-warn); }
.input, .textarea {
  width: 100%; padding: 8px 10px;
  border: 1px solid var(--c-border-strong); border-radius: var(--radius-sm);
  font-size: 13px; font-family: inherit; background: var(--c-surface); color: var(--c-text);
}
.textarea { resize: vertical; line-height: 1.65; margin-bottom: 8px; }
.input:focus, .textarea:focus { outline: 2px solid var(--c-primary-soft); border-color: var(--c-primary); }
.select { flex: 0 0 auto; width: auto; min-width: 150px; }
.empty {
  padding: 12px 14px; border-radius: 8px; background: var(--c-warn-soft);
  color: var(--c-warn); font-size: 12.5px;
}
.alert {
  margin: 0 0 8px; padding: 9px 12px; border-radius: 8px;
  background: var(--c-danger-soft); color: var(--c-danger); font-size: 12.5px;
}
.alert.warn { background: var(--c-warn-soft); color: var(--c-warn); font-weight: 600; }
.alert.ok { background: var(--c-success-soft); color: var(--c-success); }
.assignment-list, .step-list, .req-list, .kp-list, .log-list, .result-list {
  list-style: none; margin: 0; padding: 0;
}
.assignment-list { display: flex; flex-direction: column; gap: 8px; max-height: 320px; overflow-y: auto; }
.assignment-item {
  padding: 9px 11px; border: 1px solid var(--c-border); border-radius: 8px;
  background: #fafbfc; cursor: pointer;
}
.assignment-item:hover { border-color: var(--c-primary); }
.assignment-item.selected { border-color: var(--c-primary); background: var(--c-primary-soft); }
.item-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.item-title { font-size: 13px; word-break: break-word; }
.option-box {
  padding: 9px 11px; border: 1px dashed var(--c-border-strong); border-radius: 8px;
  margin-bottom: 10px; background: var(--c-surface-2);
}
.option-row { align-items: flex-start; margin-bottom: 4px; }
.switch-label {
  display: inline-flex; align-items: center; gap: 5px; font-size: 13px;
  cursor: pointer; font-weight: 600;
}
.switch-label.disabled { opacity: 0.55; cursor: not-allowed; }
.warn-list { margin-bottom: 6px; }
.parsed { margin-bottom: 10px; }
.reference-box { margin: 4px 0 8px; }
.reference-box summary { cursor: pointer; }
.req-list { margin: 0 0 8px; padding-left: 18px; list-style: disc; font-size: 13px; line-height: 1.7; }
.req-list.constraints { color: var(--c-text-2); }
.coverage { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.step-list { display: flex; flex-direction: column; gap: 8px; }
.step { border: 1px solid var(--c-border); border-radius: 8px; background: #fafbfc; }
.step-head {
  display: flex; align-items: center; gap: 8px; padding: 9px 11px; cursor: pointer; flex-wrap: wrap;
}
.step-seq {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 22px; height: 22px; border-radius: 999px;
  background: var(--c-primary); color: #fff; font-size: 12px; font-weight: 650;
}
.step-action { flex: 1; min-width: 160px; font-size: 13px; word-break: break-word; }
.toggle { margin-left: auto; }
.step-body { padding: 4px 12px 10px; border-top: 1px dashed var(--c-border); }
.kp-list li { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
.kp-list li.web-source {
  display: flex; flex-direction: column; align-items: stretch; gap: 3px;
  border-top: 1px dashed var(--c-border); padding-top: 6px;
}
.web-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.source-link { color: var(--c-primary); word-break: break-all; text-decoration: underline; }
.url-line { word-break: break-all; }
.web-sources { margin-top: 8px; }
.guide-box {
  padding: 10px 12px; border: 1px solid var(--c-border); border-radius: 8px; background: #fafbfc;
  margin-bottom: 10px;
}
.guide-content {
  white-space: pre-wrap; word-break: break-word; font-family: inherit;
  font-size: 13px; line-height: 1.7; margin: 8px 0;
}
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
.chip.danger, .chip-forbidden { background: var(--c-danger-soft); color: var(--c-danger); border-color: transparent; }
.logs { margin-top: 8px; }
.log-list { display: flex; flex-direction: column; gap: 5px; }
.log-list li { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.draft-result { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }
.result-list { display: flex; flex-direction: column; gap: 4px; font-size: 13px; line-height: 1.65; }
.result-list li { padding-left: 14px; position: relative; }
.result-list li::before { content: '•'; position: absolute; left: 2px; color: var(--c-primary); }
@media (max-width: 760px) {
  .grid { grid-template-columns: 1fr; }
}
</style>
