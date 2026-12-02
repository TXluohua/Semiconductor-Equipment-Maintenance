/**
 * 登录相关接口（最小登录）。
 *
 * 认证靠后端签发的 HttpOnly Cookie，前端不碰 token；
 * `me()` 既用于初始化判断，也用于刷新后恢复登录态。
 */

import { request } from './http'

export type Role = 'admin' | 'engineer' | 'operator' | 'guest'

export interface CurrentUser {
  user_id: number
  username: string
  role: Role
  auth_enforced?: boolean
  system_role?: 'customer' | 'oem'
  enable_training?: boolean
}

export interface LoginResult {
  user_id: number
  username: string
  role: Role
  expires_in: number
}

export function login(username: string, password: string): Promise<LoginResult> {
  return request<LoginResult>('/auth/login', {
    method: 'POST',
    json: { username, password },
    timeoutMs: 15_000,
  })
}

export function me(): Promise<CurrentUser> {
  return request<CurrentUser>('/auth/me', { timeoutMs: 10_000 })
}

export function logout(): Promise<void> {
  return request<void>('/auth/logout', { method: 'POST', timeoutMs: 10_000 })
}
