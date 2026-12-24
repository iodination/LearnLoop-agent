export default {
  id: 'insight.entry',
  group: 'insight',
  title: '学习看板',
  order: 700,
  nav: { label: '学习看板', icon: '▥', note: '任务 · 失败 · 工具' },
  routes: [{
    path: '/insight',
    name: 'insight',
    title: '学习看板',
    component: () => import('./InsightPage.vue'),
  }],
}
