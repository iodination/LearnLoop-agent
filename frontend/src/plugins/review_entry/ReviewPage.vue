<script setup>
import { onMounted, ref } from 'vue'
import { describeError, get, post } from '../../api/request'

const root = '/plugins/review'
const due = ref([])
const history = ref([])
const offset = ref(0)
const total = ref(0)
const pageSize = 20
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const note = ref('')
const weakpoints = ref([])
const weakReason = ref('')
const weakLoading = ref(false)
const query = ref('')
const hits = ref([])
const searching = ref(false)
const searchError = ref('')
const searched = ref(false)

async function refresh(start = offset.value) {
  if (loading.value) return
  loading.value = true
  try {
    const [page, recent] = await Promise.all([
      get(root + '/items', { query: { limit: pageSize, offset: start } }),
      get(root + '/items', { query: { view: 'history', limit: 10 } }),
    ])
    due.value = page.items
    history.value = recent.items
    total.value = page.total
    offset.value = start
  } catch (err) {
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

async function loadWeakpoints() {
  if (weakLoading.value) return
  weakLoading.value = true
  weakReason.value = ''
  try {
    const result = await get(root + '/weakpoints')
    weakpoints.value = result.items
    if (!result.available) weakReason.value = result.reason
  } catch (err) {
    weakpoints.value = []
    weakReason.value = describeError(err)
  } finally {
    weakLoading.value = false
  }
}

async function search(topic = query.value) {
  if (!topic.trim() || searching.value) return
  query.value = topic
  searching.value = true
  searchError.value = ''
  hits.value = []
  searched.value = false
  try {
    const data = await post('/plugins/kb.entry/search', { query: topic, top_k: 5 })
    hits.value = data.hits
    searched.value = true
  } catch (err) {
    searchError.value = describeError(err)
  } finally {
    searching.value = false
  }
}

async function save(path, body, message) {
  if (busy.value || loading.value) return
  busy.value = true
  error.value = ''
  note.value = ''
  try {
    const result = await post(root + path, body)
    note.value = message(result)
    await refresh(0)
  } catch (err) {
    error.value = describeError(err)
  } finally {
    busy.value = false
  }
}

function mark(row, remembered) {
  save('/items/' + encodeURIComponent(row.id) + '/mark', { remembered },
    result => '下次复习时间 ' + date(result.due_at))
}

function add(hit) {
  save('/items', { item_id: hit.item_id }, () => '已加入复习')
}

function date(value) {
  return value ? new Date(value).toLocaleString() : '—'
}

function sourceLink(item) {
  const match = /^([a-z0-9]+)(?:#step=(\d+))?$/i.exec(item.ref)
  return match && { path: '/tutor', query: { assignment: match[1], step: match[2] } }
}

onMounted(() => {
  refresh()
  loadWeakpoints()
})
</script>

<template>
  <div class="review">
    <p v-if="error" class="feedback error" role="alert">{{ error }}</p>
    <p v-if="note" class="feedback" role="status">{{ note }}</p>
    <section class="card">
      <header>
        <h2>今日待复习</h2>
        <button class="btn btn-sm" :disabled="loading || busy" @click="error = ''; refresh(0)">刷新</button>
      </header>
      <p v-if="loading">正在读取复习项…</p>
      <p v-else-if="!due.length">暂无待复习条目。可以从下方搜索并加入知识条目。</p>
      <article v-for="row in due" :key="row.id" class="review-item">
        <details>
          <summary>{{ row.item ? '查看条目与出处' : '知识条目已不可用' }}</summary>
          <p class="excerpt">{{ row.item?.text || row.item_id }}</p>
          <code v-if="row.item">{{ row.item.provenance }}</code>
        </details>
        <div class="row actions">
          <button class="btn btn-primary" :disabled="busy || loading" @click="mark(row, true)">记住</button>
          <button class="btn" :disabled="busy || loading" @click="mark(row, false)">忘记</button>
        </div>
      </article>
      <div v-if="total > pageSize || offset > 0" class="row">
        <button class="btn btn-sm" :disabled="busy || loading || offset === 0"
                @click="refresh(Math.max(0, offset - pageSize))">上一页</button>
        <button class="btn btn-sm" :disabled="busy || loading || offset + pageSize >= total"
                @click="refresh(offset + pageSize)">下一页</button>
      </div>
    </section>

    <section class="card">
      <header>
        <h2>薄弱点</h2>
        <button class="btn btn-sm" :disabled="weakLoading" @click="loadWeakpoints">刷新</button>
      </header>
      <p v-if="weakLoading">正在读取薄弱点…</p>
      <p v-else-if="weakReason" class="feedback" role="status">{{ weakReason }}</p>
      <p v-else-if="!weakpoints.length">暂无来自作业辅导的薄弱点。</p>
      <article v-for="item in weakpoints" :key="JSON.stringify([item.topic, item.source, item.ref])" class="review-item">
        <strong>{{ item.topic }}</strong>
        <p>严重度 {{ item.severity }} · {{ date(item.updated_at) }}</p>
        <code v-if="item.ref">{{ item.ref }}</code>
        <div class="row actions">
          <RouterLink v-if="sourceLink(item)" :to="sourceLink(item)">查看来源作业</RouterLink>
          <button class="btn btn-sm" :disabled="searching" @click="search(item.topic)">查找相关条目</button>
        </div>
      </article>
    </section>

    <section class="card">
      <h2>从知识库加入复习</h2>
      <form class="row" @submit.prevent="search()">
        <input v-model="query" class="input" aria-label="知识点" placeholder="输入知识点或关键词">
        <button class="btn btn-primary" :disabled="searching || !query.trim()">检索</button>
      </form>
      <p v-if="searchError" class="error" role="alert">{{ searchError }}</p>
      <p v-else-if="searching">正在检索…</p>
      <p v-else-if="searched && !hits.length">没有找到相关条目。</p>
      <article v-for="hit in hits" :key="hit.item_id" class="review-item">
        <p class="excerpt">{{ hit.text }}</p>
        <code>{{ hit.provenance }}</code>
        <button class="btn btn-sm actions" :disabled="busy || loading" @click="add(hit)">加入复习</button>
      </article>
    </section>

    <section class="card">
      <h2>复习记录</h2>
      <p v-if="!history.length">暂无复习记录。</p>
      <article v-for="row in history" :key="row.id" class="review-item">
        <strong>{{ row.remembered ? '记住' : '忘记' }}</strong>
        <p class="excerpt">{{ row.item?.text || '知识条目已不可用' }}</p>
        <p>{{ date(row.last_reviewed_at) }} · 下次复习 {{ date(row.due_at) }}</p>
      </article>
    </section>
  </div>
</template>

<style scoped>
.review { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; max-width: 1200px; }
.card { background: var(--c-surface); border: 1px solid var(--c-border); border-radius: var(--radius); padding: 18px; min-width: 0; }
header, .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
header { justify-content: space-between; }
h2 { margin: 0 0 10px; font-size: 16px; }
p { margin: 8px 0; }
.input { flex: 1; min-width: 10rem; padding: 8px; }
.review-item { border-top: 1px solid var(--c-border); padding-block: 12px; overflow-wrap: anywhere; }
.excerpt { white-space: pre-wrap; max-height: 14rem; overflow: auto; }
.actions { margin-top: 8px; }
code { display: block; color: var(--c-muted); }
.feedback { grid-column: 1 / -1; padding: 8px; }
.error { color: #a62922; }
@media (max-width: 900px) { .review { grid-template-columns: minmax(0, 1fr); } }
</style>
