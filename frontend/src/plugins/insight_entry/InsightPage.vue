<script setup>
import { computed, onMounted, ref } from 'vue'
import { describeError, get } from '../../api/request'

const snapshot = ref(null)
const days = ref(null)
const limit = ref(200)
const loading = ref(false)
const error = ref('')
const number = new Intl.NumberFormat()
const percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 })
const stateNames = {
  QUEUED: '排队中',
  RUNNING: '运行中',
  WAITING_INPUT: '等待输入',
  SUCCEEDED: '已完成',
  PARTIAL: '部分完成',
  FAILED: '失败',
  ABORTED: '已中止',
}

const metrics = computed(() => {
  if (!snapshot.value) return []
  const { tasks } = snapshot.value
  return [
    { label: '任务总数', value: number.format(tasks.total) },
    { label: '成功率', value: percent.format(tasks.success_rate), title: '已完成任务数除以所有已结束任务数' },
    { label: '平均任务耗时', value: duration(tasks.avg_duration_ms), title: '按有开始和结束时间的已结束任务计算' },
    { label: '失败任务数', value: number.format(tasks.by_state.FAILED || 0) },
  ]
})

function duration(ms) {
  return ms >= 1000 ? number.format(ms / 1000) + ' 秒' : number.format(ms) + ' 毫秒'
}

function date(value) {
  const timestamp = /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + 'Z'
  return new Date(timestamp).toLocaleString()
}

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    snapshot.value = await get('/plugins/insight/stats', { query: { days: days.value, limit: limit.value } })
    days.value = snapshot.value.window_days
  } catch (err) {
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="dashboard">
    <form class="card filters" @submit.prevent="load">
      <label>统计天数 <input v-model.number="days" type="number" min="1" max="90" required></label>
      <label>任务上限 <input v-model.number="limit" type="number" min="1" max="1000" required></label>
      <button class="btn btn-primary" :disabled="loading">{{ loading ? '加载中…' : '查询' }}</button>
    </form>
    <p v-if="error" class="card error" role="alert">{{ error }}</p>
    <template v-if="snapshot">
      <section class="metrics" aria-label="任务概览">
        <article v-for="metric in metrics" :key="metric.label" class="card" :title="metric.title">
          <p class="metric-label">{{ metric.label }}</p>
          <p class="metric-value">{{ metric.value }}</p>
        </article>
      </section>

      <div class="distributions">
        <section class="card">
          <h2>失败分布</h2>
          <p v-if="!snapshot.failures.length" class="empty">无</p>
          <ul v-else class="bar-list">
            <li v-for="item in snapshot.failures" :key="item.code">
              <div class="bar-label"><code>{{ item.code }}</code><span>{{ item.count }} 次</span></div>
              <meter :value="item.count" :max="snapshot.tasks.by_state.FAILED"
                     :aria-label="item.code + ' 占失败任务数的比例'"></meter>
            </li>
          </ul>
        </section>

        <section class="card">
          <h2>工具分布</h2>
          <p v-if="!snapshot.tools.length" class="empty">暂无工具调用。</p>
          <div v-else class="table-wrap">
            <table>
              <thead><tr><th scope="col">工具</th><th scope="col">调用次数</th><th scope="col">失败次数</th><th scope="col">平均耗时</th></tr></thead>
              <tbody>
                <tr v-for="tool in snapshot.tools" :key="tool.name">
                  <td><code>{{ tool.name }}</code></td><td>{{ tool.calls }}</td>
                  <td>{{ tool.failed }}</td><td>{{ duration(tool.avg_ms) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <section class="card">
        <h2>最近任务</h2>
        <p v-if="!snapshot.recent_tasks.length" class="empty">当前统计窗口内暂无任务。</p>
        <div v-else class="table-wrap">
          <table>
            <thead><tr><th scope="col">类型</th><th scope="col">状态</th><th scope="col">创建时间</th></tr></thead>
            <tbody>
              <tr v-for="task in snapshot.recent_tasks" :key="task.id">
                <td><code>{{ task.type }}</code></td>
                <td>{{ stateNames[task.state] || task.state }}</td><td>{{ date(task.created_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.dashboard { display: grid; gap: 14px; max-width: 1200px; }
.card { min-width: 0; border: 1px solid var(--c-border); border-radius: var(--radius); padding: 16px; background: var(--c-surface); }
.filters { display: flex; align-items: center; flex-wrap: wrap; gap: 14px; }
.filters label { display: flex; align-items: center; gap: 8px; }
.filters input { width: 6rem; padding: 7px; border-radius: var(--radius-sm); border: 1px solid var(--c-border-strong); font: inherit; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 14px; }
.metric-label, .empty { color: var(--c-muted); }
.metric-value { margin-top: 8px; font-size: 24px; font-weight: 650; }
.distributions { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); gap: 14px; }
h2 { font-size: 16px; margin-bottom: 12px; }
.bar-list { list-style: none; padding: 0; display: grid; gap: 10px; }
.bar-label { display: flex; justify-content: space-between; gap: 8px; }
meter { width: 100%; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 9px 8px; text-align: left; border-bottom: 1px solid var(--c-border); }
th { color: var(--c-muted); font-weight: 600; }
td { overflow-wrap: anywhere; }
.error { color: #a62922; }
@media (max-width: 900px) { .distributions { grid-template-columns: minmax(0, 1fr); } }
</style>
