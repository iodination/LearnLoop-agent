export default {
  id: 'review.entry',
  group: 'review',
  title: '复习',
  order: 650,
  nav: { label: '复习', icon: '↻', note: '待复习 · 薄弱点 · 记录' },
  routes: [{
    path: '/review',
    name: 'review',
    title: '复习',
    component: () => import('./ReviewPage.vue'),
  }],
}
