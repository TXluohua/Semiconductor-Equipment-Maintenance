/**
 * 知识包交付接口（M1）。
 *
 * 契约依据：docs/M1_知识包交付手册.md §4，后端实现 backend/routers/packages.py。
 * 与前端的其他接口一样：成功直接返回业务对象，失败是统一错误体 {code,message,detail,trace_id}。
 *
 * 为什么导入是"提交 job 再轮询"而不是等一个长请求：
 * 客户机上要按包内文档重建索引，几百份文档是分钟级。同步请求会被网关/浏览器超时截断，
 * 客户端拿不到结果、服务端却还在跑，最后既不知道成没成功，也没法重试。
 */

import { request } from '@/api/http'

// --------------------------------------------------------------------------- //
// 类型
// --------------------------------------------------------------------------- //

export interface PackageScope {
  device_models: string[]
  /** 按比例灰度 0-100；null/undefined 表示全部 */
  percentage?: number | null
}

export interface PackageActive {
  package_id: string
  version: string
  activated_at: string
  operator: string
  content_hash?: string
  /** 灰度批次：空数组表示所有机型 */
  scope?: PackageScope
}

/** 安全类变更的通告（severity=security 时必须确认已知悉） */
export interface PackageNotice {
  severity: 'normal' | 'security'
  text?: string
  acknowledged?: boolean
  acknowledged_at?: string
  acknowledged_by?: string
}

export interface PackageIndex {
  n_chunks: number
  provider: string
  signature: string
  documents: string[]
}

export interface PackageBinding {
  ok: boolean
  /** false 表示还没有 active.json，仍是手工建库的部署 */
  managed: boolean
  active?: PackageActive | null
  index?: PackageIndex | null
  error?: string
  message?: string
}

export interface InstalledPackage {
  package_id: string
  version: string
  document_count: number
  applicable_devices: string[]
  installed_at: string
  chunks: number
  has_index: boolean
  active: boolean
}

export interface AuditRow {
  at: string
  action: string
  package_id: string
  version: string
  previous_version?: string
  operator: string
  status: string
  detail?: string
}

/** 待重启生效的激活请求（服务占用索引目录时产生） */
export interface PendingActivation {
  package_id: string
  version: string
  requested_at: string
  operator: string
  reason?: string
}

export interface PackageStatus {
  package_strict: boolean
  device_models: string[]
  binding: PackageBinding
  /** 有值时表示"已登记、重启后生效" */
  pending?: PendingActivation | null
  /** 安全通告；非安全类更新时 severity=normal 且 acknowledged=true */
  notice?: PackageNotice | null
  installed: InstalledPackage[]
  audit: AuditRow[]
}

export interface PackageJob {
  job_id: string
  status: 'pending' | 'running' | 'succeeded' | 'failed'
  progress: number
  message: string
  result: Record<string, unknown>
  error: string
  elapsed_s: number
}

export interface ImportOptions {
  activate?: boolean
  replace?: boolean
  operator?: string
  /** 灰度批次：只在这些设备型号上激活；空表示全部 */
  scopeDevices?: string[]
  /** 按比例灰度 0-100；留空表示全部 */
  scopePercentage?: number | null
}

export interface ImportAccepted {
  job_id: string
  status: string
}

export interface RollbackResult {
  active_package_id: string
  active_version: string
  previous_version: string
  activated_at: string
  unchanged?: boolean
  scope?: string[]
  scope_percentage?: number | null
  notice_pending?: boolean
}

export interface ReceiptDelivery {
  status: 'sent' | 'queued' | 'failed'
  channel: 'http' | 'local'
  outbox_file?: string
  error?: string
}

export interface AckResult {
  acknowledged: boolean
  version?: string
  acknowledged_at?: string
  acknowledged_by?: string
  already?: boolean
  receipt?: ReceiptDelivery
}

export interface ReceiptOutboxItem {
  receipt_id: string
  version: string
  queued_at?: string
  attempts?: number
  last_error?: string
  acknowledged_by?: string
}

export interface ReceiptStatus {
  channel: 'http' | 'local'
  receipt_url: string
  pending: number
  sent: number
  items: ReceiptOutboxItem[]
}

