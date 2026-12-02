/**
 * 登录态（最小登录）。
 *
 * 不持久化用户信息到 localStorage：认证事实来自 HttpOnly Cookie，
 * 刷新后重新调 `/auth/me` 恢复，避免前端缓存与后端身份不一致。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { login as apiLogin, logout as apiLogout, me as apiMe, type Role } from '@/api/auth'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<{ user_id: number; username: string; role: Role } | null>(null)
  const systemRole = ref<'customer' | 'oem'>('customer')
  const enableTraining = ref(false)
  const loading = ref(false)
  const initialized = ref(false)

  const isAdmin = computed(() => user.value?.role === 'admin')
  const role = computed<Role>(() => user.value?.role ?? 'guest')

  async function fetchMe(): Promise<boolean> {
    loading.value = true
    try {
      const data = await apiMe()
      user.value = { user_id: data.user_id, username: data.username, role: data.role }
      systemRole.value = data.system_role ?? 'customer'
      enableTraining.value = Boolean(data.enable_training)
      return true
    } catch {
      user.value = null
      return false
    } finally {
      loading.value = false
      initialized.value = true
    }
  }

  async function login(username: string, password: string): Promise<void> {
    const data = await apiLogin(username, password)
    user.value = { user_id: data.user_id, username: data.username, role: data.role }
    initialized.value = true
  }

  async function logout(): Promise<void> {
    try {
      await apiLogout()
    } finally {
      user.value = null
    }
  }

  return {
    user,
    loading,
    initialized,
    isAdmin,
    role,
    systemRole,
    enableTraining,
    fetchMe,
    login,
    logout,
  }
})
