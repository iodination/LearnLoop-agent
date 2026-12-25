<script setup>
import { computed, onMounted, ref } from 'vue'

import { getPlugins } from '../api/platform'
import { describeError } from '../api/request'
import { checkSettings, getSettings, saveSettings } from '../api/settings'
import { health } from '../api/system'
import PluginPanelHost from '../components/PluginPanelHost.vue'

/**
 * 设置页：分为两个互斥视图。
 *
 *   1) 设置项   —— 可编辑的配置。字段、分组、控件类型、校验规则全部由后端给出
 *                  （core.registry.settings 合并平台组与插件声明），本文件不含任何具体配置项名。
 *   2) 已安装插件 —— 只读清单。回答"装了哪些插件、哪些组、谁提供界面、谁失败了为什么"。
 *
 * 两者是不同性质的东西：前者有写入语义与逐项校验，后者是状态快照。
 * 放在同一页但分成两块，避免"配置"与"清单"混在一起导致误操作。
 */
const TAB_SETTINGS = 'settings'
const TAB_PLUGINS = 'plugins'

const activeTab = ref(TAB_SETTINGS)
const tabs = [
  { key: TAB_SETTINGS, label: '设置项', note: '可编辑的配置' },
  { key: TAB_PLUGINS, label: '已安装插件', note: '只读清单' },
]

const snapshot = ref(null)
const draft = ref({})
const initial = ref({})
const saving = ref(false)
const checking = ref(false)
const report = ref(null)
const message = ref('')
const problems = ref([])
const error = ref('')
const healthInfo = ref(null)
const pluginReport = ref(null)

const groups = computed(() => snapshot.value?.groups || [])
const fields = computed(() => snapshot.value?.fields || [])
const secrets = computed(() => snapshot.value?.secrets || {})
const paths = computed(() => snapshot.value?.paths || {})

const pluginList = computed(() => pluginReport.value?.plugins || [])
const pluginGroups = computed(() => pluginReport.value?.groups || [])

const GROUP_TONE = { enabled: 'ok', degraded: 'danger', partial: 'warn' }

const problemByKey = computed(() => {
  const map = {}
  for (const item of problems.value) map[item.key] = item.message
  return map
})

const dirty = computed(() => {
  const patch = {}
  for (const key of Object.keys(draft.value)) {
    if (JSON.stringify(draft.value[key]) !== JSON.stringify(initial.value[key])) {
      patch[key] = draft.value[key]
    }
  }
  return patch
})
const dirtyCount = computed(() => Object.keys(dirty.value).length)

function fieldsOf(groupKey) {
  return fields.value.filter((field) => field.group === groupKey)
}

function applySnapshot(data) {
  snapshot.value = data
  initial.value = { ...data.values }
  draft.value = { ...data.values }
}

async function load() {
  error.value = ''
  try {
    const [settingsData, healthData, pluginData] = await Promise.all([
      getSettings(),
      health().catch(() => null),
      getPlugins().catch(() => null),
    ])
    applySnapshot(settingsData)
    healthInfo.value = healthData
    pluginReport.value = pluginData
  } catch (err) {
    error.value = describeError(err)
  }
}

async function save() {
  if (!dirtyCount.value) {
    message.value = '没有需要保存的修改'
    return
  }
  saving.value = true
  error.value = ''
  problems.value = []
  message.value = ''
  try {
    const data = await saveSettings(dirty.value)
    applySnapshot(data)
    message.value = `已保存 ${dirtyCount.value} 项`
    if (data.notes?.length) message.value += ` · ${data.notes.join(' · ')}`
  } catch (err) {
    error.value = describeError(err)
    problems.value = err.payload?.details || []
  } finally {
    saving.value = false
  }
}

