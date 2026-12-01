<script setup lang="ts">
/**
 * 知识包交付面板（M1）：状态 / 导入 / 回滚 / 审计。
 *
 * 为什么放在管理页而不是新开一个页面：
 *   - 它和「索引重建」是同一类操作（都会动生效索引），放在一起心智负担最低；
 *   - 交付动作低频（一个月一次），不值得占一个顶级导航位；
 *   - 出问题时用户本来就在管理页看健康状态，顺手就能看到绑定异常。
 *
 * 交互上的两个关键点：
 *   1. **导入是异步 job**：提交后轮询进度，成功后自动刷新状态，失败把后端原因原样展示；
 *   2. **回滚要二次确认**：切索引会立刻影响所有用户的检索结果，必须点两下。
 */
import { Refresh, UploadFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { useAuthStore } from '@/stores/auth'
import { onBeforeUnmount, onMounted, reactive, ref, computed } from 'vue'

import {
  formatTime,
  humanizeError,
  isApiError,
  type ApiError,
} from '@/api/http'
import {
  ackPackageNotice,
  flushReceipts,
  getPackageJob,
  getPackageStatus,
  getReceipts,
  listPackageHistory,
  rollbackPackage,
  uninstallPackage,
  startPackageImport,
  type AuditRow,
  type InstalledPackage,
  type PackageJob,
  type PackageStatus,
  type ReceiptStatus,
} from '@/api/packages'

const auth = useAuthStore()
const canManage = computed(() => auth.isAdmin)

// ------------------------------------------------------------------ 状态

const status = ref<PackageStatus | null>(null)

/** 后端没有待切换时 pending 是空对象，不能当成"有待重启版本" */
const hasPending = computed(() => Boolean(status.value?.pending?.package_id))
const statusError = ref<ApiError | null>(null)
const loading = ref(false)
const history = ref<AuditRow[]>([])

const receipts = ref<ReceiptStatus | null>(null)
const flushing = ref(false)
const file = ref<File | null>(null)
const importing = ref(false)
const job = ref<PackageJob | null>(null)
/** 轮询计时器：离开页面必须清掉，否则会一直打接口 */
let pollTimer: number | null = null

const form = reactive({
  activate: true,
  replace: false,
  operator: '',
  /** 灰度批次（逗号分隔，空=全部机型） */
  scope: '',
  /** 灰度比例（0-100，空=全部） */
  scopePercentage: null as number | null,
})

function scopeList(): string[] {
  return form.scope
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
}

async function refresh(): Promise<void> {
  loading.value = true
  statusError.value = null
  try {
    const data = await getPackageStatus()
    status.value = data
    history.value = data.audit ?? []
    // 审计接口与状态接口分开，失败不应影响主状态展示
    try {
      history.value = await listPackageHistory(20)
    } catch {
      /* 保留状态接口带回的最近 10 条 */
    }
    try {
      receipts.value = await getReceipts(20)
    } catch {
      receipts.value = null
    }
  } catch (error) {
    status.value = null
    statusError.value = isApiError(error) ? error : null
  } finally {
    loading.value = false
  }
}

// ------------------------------------------------------------------ 导入

function onFileChange(uploadFile: { raw?: File }): boolean {
  file.value = uploadFile.raw ?? null
  return false
}

function onFileRemove(): void {
  file.value = null
}

async function submitImport(): Promise<void> {
  if (!file.value) {
    ElMessage.warning('请先选择知识包（.zip）。')
    return
  }
  importing.value = true
  job.value = null
  try {
    const accepted = await startPackageImport(file.value, {
      activate: form.activate,
      replace: form.replace,
      operator: form.operator,
      scopeDevices: scopeList(),
      scopePercentage: form.scopePercentage,
    })
    startPolling(accepted.job_id)
  } catch (error) {
    importing.value = false
    showError(error, '导入失败')
  }
}

function startPolling(jobId: string): void {
  stopPolling()
  const tick = async (): Promise<void> => {
    try {
      const data = await getPackageJob(jobId)
      job.value = data
      if (data.status === 'succeeded') {
        stopPolling()
        importing.value = false
        const version = String((data.result?.version as string | undefined) ?? '')
        if (data.result?.pending_restart) {
          ElMessage.warning(version ? `已导入 ${version}，重启后端后生效` : '已导入，重启后端后生效')
        } else {
          ElMessage.success(version ? `导入完成：${version}` : '导入完成')
        }
        file.value = null
        await refresh()
      } else if (data.status === 'failed') {
        stopPolling()
        importing.value = false
        ElMessage.error(data.error || '导入失败')
        await refresh()
      }
    } catch (error) {
      stopPolling()
      importing.value = false
      showError(error, '查询导入进度失败')
    }
  }
  void tick()
  pollTimer = window.setInterval(() => void tick(), 1000)
}

function stopPolling(): void {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

// ------------------------------------------------------------------ 回滚

const rollingBack = ref('')

async function doRollback(row: InstalledPackage): Promise<void> {
  rollingBack.value = row.package_id
  try {
    const result = await rollbackPackage(
      row.version,
      form.operator,
      scopeList(),
      form.scopePercentage,
    )
    ElMessage.success(
      result.unchanged
        ? `${result.active_version} 已经是当前生效版本`
        : `已切回 ${result.active_version}（原 ${result.previous_version || '无'}）`,
    )
    await refresh()
  } catch (error) {
    showError(error, '回滚失败')
  } finally {
    rollingBack.value = ''
  }
}

// ------------------------------------------------------------------ 卸载

const uninstalling = ref('')

async function doUninstall(row: InstalledPackage): Promise<void> {
  uninstalling.value = row.package_id
  try {
    await uninstallPackage(row.version, form.operator)
    ElMessage.success(`已卸载 ${row.version}`)
    await refresh()
  } catch (error) {
    showError(error, '卸载失败')
  } finally {
    uninstalling.value = ''
  }
}

async function flushReceiptQueue(): Promise<void> {
  flushing.value = true
  try {
    const result = await flushReceipts()
    ElMessage.success(`投递完成：发送 ${result.sent}，失败 ${result.failed}，剩余 ${result.remaining}`)
    await refresh()
  } catch (error) {
    showError(error, '回执重试失败')
  } finally {
    flushing.value = false
  }
}

// ------------------------------------------------------------------ 安全通告

const acking = ref(false)

async function acknowledgeNotice(): Promise<void> {
  acking.value = true
  try {
    const result = await ackPackageNotice(form.operator)
    const receipt = result.receipt
    const suffix = receipt
      ? receipt.status === 'sent'
        ? '，回执已发送'
        : '，回执已入待发队列'
      : ''
    ElMessage.success(`已确认 ${result.version ?? ''} 安全通告${suffix}`)
    await refresh()
  } catch (error) {
    showError(error, '确认失败')
  } finally {
    acking.value = false
  }
}

// ------------------------------------------------------------------ 错误与展示

/** 把后端错误码翻译成"下一步该做什么"，比原样抛 message 有用 */
function errorHint(error: ApiError): string {
  const hints: Record<string, string> = {
    PACKAGE_INVALID_SIGNATURE: '包不是本厂签发，或公钥不匹配；请联系发包方核对。',
    PACKAGE_HASH_MISMATCH: '包在传输中被改动或损坏，请重新索取，不要安装。',
    PACKAGE_DEVICE_MISMATCH: '该包不适用于本机型号，请换对应机型的包。',
    PACKAGE_APP_TOO_OLD: '当前系统版本低于包要求，先升级系统。',
    PACKAGE_ACTIVATION_LOCKED: '服务正在占用索引目录：停止服务后重试，或重启服务让启动流程完成激活。',
    PACKAGE_INDEX_MISMATCH: '索引与激活版本不一致：重新执行一次该版本的回滚（或重装）即可。',
    PACKAGE_VERSION_EXISTS: '该包已安装；确实要覆盖时勾选「允许覆盖」。',
  }
  return hints[error.code] ?? ''
}

function showError(error: unknown, prefix: string): void {
  if (isApiError(error)) {
    const hint = errorHint(error)
    ElMessage.error(`${prefix}：${error.code}${hint ? ` · ${hint}` : ''}`)
    return
  }
  ElMessage.error(`${prefix}：${humanizeError(error)}`)
}

const bindingTone = ref<'ok' | 'warn' | 'error'>('ok')
function bindingClass(): string {
  return `state state--${bindingTone.value}`
}

onMounted(() => {
  void refresh().then(() => {
    const binding = status.value?.binding
    if (!binding) bindingTone.value = 'error'
    else if (!binding.managed) bindingTone.value = 'warn'
    else bindingTone.value = binding.ok ? 'ok' : 'error'
  })
})

onBeforeUnmount(stopPolling)
</script>

<template>
  <section class="panel">
    <div class="panel__head">
      <div>
        <h2 class="panel__title">知识包交付</h2>
        <p class="panel__desc">
          以「签名的知识包」发布内容：导入会校验签名与文件哈希，再用包内文档重建索引。
          回滚是目录切换，秒级生效。
        </p>
      </div>
      <el-button size="small" :icon="Refresh" :loading="loading" @click="refresh">刷新</el-button>
    </div>

    <div class="panel__body">
      <!-- 状态 -->
      <div v-if="statusError" class="note note--error">
        <p class="note__title">状态查询失败：{{ statusError.code }}</p>
        <p class="note__text">{{ humanizeError(statusError) }}</p>
      </div>

      <template v-else-if="status">
        <!-- 待重启生效：导入/回滚时索引目录被占用，启动流程会完成切换 -->
        <div v-if="hasPending" class="note note--warn">
          <p class="note__title">有版本待重启生效：{{ status.pending?.version }}</p>
          <p class="note__text">
            索引目录被占用（{{ status.pending?.reason || '服务正在运行' }}），切换已登记。
            重启后端后会自动应用；也可在停服后重新执行回滚。
          </p>
        </div>

        <!-- 安全类更新：必须由管理员确认已知悉，否则一直提示 -->
        <div
          v-if="status.notice && status.notice.severity === 'security' && !status.notice.acknowledged"
          class="notice-card"
        >
          <div class="notice-card__body">
            <p class="notice-card__title">安全类更新，请确认已知悉</p>
            <p class="notice-card__text">{{ status.notice.text || '（发布方未填写通告正文）' }}</p>
          </div>
          <el-button type="warning" :loading="acking" @click="acknowledgeNotice">
            已知悉
          </el-button>
        </div>

        <div :class="bindingClass()">
          <span class="state__dot" />
          <div class="state__text">
            <p class="state__title">
              <template v-if="!status.binding.managed">交付层未启用（没有 active.json）</template>
              <template v-else-if="status.binding.ok">
                生效版本 {{ status.binding.active?.version }}
                <span class="state__muted">（{{ status.binding.active?.package_id }}）</span>
              </template>
              <template v-else>
                绑定异常：{{ status.binding.error }}
              </template>
            </p>
            <p class="state__desc">
              <template v-if="!status.binding.managed">
                当前是手工建库模式。导入第一个知识包并激活后，系统会自动进入版本托管。
              </template>
              <template v-else-if="status.binding.ok">
                版本三绑定通过：激活指针 ↔ 索引清单 ↔ 设备指纹一致。
                索引 {{ status.binding.index?.n_chunks ?? 0 }} 切片 / {{ status.binding.index?.provider }}。
              </template>
              <template v-else>{{ status.binding.message }}</template>
            </p>
          </div>
        </div>

        <div v-if="receipts" class="receipt-card">
          <div class="receipt-card__line">
            <span>回执通道：{{ receipts.channel === 'http' ? receipts.receipt_url : '本地 outbox' }}</span>
            <span>待发 {{ receipts.pending }} · 已发 {{ receipts.sent }}</span>
            <el-button
              size="small"
              text
              type="primary"
              :loading="flushing"
              :disabled="!receipts.pending"
              @click="flushReceiptQueue"
            >
              重试投递
            </el-button>
          </div>
        </div>

        <dl class="facts">
          <div class="facts__item">
            <dt>严格模式</dt>
            <dd>{{ status.package_strict ? '开启（无签名包拒收）' : '关闭（仅联调）' }}</dd>
          </div>
          <div class="facts__item">
            <dt>本机设备</dt>
            <dd>{{ status.device_models.length ? status.device_models.join('、') : '未配置（不限机型）' }}</dd>
          </div>
          <div class="facts__item">
            <dt>灰度批次</dt>
            <dd>
              {{
                (status.binding.active?.scope?.device_models ?? []).length
                  ? status.binding.active?.scope?.device_models?.join('、')
                  : '全部机型'
              }}
            </dd>
          </div>
          <div class="facts__item">
            <dt>激活时间</dt>
            <dd>{{ status.binding.active?.activated_at ? formatTime(status.binding.active.activated_at) : '—' }}</dd>
          </div>
          <div class="facts__item">
            <dt>操作人</dt>
            <dd>{{ status.binding.active?.operator || '—' }}</dd>
          </div>
        </dl>

        <!-- 导入 -->
        <div class="block">
          <h3 class="block__title">导入知识包</h3>
          <el-upload
            drag
            :auto-upload="false"
            :limit="1"
            accept=".zip"
            :on-change="onFileChange"
            :on-remove="onFileRemove"
            class="upload"
          >
            <el-icon class="upload__icon"><UploadFilled /></el-icon>
            <div class="upload__text">把 .zip 知识包拖到这里，或<em>点击选择</em></div>
            <template #tip>
              <div class="upload__tip">
                导入前请先确认包来源可信：签名失败、哈希不符、机型不符都会被拒绝。
              </div>
            </template>
          </el-upload>

          <div class="row">
            <el-input
              v-model="form.operator"
              placeholder="操作人（写进审计）"
              class="row__input"
              clearable
            />
            <el-input
              v-model="form.scope"
              placeholder="灰度批次机型，逗号分隔；空=全部"
              class="row__input"
              clearable
            />
            <el-input-number
              v-model="form.scopePercentage"
              :min="0"
              :max="100"
              :step="10"
              placeholder="比例%"
              controls-position="right"
              style="width: 130px"
            />
            <el-switch v-model="form.activate" active-text="导入后立即激活" />
            <el-switch v-model="form.replace" active-text="允许覆盖同版本" />
            <el-button type="primary" :loading="importing" :disabled="!file || !canManage" @click="submitImport">
              开始导入
            </el-button>
          </div>

          <div v-if="job" class="job">
            <el-progress
              :percentage="Math.round((job.progress ?? 0) * 100)"
              :status="job.status === 'failed' ? 'exception' : job.status === 'succeeded' ? 'success' : undefined"
            />
            <p class="job__text">
              {{ job.message || job.status }}
              <span v-if="job.error" class="job__error">· {{ job.error }}</span>
              <span class="job__elapsed">（{{ job.elapsed_s }}s）</span>
            </p>
          </div>
        </div>

        <!-- 已安装版本 -->
        <div class="block">
          <h3 class="block__title">已安装版本</h3>
          <el-table :data="status.installed" size="small" empty-text="还没有安装过知识包">
            <el-table-column prop="version" label="版本" width="120" />
            <el-table-column prop="package_id" label="包 ID" width="170">
              <template #default="{ row }">
                <span class="mono">{{ row.package_id }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="chunks" label="切片" width="80" align="right" />
            <el-table-column prop="document_count" label="文档" width="70" align="right" />
            <el-table-column label="安装时间" width="170">
              <template #default="{ row }">{{ formatTime(row.installed_at) }}</template>
            </el-table-column>
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <el-tag v-if="row.active" type="success" size="small">生效中</el-tag>
                <el-tag v-else type="info" size="small">未生效</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" min-width="190">
              <template #default="{ row }">
                <el-popconfirm
                  :title="`切回 ${row.version}？检索结果会立刻按该版本内容生效。`"
                  confirm-button-text="切回"
                  cancel-button-text="取消"
                  @confirm="doRollback(row)"
                >
                  <template #reference>
                    <el-button
                      size="small"
                      text
                      type="warning"
                      :disabled="row.active || !canManage"
                      :loading="rollingBack === row.package_id"
                    >
                      回滚到该版本
                    </el-button>
                  </template>
                </el-popconfirm>
                <el-popconfirm
                  :title="`卸载 ${row.version}？会删除该版本的文档与索引，不可撤销。`"
                  confirm-button-text="卸载"
                  cancel-button-text="取消"
                  @confirm="doUninstall(row)"
                >
                  <template #reference>
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :disabled="row.active || !canManage"
                      :loading="uninstalling === row.package_id"
                    >
                      卸载
                    </el-button>
                  </template>
                </el-popconfirm>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <!-- 审计 -->
        <div class="block">
          <h3 class="block__title">安装与回滚审计</h3>
          <el-table :data="history" size="small" empty-text="没有审计记录">
            <el-table-column label="时间" width="170">
              <template #default="{ row }">{{ formatTime(row.at) }}</template>
            </el-table-column>
            <el-table-column label="动作" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.action === 'rollback' ? 'warning' : 'info'">
                  {{ row.action }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="version" label="版本" width="110" />
            <el-table-column prop="previous_version" label="切换前" width="110" />
            <el-table-column prop="operator" label="操作人" width="110" />
            <el-table-column prop="status" label="结果" width="80" />
          </el-table>
        </div>
      </template>

      <el-skeleton v-else :rows="6" animated />
    </div>
  </section>
</template>

<style scoped>
/* 与 AdminView 的 .panel 同一套视觉：半透明底 + 极淡青色描边 */
.panel {
  background: rgba(22, 27, 34, 0.72);
  backdrop-filter: blur(10px);
  border: 1px solid rgba(0, 212, 255, 0.12);
  border-radius: var(--r-lg);
  box-shadow: var(--sh-sm);
}

.panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
  padding: var(--sp-4) var(--sp-5);
  border-bottom: 1px solid var(--line-1);
}

.panel__title {
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--ink-900);
}

.panel__desc {
  margin: 3px 0 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--ink-500);
  max-width: 760px;
}

.panel__body {
  padding: var(--sp-5);
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}

/* 状态条 */
.state {
  display: flex;
  gap: var(--sp-3);
  align-items: flex-start;
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--r-md);
  border: 1px solid var(--line-1);
  background: var(--surface-2);
}

