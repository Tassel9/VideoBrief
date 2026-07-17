import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from './views/DashboardView.vue'
import LoginView from './views/LoginView.vue'
import RegisterView from './views/RegisterView.vue'
import VideoView from './views/VideoView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: LoginView, meta: { public: true } },
    { path: '/register', component: RegisterView, meta: { public: true } },
    { path: '/', component: DashboardView },
    { path: '/videos/:id', component: VideoView }
  ]
})

router.beforeEach((to) => {
  if (!to.meta.public && !localStorage.getItem('videobrief.accessToken')) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  if ((to.path === '/login' || to.path === '/register') && localStorage.getItem('videobrief.accessToken')) return '/'
})

export default router