async function verify() {
  checking.value = true
  error.value = ''
  report.value = null
  try {
    report.value = await checkSettings()
  } catch (err) {
    error.value = describeError(err)
  } finally {
    checking.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="page">
    <p v-if="error" class="alert danger">{{ error }}</p>
    <p v-if="message" class="alert ok">{{ message }}</p>

    <nav class="tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        class="tab"
        :class="{ active: activeTab === tab.key }"
        type="button"
        @click="activeTab = tab.key"
      >
        <span class="tab-label">{{ tab.label }}</span>
        <span class="tab-note">{{ tab.note }}</span>
      </button>
    </nav>

    <!-- ================= 第一部分：设置项（可编辑） ================= -->
    <div v-show="activeTab === TAB_SETTINGS" class="tab-panel">
      <section class="card meta-card">
        <div class="meta-item">
          <span class="label">后端状态</span>
          <strong :data-tone="healthInfo?.status === 'ok' ? 'ok' : 'warn'">
            {{ healthInfo?.status || '未知' }}
          </strong>
        </div>
        <div class="meta-item">
          <span class="label">配置文件</span>
          <code class="small">{{ snapshot?.files?.settings || '—' }}</code>
        </div>
        <div class="meta-item">
          <span class="label">数据库</span>
          <code class="small">{{ paths.database || '—' }}</code>
        </div>
        <div class="meta-item">
          <span class="label">模型密钥</span>
          <strong :data-tone="secrets.llm_api_key ? 'ok' : 'warn'">
            {{ secrets.llm_api_key ? '已配置' : '未配置' }}
          </strong>
        </div>
      </section>

      <!-- 分组由后端给出：平台组 + 各插件声明的组 -->
      <section v-for="group in groups" :key="group.key" class="card">
        <div class="card-head">
          <h2 class="section-title">{{ group.label }}</h2>
          <span v-if="group.owner" class="tag">{{ group.owner }}</span>
          <span v-if="group.note" class="muted hint">{{ group.note }}</span>
        </div>

        <div class="fields">
          <div v-for="field in fieldsOf(group.key)" :key="field.key" class="field">
            <label class="field-label">
              <span>{{ field.label }}</span>
              <code class="key">{{ field.key }}</code>
            </label>

            <select
              v-if="field.choices && field.choices.length"
              v-model="draft[field.key]"
              class="input"
            >
              <option v-if="field.allow_empty" value="">
                {{ field.empty_choice_label || '未选择（留空）' }}
              </option>
              <option
                v-if="draft[field.key] && !field.choices.includes(draft[field.key])"
                :value="draft[field.key]"
              >
                {{ draft[field.key] }}（当前已保存，未在本机可用列表中）
              </option>
              <option v-for="choice in field.choices" :key="choice" :value="choice">{{ choice }}</option>
            </select>

            <label v-else-if="field.type === 'bool'" class="switch">
              <input v-model="draft[field.key]" type="checkbox" />
              <span>{{ draft[field.key] ? '开启' : '关闭' }}</span>
            </label>

            <input
              v-else-if="field.type === 'int' || field.type === 'float'"
              v-model.number="draft[field.key]"
              class="input"
              type="number"
              :step="field.type === 'float' ? '0.01' : '1'"
              :min="field.min ?? undefined"
              :max="field.max ?? undefined"
            />

            <input v-else v-model="draft[field.key]" class="input" type="text" />

            <p v-if="problemByKey[field.key]" class="problem">{{ problemByKey[field.key] }}</p>
            <p v-else-if="field.min !== null && field.max !== null" class="muted small range">
              取值范围 {{ field.min }} ~ {{ field.max }}
            </p>
            <p v-else-if="field.empty_choice_label" class="muted small range">
              仅列出本机已下载且含 model.bin 的本地模型；不会自动选择、下载或上传权重。
              <span v-if="!field.choices || !field.choices.length">
                当前未发现候选，可直接填写已下载到本机的外部模型目录。
              </span>
            </p>
          </div>
        </div>
      </section>

      <div class="actions">
        <button class="btn btn-primary" :disabled="saving || !dirtyCount" @click="save">
          {{ saving ? '保存中…' : `保存${dirtyCount ? `（${dirtyCount}）` : ''}` }}
        </button>
        <button class="btn btn-ghost" :disabled="checking" @click="verify">
          {{ checking ? '校验中…' : '连通性校验' }}
        </button>
        <button class="btn btn-ghost" @click="load">重新载入</button>
      </div>

      <section v-if="report" class="card">
        <div class="card-head">
          <h2 class="section-title">校验结果</h2>
          <span class="muted hint">耗时 {{ report.elapsed_ms }} ms</span>
        </div>
        <ul class="checks">
          <li v-for="(item, index) in report.items" :key="`${item.name}-${index}`">
            <span class="check-name">{{ item.name }}</span>
            <span class="badge" :data-tone="item.ok ? 'ok' : 'danger'">{{ item.ok ? '通过' : '失败' }}</span>
            <span v-if="item.owner" class="muted small owner">{{ item.owner }}</span>
            <p class="muted small">{{ item.detail }}</p>
          </li>
        </ul>
      </section>

      <!-- 字段表达不了的高级配置，插件可以给自己挂一个面板 -->
      <PluginPanelHost />
    </div>

    <!-- ================= 第二部分：已安装插件（只读清单） ================= -->
    <div v-show="activeTab === TAB_PLUGINS" class="tab-panel">
      <section class="card">
        <div class="card-head">
          <h2 class="section-title">已安装插件</h2>
          <span class="muted hint">
            共 {{ pluginList.length }} 个插件 / {{ pluginGroups.length }} 个组；每组至多一个侧栏入口
          </span>
          <button class="btn btn-ghost refresh" @click="load">刷新</button>
        </div>
        <p class="muted small">
          本区块为只读状态快照。可编辑的配置在「设置项」中；插件的启停通过
          <code>settings.json</code> 的 <code>plugins.disabled</code> 控制，重启生效。
        </p>
      </section>

      <section v-for="group in pluginGroups" :key="group.key" class="card group-card">
        <div class="card-head">
          <h2 class="section-title"><code>{{ group.key }}</code></h2>
          <span class="badge" :data-tone="GROUP_TONE[group.state] || 'muted'">{{ group.state }}</span>
          <span v-if="group.entry" class="tag">入口 {{ group.entry }}</span>
          <span v-else class="tag tag-muted">纯能力组（无界面入口）</span>
          <span class="muted hint">{{ group.count }} 个插件</span>
        </div>

        <table class="plugin-table">
          <thead>
            <tr>
              <th>插件</th>
              <th>版本</th>
              <th>归属</th>
              <th>状态</th>
              <th>界面</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="member in group.members" :key="member.id">
              <td>
                <strong>{{ member.title }}</strong>
                <div class="muted small">{{ member.id }}</div>
              </td>
              <td class="mono">{{ member.version }}</td>
              <td>{{ member.owner || '未署名' }}</td>
              <td>
                <span class="badge" :data-tone="member.state === 'enabled' ? 'ok' : 'danger'">
                  {{ member.state }}
                </span>
              </td>
              <td>{{ member.frontend_entry ? '入口' : '—' }}</td>
              <td class="small reason">
                <span v-if="member.reason" class="reason-text">{{ member.reason }}</span>
                <span v-else-if="member.requires && member.requires.length">
                  依赖 {{ member.requires.join('、') }}
                </span>
                <span v-else class="muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <p v-if="!pluginGroups.length" class="muted empty">尚未读取到插件清单。</p>
    </div>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 14px; max-width: 1000px; }

.tabs {
  display: flex;
  gap: 4px;
  border-bottom: 1px solid var(--c-border);
}
.tab {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 1px;
  padding: 8px 16px 9px;
  border: none;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--c-muted);
  cursor: pointer;
  transition: color 0.15s, border-color 0.15s;
}
.tab:hover { color: var(--c-text-2); }
.tab.active { color: var(--c-primary); border-bottom-color: var(--c-primary); }
.tab-label { font-size: 13.5px; font-weight: 600; }
.tab-note { font-size: 11px; }
.tab-panel { display: flex; flex-direction: column; gap: 14px; }