.state--ok {
  border-color: rgba(45, 212, 191, 0.35);
  background: var(--ok-50);
}

.state--warn {
  border-color: rgba(251, 191, 36, 0.35);
  background: var(--warn-50);
}

.state--error {
  border-color: rgba(248, 113, 113, 0.35);
  background: var(--danger-50);
}

.state__dot {
  width: 8px;
  height: 8px;
  margin-top: 6px;
  border-radius: 50%;
  background: var(--ink-400);
  flex: none;
}

.state--ok .state__dot { background: var(--ok-600); }
.state--warn .state__dot { background: var(--warn-600); }
.state--error .state__dot { background: var(--danger-600); }

.state__title {
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--ink-900);
}

.state__muted {
  color: var(--ink-500);
  font-weight: 400;
}

.state__desc {
  margin: 4px 0 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--ink-500);
}

/* 事实栅格 */
.facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sp-3);
  margin: 0;
}

.facts__item {
  padding: var(--sp-3);
  border: 1px solid var(--line-2);
  border-radius: var(--r-md);
  background: var(--surface-1);
}

.facts__item dt {
  font-size: var(--fs-xs);
  color: var(--ink-500);
}

.facts__item dd {
  margin: 4px 0 0;
  font-size: var(--fs-sm);
  color: var(--ink-700);
  word-break: break-all;
}