// --------------------------------------------------------------------------- //
// 接口
// --------------------------------------------------------------------------- //

/** 当前包状态：绑定自检 + 已安装版本 + 最近审计。 */
export function getPackageStatus(): Promise<PackageStatus> {
  return request<PackageStatus>('/admin/package', { timeoutMs: 15_000 })
}

/** 提交导入（校验签名与哈希在后台做）。 */
export function startPackageImport(file: File, options: ImportOptions = {}): Promise<ImportAccepted> {
  const form = new FormData()
  form.append('file', file)
  form.append('activate', String(options.activate ?? true))
  form.append('replace', String(options.replace ?? false))
  form.append('operator', options.operator ?? '')
  form.append('scope_devices', (options.scopeDevices ?? []).join(','))
  if (options.scopePercentage !== undefined && options.scopePercentage !== null) {
    form.append('scope_percentage', String(options.scopePercentage))
  }
  return request<ImportAccepted>('/admin/package/import', {
    method: 'POST',
    formData: form,
    // 导入本身很快返回 job_id；索引构建在后台
    timeoutMs: 60_000,
  })
}

/** 查导入进度。 */
export function getPackageJob(jobId: string): Promise<PackageJob> {
  return request<PackageJob>(`/admin/package/jobs/${encodeURIComponent(jobId)}`, {
    timeoutMs: 10_000,
  })
}

/** 回滚到指定版本（版本号或包 ID）。 */
export function rollbackPackage(
  version: string,
  operator = '',
  scopeDevices: string[] = [],
  scopePercentage: number | null = null,
): Promise<RollbackResult> {
  return request<RollbackResult>('/admin/package/rollback', {
    method: 'POST',
    json: {
      version,
      operator,
      scope_devices: scopeDevices,
      scope_percentage: scopePercentage,
    },
    // 目录切换是秒级；但个别环境会等锁释放
    timeoutMs: 60_000,
  })
}

/** 安装/回滚审计（数据库优先，不可用时后端退回 JSONL）。 */
export function listPackageHistory(limit = 20): Promise<AuditRow[]> {
  return request<AuditRow[]>('/admin/package/history', {
    query: { limit },
    timeoutMs: 10_000,
  })
}

/** 确认「已知悉」安全通告。 */
export function ackPackageNotice(operator = '', note = ''): Promise<AckResult> {
  return request<AckResult>('/admin/package/ack', {
    method: 'POST',
    json: { operator, note },
    timeoutMs: 15_000,
  })
}

/** 卸载非生效版本。 */
export function uninstallPackage(version: string, operator = ''): Promise<{ package_id: string; version: string }> {
  return request<{ package_id: string; version: string }>('/admin/package/uninstall', {
    method: 'POST',
    json: { version, operator },
    timeoutMs: 60_000,
  })
}

/** 回执队列状态（通道 / 待发 / 已发 / 最近条目）。 */
export function getReceipts(limit = 20): Promise<ReceiptStatus> {
  return request<ReceiptStatus>('/admin/package/receipts', {
    query: { limit },
    timeoutMs: 15_000,
  })
}

/** 重试投递 outbox 里的回执。 */
export function flushReceipts(): Promise<{ status: string; sent: number; failed: number; remaining: number }> {
  return request<{ status: string; sent: number; failed: number; remaining: number }>(
    '/admin/package/receipts/flush',
    { method: 'POST', timeoutMs: 60_000 },
  )
}

export interface PublishOptions {
  version: string
  devices: string[]
  severity: 'normal' | 'security'
  notice: string
  summary: string
}

export interface PublishResult {
  version: string
  file: string
  sha256: string
  docs: number
  download_url: string
  latest: Record<string, unknown>
  operator: string
}

/** 主系统发布：把已上传文档打成签名包并生成 latest.json。 */
export function publishPackage(payload: PublishOptions): Promise<PublishResult> {
  return request<PublishResult>('/admin/package/publish', {
    method: 'POST',
    json: payload,
    timeoutMs: 180_000,
  })
}
