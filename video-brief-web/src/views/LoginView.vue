<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage } from '../api'
import { useAuthStore } from '../stores/auth'

const phone = ref('')
const password = ref('')
const loading = ref(false)
const error = ref('')
const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

async function submit() {
  loading.value = true
  error.value = ''
  try {
    await auth.login(phone.value, password.value)
    await router.push(String(route.query.redirect ?? '/'))
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <section class="login-page">
    <div class="login-card">
      <p class="eyebrow">MULTIMODAL VIDEO AGENT</p>
      <h1>VideoBrief <span>V2</span></h1>
      <p class="muted">登录后上传长视频，查看 ASR / OCR 对齐上下文与 Agent 结构化产物。</p>
      <form @submit.prevent="submit">
        <label>手机号<input v-model="phone" autocomplete="username" required pattern="1[3-9]\d{9}" /></label>
        <label>密码<input v-model="password" type="password" autocomplete="current-password" required minlength="6" /></label>
        <p v-if="error" class="error">{{ error }}</p>
        <button class="primary" :disabled="loading" type="submit">{{ loading ? '登录中…' : '登录' }}</button>
        <RouterLink to="/register">首次使用？创建账号</RouterLink>
      </form>
    </div>
  </section>
</template>
