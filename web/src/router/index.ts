import { createRouter, createWebHistory } from 'vue-router'
import { isAuthenticated } from '../auth'

const EvaluationDashboard = () => import('../views/EvaluationDashboard.vue')
const LoginView = () => import('../views/LoginView.vue')
const OidcCallbackView = () => import('../views/OidcCallbackView.vue')
const SourcesView = () => import('../views/SourcesView.vue')
const SemanticsView = () => import('../views/SemanticsView.vue')
const PoliciesView = () => import('../views/PoliciesView.vue')
const AssetsView = () => import('../views/AssetsView.vue')
const TracesView = () => import('../views/TracesView.vue')

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: LoginView },
    { path: '/oidc/callback', component: OidcCallbackView },
    { path: '/', component: EvaluationDashboard },
    { path: '/sources', component: SourcesView },
    { path: '/semantics', component: SemanticsView },
    { path: '/policies', component: PoliciesView },
    { path: '/assets', component: AssetsView },
    { path: '/traces', component: TracesView },
  ],
})

router.beforeEach((to) => {
  if (to.path === '/login' || to.path === '/oidc/callback') return true
  if (!isAuthenticated()) return { path: '/login', query: { redirect: to.fullPath } }
  return true
})

export default router
