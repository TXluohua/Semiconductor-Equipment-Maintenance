<script setup lang="ts">
/**
 * 登录页（最小登录）。
 *
 * 登录成功后回到 `redirect` 指向的页面；没有就回问答页。
 * 错误信息直接展示后端 message（用户名/密码错误不区分，避免账号枚举）。
 */
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { useAuthStore } from '@/stores/auth'
import { humanizeError } from '@/api/http'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const username = ref('')
const password = ref('')
const submitting = ref(false)

async function submit(): Promise<void> {
  if (!username.value.trim() || !password.value) {
    ElMessage.warning('请输入用户名与密码')
    return
  }
  submitting.value = true
  try {
    await auth.login(username.value.trim(), password.value)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/chat'
    ElMessage.success(`欢迎，${auth.user?.username ?? ''}`)
    await router.replace(redirect)
  } catch (error) {
    ElMessage.error(humanizeError(error))
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="login">
    <div class="login__card">
      <h1 class="login__title">半导体设备智能运维知识服务平台</h1>
      <p class="login__desc">请使用管理员分配的账号登录</p>

      <el-form @submit.prevent="submit">
        <el-form-item>
          <el-input v-model="username" placeholder="用户名" autocomplete="username" size="large" />
        </el-form-item>
        <el-form-item>
          <el-input
            v-model="password"
            type="password"
            placeholder="密码"
            autocomplete="current-password"
            size="large"
            show-password
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-button
          type="primary"
          size="large"
          class="login__submit"
          :loading="submitting"
          @click="submit"
        >
          登录
        </el-button>
      </el-form>

      <p class="login__hint">
        没有账号？由管理员执行 <code>python scripts/create_user.py --username &lt;用户名&gt;</code>
      </p>
    </div>
  </div>
</template>

<style scoped>
.login {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100vh;
  background: var(--surface-1);
}

.login__card {
  width: 360px;
  padding: var(--sp-8);
  background: var(--surface-2);
  border: 1px solid var(--line-1);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
}

.login__title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-lg);
  color: var(--ink-900);
}

.login__desc {
  margin: 0 0 var(--sp-6);
  font-size: var(--fs-sm);
  color: var(--ink-500);
}

.login__submit {
  width: 100%;
}

.login__hint {
  margin: var(--sp-5) 0 0;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--ink-400);
}

.login__hint code {
  color: var(--ink-600);
}
</style>
