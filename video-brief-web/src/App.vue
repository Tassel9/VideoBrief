<script setup lang="ts">
import { useRouter } from 'vue-router'
import { useAuthStore } from './stores/auth'

const auth = useAuthStore()
const router = useRouter()

function logout() {
  auth.logout()
  router.push('/login')
}
</script>

<template>
  <header v-if="auth.isAuthenticated" class="topbar">
    <RouterLink class="brand" to="/">VideoBrief <span>V2</span></RouterLink>
    <nav>
      <RouterLink to="/">视频工作台</RouterLink>
      <button class="ghost" type="button" @click="logout">退出</button>
    </nav>
  </header>
  <main :class="{ shell: auth.isAuthenticated }">
    <RouterView />
  </main>
</template>
