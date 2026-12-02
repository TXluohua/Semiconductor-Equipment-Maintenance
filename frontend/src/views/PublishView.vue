<script setup lang="ts">
/**
 * 发布台（原厂主系统，SYSTEM_ROLE=oem）。
 *
 * 把「已上传的文档」打成签名知识包，并写 latest.json 供客户侧同步。
 * 私钥只应存在于主系统；客户子系统没有私钥，这里会直接报 PACKAGE_KEY_MISSING。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { publishPackage, type PublishResult } from '@/api/packages'
import { humanizeError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()

const form = reactive({
  version: '',
  devices: '',
  severity: 'normal' as 'normal' | 'security',
  notice: '',
  summary: '',
})

const publishing = ref(false)
const result = ref<PublishResult | null>(null)

const devices = computed(() =>
  form.devices
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean),
)

onMounted(() => {
  const now = new Date()
  const stamp = `${now.getFullYear()}.${String(now.getMonth() + 1).padStart(2, '0')}`
  form.version = `${stamp}.1`
})

async function submit(): Promise<void> {
  if (!form.version.trim()) {
    ElMessage.warning('请填写版本号')
    return
  }
  if (form.severity === 'security' && !form.notice.trim()) {
    ElMessage.warning('安全类更新必须填写通告正文')
    return
  }
  publishing.value = true
  try {
    result.value = await publishPackage({
      version: form.version.trim(),
      devices: devices.value,
      severity: form.severity,
      notice: form.notice,
      summary: form.summary,
    })
    ElMessage.success(`已生成 ${result.value.file}`)
  } catch (error) {
    ElMessage.error(humanizeError(error))
  } finally {
    publishing.value = false
  }
}
</script>

<template>
  <div class="publish">
    <header class="publish__head">
      <div>
        <h1 class="publish__title">发布台</h1>
        <p class="publish__desc">
          把已上传的文档打成签名知识包，并生成 <code>latest.json</code> 供客户侧同步。
          客户机用 <code>sync_package.py --source &lt;release 目录&gt;</code> 拉取。
        </p>
      </div>
      <el-tag type="warning" effect="plain">原厂主系统</el-tag>
    </header>

    <section class="panel">
      <div class="panel__head">
        <div class="panel__head-text">
          <h2 class="panel__title">新版本</h2>
          <p class="panel__desc">
            版本号必须递增；适用机型留空表示不限；安全类更新会要求客户管理员确认已知悉。
          </p>
        </div>
      </div>
      <div class="panel__body">
        <el-form label-width="96px" size="small" class="publish__form">
          <el-form-item label="版本号">
            <el-input v-model="form.version" placeholder="如 2026.12.1" />
          </el-form-item>
          <el-form-item label="适用机型">
            <el-input v-model="form.devices" placeholder="逗号分隔，如 Etcher-A,CVD-200；留空=不限" />
          </el-form-item>
          <el-form-item label="变更级别">
            <el-radio-group v-model="form.severity">
              <el-radio-button value="normal">普通更新</el-radio-button>
              <el-radio-button value="security">安全类</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="form.severity === 'security'" label="安全通告">
            <el-input
              v-model="form.notice"
              type="textarea"
              :rows="3"
              placeholder="客户管理员确认时看到的内容"
            />
          </el-form-item>
          <el-form-item label="变更摘要">
            <el-input v-model="form.summary" placeholder="一行说明，写进 latest.json" />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="publishing" @click="submit">生成发布包</el-button>
            <span class="publish__hint">操作人：{{ auth.user?.username }}</span>
          </el-form-item>
        </el-form>

        <el-result
          v-if="result"
          icon="success"
          :title="`已发布 ${result.version}`"
          :sub-title="`${result.docs} 篇文档 · ${result.file}`"
        >
          <template #extra>
            <div class="publish__result">
              <p class="text-mono">sha256: {{ result.sha256 }}</p>
              <a class="publish__download" :href="`/api${result.download_url}`" download>
                下载 {{ result.file }}
              </a>
            </div>
          </template>
        </el-result>
      </div>
    </section>
  </div>
</template>

<style scoped>
.publish {
  padding: var(--sp-6);
  max-width: 980px;
  margin: 0 auto;
}

.publish__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: var(--sp-5);
}

.publish__title {
  margin: 0 0 4px;
  font-size: var(--fs-xl);
}

.publish__desc {
  margin: 0;
  color: var(--ink-500);
  font-size: var(--fs-sm);
}

.publish__form {
  max-width: 640px;
}

.publish__hint {
  margin-left: var(--sp-3);
  color: var(--ink-400);
  font-size: var(--fs-xs);
}

.publish__result {
  text-align: left;
  font-size: var(--fs-sm);
  color: var(--ink-500);
}

.publish__download {
  display: inline-block;
  margin-top: var(--sp-2);
  color: var(--brand-600);
}
</style>
