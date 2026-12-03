<script setup lang="ts">
/**
 * 设备状态侧栏（客户子系统）。
 *
 * 三块：复发提示 / 最近故障记忆 / 操作（申报、返厂、转人工）。
 * 申报与返厂只对管理员开放；转人工所有工程师可用。
 * 主公司部署不渲染本组件（由 ChatView 判断 system_role）。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import {
  getDeviceSummary,
  handoff,
  reportDevice,
  returnDevice,
  type DeviceSummary,
} from '@/api/devices'
import { humanizeError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import { useSessionStore } from '@/stores/session'

const props = defineProps<{ deviceNo: string; lastQuestion?: string }>()

const auth = useAuthStore()
const sessionStore = useSessionStore()

const summary = ref<DeviceSummary | null>(null)
const loading = ref(false)
const errorText = ref('')

const isAdmin = computed(() => auth.isAdmin)

const KIND_LABELS: Record<string, string> = {
  qa: '问答',
  report: '申报',
  return: '返厂',
}

const STATUS_LABELS: Record<string, string> = {
  active: '在役',
  repair: '返厂中',
  retired: '已退役',
}

const reportVisible = ref(false)
const returnVisible = ref(false)
const handoffVisible = ref(false)
const note = ref('')
const handoffNote = ref('')
const busy = ref(false)

async function refresh(): Promise<void> {
  if (!props.deviceNo) {
    summary.value = null
    return
  }
  loading.value = true
  errorText.value = ''
  try {
    summary.value = await getDeviceSummary(props.deviceNo)
  } catch (error) {
    summary.value = null
    errorText.value = humanizeError(error)
  } finally {
    loading.value = false
  }
}

watch(() => props.deviceNo, refresh, { immediate: true })

async function submitReport(): Promise<void> {
  if (!note.value.trim()) {
    ElMessage.warning('请填写故障现象')
    return
  }
  busy.value = true
  try {
    await reportDevice(props.deviceNo, note.value.trim())
    ElMessage.success('已生成故障申报数据，可复制上报')
    reportVisible.value = false
    note.value = ''
    await refresh()
  } catch (error) {
    ElMessage.error(humanizeError(error))
  } finally {
    busy.value = false
  }
}

async function submitReturn(): Promise<void> {
  busy.value = true
  try {
    await returnDevice(props.deviceNo, note.value.trim() || '返厂维修')
    ElMessage.success('已登记返厂维修，设备状态置为「返厂中」')
    returnVisible.value = false
    note.value = ''
    await refresh()
  } catch (error) {
    ElMessage.error(humanizeError(error))
  } finally {
    busy.value = false
  }
}

async function submitHandoff(): Promise<void> {
  busy.value = true
  try {
    const result = await handoff(
      props.deviceNo,
      sessionStore.currentSessionId ?? '',
      handoffNote.value.trim() || props.lastQuestion || '',
    )
    ElMessage.success(`已转人工，工单号 ${result.ticket_no}`)
    handoffVisible.value = false
    handoffNote.value = ''
  } catch (error) {
    ElMessage.error(humanizeError(error))
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <aside class="device-panel">
    <header class="device-panel__head">
      <div>
        <p class="device-panel__eyebrow">设备状态</p>
        <h2 class="device-panel__title">{{ deviceNo || '未选择设备' }}</h2>
      </div>
      <el-button size="small" text :loading="loading" @click="refresh">刷新</el-button>
    </header>

    <p v-if="!deviceNo" class="device-panel__empty">先在顶部选择设备编号，再提问或查看记录。</p>
    <p v-else-if="errorText" class="device-panel__error">{{ errorText }}</p>

    <template v-else-if="summary">
      <div class="device-meta">
        <span>{{ summary.device.model || '型号未填' }}</span>
        <span>{{ summary.device.site || '现场未填' }}</span>
        <el-tag size="small" effect="plain" :type="summary.device.status === 'repair' ? 'warning' : 'success'">
          {{ STATUS_LABELS[summary.device.status] ?? summary.device.status }}
        </el-tag>
      </div>

      <!-- 复发提示：同一设备最近两次问题高度相似 -->
      <div v-if="summary.recurrence" class="recur-card">
        <p class="recur-card__title">⚠ 疑似上次故障复发</p>
        <p class="recur-card__text">
          与 {{ summary.recurrence.previous_at.slice(0, 10) }} 的记录相似度
          {{ Math.round(summary.recurrence.score * 100) }}%：{{ summary.recurrence.previous_question }}
        </p>
      </div>

      <div class="device-actions">
        <el-button v-if="isAdmin" size="small" type="warning" plain @click="reportVisible = true">
          故障申报
        </el-button>
        <el-button v-if="isAdmin" size="small" type="danger" plain @click="returnVisible = true">
          返厂维修
        </el-button>
        <el-button size="small" @click="handoffVisible = true">转人工</el-button>
      </div>

      <p class="device-panel__section">最近记录（{{ summary.counts.faults }}）</p>
      <ol v-if="summary.faults.length" class="fault-list">
        <li v-for="fault in summary.faults" :key="fault.id" class="fault-item">
          <div class="fault-item__head">
            <span class="fault-item__kind" :class="`fault-item__kind--${fault.kind}`">
              {{ KIND_LABELS[fault.kind] ?? fault.kind }}
            </span>
            <span class="fault-item__time">{{ fault.occurred_at.slice(0, 16).replace('T', ' ') }}</span>
          </div>
          <p class="fault-item__text">{{ fault.question || fault.note || '（无描述）' }}</p>
          <p class="fault-item__by">
            {{ fault.recorded_by || '—' }}
            <span v-if="fault.status_label">· {{ fault.status_label }}</span>
          </p>
        </li>
      </ol>
      <p v-else class="device-panel__empty">还没有故障记录，第一次提问后会自动留痕。</p>
    </template>

    <!-- 申报 -->
    <el-dialog v-model="reportVisible" title="故障申报" width="420px">
      <p class="dialog-hint">将本次故障现象与最近记录汇总成可上报的数据。</p>
      <el-input v-model="note" type="textarea" :rows="4" placeholder="故障现象、发生时间、已做处置" />
      <template #footer>
        <el-button @click="reportVisible = false">取消</el-button>
        <el-button type="warning" :loading="busy" @click="submitReport">生成申报</el-button>
      </template>
    </el-dialog>

    <!-- 返厂 -->
    <el-dialog v-model="returnVisible" title="返厂维修" width="420px">
      <p class="dialog-hint">登记后设备状态置为「返厂中」，记录可作为返厂维修依据。</p>
      <el-input v-model="note" type="textarea" :rows="3" placeholder="返厂原因（可留空）" />
      <template #footer>
        <el-button @click="returnVisible = false">取消</el-button>
        <el-button type="danger" :loading="busy" @click="submitReturn">确认返厂</el-button>
      </template>
    </el-dialog>

    <!-- 转人工 -->
    <el-dialog v-model="handoffVisible" title="转人工" width="420px">
      <p class="dialog-hint">Agent 处理不了时，把当前问题和设备信息转给本家公司客服。</p>
      <el-input
        v-model="handoffNote"
        type="textarea"
        :rows="3"
        :placeholder="lastQuestion || '补充说明（可留空）'"
      />
      <template #footer>
        <el-button @click="handoffVisible = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitHandoff">提交工单</el-button>
      </template>
    </el-dialog>
  </aside>
</template>

<style scoped>
.device-panel {
  display: flex;
  flex-direction: column;
  width: 340px;
  flex: 0 0 340px;
  min-height: 0;
  padding: var(--sp-4);
  overflow-y: auto;
  background: var(--surface-0);
  border-left: 1px solid var(--line-1);
}

.device-panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-2);
}

.device-panel__eyebrow {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--ink-400);
  letter-spacing: 0.4px;
}

.device-panel__title {
  margin: 2px 0 0;
  font-size: var(--fs-base);
  color: var(--ink-900);
}

.device-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  align-items: center;
  margin: var(--sp-3) 0;
  font-size: var(--fs-xs);
  color: var(--ink-500);
}

.device-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin: var(--sp-3) 0;
}

.device-panel__section {
  margin: var(--sp-3) 0 var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--ink-400);
}

.fault-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: 0;
  margin: 0;
  list-style: none;
}

.fault-item {
  padding: var(--sp-2) var(--sp-3);
  background: var(--surface-1);
  border: 1px solid var(--line-1);
  border-radius: var(--r-sm);
}

.fault-item__head {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--ink-400);
}

.fault-item__kind {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--surface-2);
}

.fault-item__kind--report { color: #b45309; }
.fault-item__kind--return { color: #b91c1c; }

.fault-item__text {
  margin: 4px 0 2px;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--ink-700);
}

.fault-item__by {
  margin: 0;
  font-size: 11px;
  color: var(--ink-400);
}

.recur-card {
  margin-bottom: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  background: rgba(251, 191, 36, 0.08);
  border: 1px solid rgba(251, 191, 36, 0.4);
  border-radius: var(--r-sm);
}

.recur-card__title {
  margin: 0;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: #b45309;
}

.recur-card__text {
  margin: 4px 0 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--ink-600);
}

.device-panel__empty,
.device-panel__error {
  margin-top: var(--sp-4);
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--ink-400);
}

.device-panel__error {
  color: var(--danger-600);
}

.dialog-hint {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-xs);
  color: var(--ink-500);
}
</style>
