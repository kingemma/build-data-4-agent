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
const RetrievalView = () => import('../views/RetrievalView.vue')
const VolumesView = () => import('../views/VolumesView.vue')
const QualityView = () => import('../views/QualityView.vue')
const PipelinesView = () => import('../views/PipelinesView.vue')
const AgentsView = () => import('../views/AgentsView.vue')
const BiView = () => import('../views/BiView.vue')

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
    { path: '/retrieval', component: RetrievalView },
    { path: '/volumes', component: VolumesView },
    { path: '/quality', component: QualityView },
    { path: '/pipelines', component: PipelinesView },
    { path: '/agents', component: AgentsView },
    { path: '/bi', component: BiView },
  ],
})

router.beforeEach((to) => {
  if (to.path === '/login' || to.path === '/oidc/callback') return true
  if (!isAuthenticated()) return { path: '/login', query: { redirect: to.fullPath } }
  return true
})

export default router
