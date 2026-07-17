import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { api, markSessionActive } from '../api'

const ACCESS_KEY = 'videobrief.accessToken'
const REFRESH_KEY = 'videobrief.refreshToken'

export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref(localStorage.getItem(ACCESS_KEY) ?? '')
  const isAuthenticated = computed(() => Boolean(accessToken.value))

  async function login(phone: string, password: string) {
    const tokens = await api.login(phone, password)
    accessToken.value = tokens.accessToken
    localStorage.setItem(ACCESS_KEY, tokens.accessToken)
    if (tokens.refreshToken) localStorage.setItem(REFRESH_KEY, tokens.refreshToken)
    markSessionActive()
  }

  function logout() {
    accessToken.value = ''
    localStorage.removeItem(ACCESS_KEY)
    localStorage.removeItem(REFRESH_KEY)
  }

  return { accessToken, isAuthenticated, login, logout }
})