/* 区块 */
.block__title {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--ink-700);
}

.upload :deep(.el-upload-dragger) {
  padding: var(--sp-4);
  background: var(--surface-1);
  border-color: var(--line-1);
}

.upload__icon {
  font-size: 28px;
  color: var(--ink-400);
}

.upload__text {
  margin-top: 6px;
  font-size: var(--fs-sm);
  color: var(--ink-500);
}

.upload__text em {
  color: var(--brand-400);
  font-style: normal;
}

.upload__tip {
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--ink-400);
}

.row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-3);
  align-items: center;
  margin-top: var(--sp-3);
}

.row__input {
  max-width: 220px;
}

.job {
  margin-top: var(--sp-3);
}

.job__text {
  margin: 6px 0 0;
  font-size: var(--fs-xs);
  color: var(--ink-500);
}

.job__error {
  color: var(--danger-600);
}

.job__elapsed {
  color: var(--ink-400);
}

.mono {
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: var(--fs-xs);
}

/* 错误提示 */
.note {
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--r-md);
  border: 1px solid var(--line-1);
  background: var(--surface-2);
}

.note--error {
  border-color: rgba(248, 113, 113, 0.35);
  background: var(--danger-50);
}

.note--warn {
  border-color: rgba(251, 191, 36, 0.35);
  background: var(--warn-50);
}

.note__title {
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--ink-900);
}

.note__text {
  margin: 4px 0 0;
  font-size: var(--fs-xs);
  color: var(--ink-500);
}
</style>
