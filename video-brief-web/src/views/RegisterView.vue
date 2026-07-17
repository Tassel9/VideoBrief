<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, errorMessage } from '../api'

const phone = ref('')
const password = ref('')
const code = ref('')
const mockCode = ref('')
const countdown = ref(0)
const loading = ref(false)
const error = ref('')
const router = useRouter()
let countdownTimer: number | undefined

async function sendCode() {
  error.value = ''
  try {
    const result = await api.sendCode(phone.value)
    mockCode.value = result?.mockCode ?? ''
    countdown.value = 60
    window.clearInterval(countdownTimer)
    countdownTimer = window.setInterval(() => {
      countdown.value--
      if (countdown.value <= 0) window.clearInterval(countdownTimer)
    }, 1000)
  } catch (cause) {
    error.value = errorMessage(cause)
  }
}

async function submit() {
  loading.value = true
  error.value = ''
  try {
    await api.register(phone.value, password.value, code.value)
    await router.push('/login')
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}

onBeforeUnmount(() => window.clearInterval(countdownTimer))
</script>

<template>
  <section class="login-page">
    <div class="login-card">
      <p class="eyebrow">FIRST RUN</p>
      <h1>创建 VideoBrief 账号</h1>
      <form @submit.prevent="submit">
        <label>手机号<input v-model="phone" required pattern="1[3-9]\d{9}" autocomplete="tel" /></label>
        <label>验证码
          <span class="code-row">
            <input v-model="code" required maxlength="6" inputmode="numeric" />
            <button type="button" :disabled="countdown > 0 || !/^1[3-9]\d{9}$/.test(phone)" @click="sendCode">
              {{ countdown > 0 ? `${countdown}s` : '发送验证码' }}
            </button>
          </span>
        </label>
        <p v-if="mockCode" class="notice">本地测试验证码：{{ mockCode }}</p>
        <label>密码<input v-model="password" type="password" required minlength="6" maxlength="64" autocomplete="new-password" /></label>
        <p v-if="error" class="error">{{ error }}</p>
        <button class="primary" :disabled="loading" type="submit">{{ loading ? '注册中…' : '注册' }}</button>
        <RouterLink to="/login">已有账号？返回登录</RouterLink>
      </form>
    </div>
  </section>
</template>