.card { background: var(--c-surface); border: 1px solid var(--c-border); border-radius: 12px; padding: 16px 18px; }
.card-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
.card-head .refresh { margin-left: auto; }
.section-title { margin: 0; font-size: 14px; font-weight: 650; }
.hint { font-size: 11.5px; }
.tag { font-size: 11px; padding: 1px 7px; border-radius: 6px; background: #eef2ff; color: #4338ca; }
.tag-muted { background: #f1f5f9; color: #64748b; }

.meta-card { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.meta-item { display: flex; flex-direction: column; gap: 3px; }
.meta-item .label { font-size: 11.5px; color: var(--c-muted); }
.meta-item strong[data-tone='ok'] { color: #15803d; }
.meta-item strong[data-tone='warn'] { color: #b45309; }
.meta-item code { word-break: break-all; }

.fields { display: flex; flex-direction: column; gap: 12px; }
.field { display: flex; flex-direction: column; gap: 5px; }
.field-label { display: flex; align-items: baseline; gap: 8px; font-size: 12.5px; }
.key { font-size: 11px; color: var(--c-muted); background: #f4f6fa; padding: 1px 6px; border-radius: 5px; }
.input {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--c-border);
  border-radius: 8px;
  font-size: 13px;
  background: #fff;
  color: inherit;
  font-family: inherit;
}
.switch { display: flex; align-items: center; gap: 8px; font-size: 12.5px; }
.problem { margin: 0; color: #b91c1c; font-size: 12px; }
.range { margin: 0; }
.small { font-size: 11.5px; }

.actions { display: flex; gap: 10px; }
.checks { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 10px; }
.checks li { display: grid; grid-template-columns: auto auto 1fr; align-items: center; gap: 8px; }
.checks li p { grid-column: 1 / -1; margin: 0; }
.check-name { font-size: 13px; }
.owner { color: #64748b; }

.plugin-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.plugin-table th,
.plugin-table td {
  text-align: left;
  padding: 6px 8px;
  border-bottom: 1px solid var(--c-border);
  vertical-align: top;
}
.plugin-table th { color: var(--c-muted); font-weight: 500; font-size: 11.5px; }
.reason { max-width: 320px; }
.reason-text { color: #b45309; }

.badge { font-size: 11px; padding: 1px 8px; border-radius: 999px; background: #f1f5f9; color: #475569; }
.badge[data-tone='ok'] { background: #dcfce7; color: #15803d; }
.badge[data-tone='danger'] { background: #fee2e2; color: #b91c1c; }
.badge[data-tone='warn'] { background: #fef3c7; color: #b45309; }

.alert { margin: 0; padding: 10px 14px; border-radius: 10px; font-size: 13px; }
.alert.danger { background: #fef2f2; color: #b91c1c; }
.alert.ok { background: #f0fdf4; color: #15803d; }

.empty { margin: 0; }

@media (max-width: 900px) {
  .meta-card { grid-template-columns: 1fr 1fr; }
}
</style>
