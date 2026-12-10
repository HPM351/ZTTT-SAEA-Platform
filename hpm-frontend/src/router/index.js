import { createRouter, createWebHistory } from 'vue-router'
import { STRUCT_OPT_ENABLED } from '../featureFlags'

const routes = [
  { path: '/', redirect: '/home' }, // 默认重定向到主页
  { path: '/home', component: () => import('../views/Home.vue'), name: 'Home' },
  { path: '/cst-sweep', component: () => import('../views/CstSweep.vue'), name: 'CstSweep' },
  { path: '/cst-opt', component: () => import('../views/CstOpt.vue'), name: 'CstOpt' },
  { path: '/nn', component: () => import('../views/NeuralNet.vue'), name: 'NeuralNet' },
  ...(STRUCT_OPT_ENABLED
    ? [{ path: '/struct-opt', component: () => import('../views/StructOpt.vue'), name: 'StructOpt' }]
    : [{ path: '/struct-opt', redirect: '/home' }]),
  { path: '/data-center', component: () => import('../views/DataCenter.vue'), name: 'DataCenter' },
  { path: '/settings', component: () => import('../views/Settings.vue'), name: 'Settings' }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

export default router
