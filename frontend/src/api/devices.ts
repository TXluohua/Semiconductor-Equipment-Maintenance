/** 设备面板接口：台账、故障记忆、申报、返厂、转人工。 */

import { request } from './http'

export interface DeviceItem {
  device_no: string
  model: string
  site: string
  status: 'active' | 'repair' | 'retired'
  fault_count: number
  last_fault_at: string
}

export interface DeviceFault {
  id: number
  kind: 'qa' | 'report' | 'return'
  question: string
  answer: string
  status_label: string
  confidence: number
  note: string
  recorded_by: string
  occurred_at: string
}

export interface DeviceSummary {
  device: { device_no: string; model: string; site: string; status: string }
  faults: DeviceFault[]
  recurrence: {
    score: number
    previous_at: string
    previous_question: string
    previous_id: number
  } | null
  counts: { faults: number; reports: number; returns: number }
}

export function listDevices(): Promise<{ items: DeviceItem[] }> {
  return request<{ items: DeviceItem[] }>('/devices', { timeoutMs: 15_000 })
}

export function createDevice(payload: {
  device_no: string
  model?: string
  site?: string
}): Promise<DeviceItem> {
  return request<DeviceItem>('/devices', { method: 'POST', json: payload, timeoutMs: 15_000 })
}

export function getDeviceSummary(deviceNo: string): Promise<DeviceSummary> {
  return request<DeviceSummary>(`/devices/${encodeURIComponent(deviceNo)}/summary`, {
    timeoutMs: 15_000,
  })
}

export function reportDevice(deviceNo: string, note: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    `/devices/${encodeURIComponent(deviceNo)}/report`,
    { method: 'POST', json: { note }, timeoutMs: 30_000 },
  )
}

export function returnDevice(deviceNo: string, note: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    `/devices/${encodeURIComponent(deviceNo)}/return`,
    { method: 'POST', json: { note }, timeoutMs: 30_000 },
  )
}

export function handoff(
  deviceNo: string,
  sessionId: string,
  question: string,
): Promise<{ ticket_no: string; status: string; created_at: string }> {
  return request<{ ticket_no: string; status: string; created_at: string }>(
    `/devices/${encodeURIComponent(deviceNo)}/handoff`,
    { method: 'POST', json: { device_no: deviceNo, session_id: sessionId, question }, timeoutMs: 20_000 },
  )
}
