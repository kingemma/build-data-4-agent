<script setup lang="ts">
import { ref } from 'vue'
import {
  ElButton,
  ElCard,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
  ElTabPane,
  ElTabs,
} from 'element-plus'
import { isOidcConfigured, loginWithOidc, loginWithPassword } from '../auth'

const username = ref('')
const password = ref('')
const loading = ref(false)
const oidcConfigured = isOidcConfigured()

async function submitPassword(): Promise<void> {
  loading.value = true
  try {
    await loginWithPassword(username.value, password.value)
    window.location.assign('/')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '登录失败')
  } finally {
    loading.value = false
  }
}

async function startOidc(): Promise<void> {
  if (!oidcConfigured) {
    ElMessage.warning('企业 OIDC 未配置，请使用用户名密码登录')
    return
  }
  try {
    await loginWithOidc()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'OIDC 登录失败')
  }
}
</script>

<template>
  <el-card class="login-card">
    <h2>登录领域数据工程化平台</h2>
    <p>支持本地用户名密码与企业 OIDC 两种登录方式。</p>
    <el-tabs>
      <el-tab-pane label="用户名密码">
        <el-form label-position="top" @submit.prevent="submitPassword">
          <el-form-item label="用户名">
            <el-input v-model="username" autocomplete="username" />
          </el-form-item>
          <el-form-item label="密码">
            <el-input
              v-model="password"
              type="password"
              autocomplete="current-password"
              show-password
            />
          </el-form-item>
          <el-button type="primary" native-type="submit" :loading="loading">
            登录
          </el-button>
        </el-form>
      </el-tab-pane>
      <el-tab-pane label="企业 OIDC">
        <p v-if="oidcConfigured">
          将跳转到统一身份认证页面完成登录与授权，平台不保存您的凭据。
        </p>
        <p v-else class="oidc-hint">
          企业 OIDC 未配置，请使用用户名密码登录。
        </p>
        <el-button type="primary" :disabled="!oidcConfigured" @click="startOidc">
          使用企业账号登录
        </el-button>
      </el-tab-pane>
    </el-tabs>
  </el-card>
</template>

<style scoped>
.login-card {
  max-width: 480px;
  margin: 12vh auto;
}

.oidc-hint {
  color: var(--el-text-color-secondary);
}
</style>
