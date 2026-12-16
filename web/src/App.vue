<script setup lang="ts">
import { computed } from 'vue'
import { RouterView, useRouter } from 'vue-router'
import { buildOidcLogoutUrl, isAuthenticated, logout } from './auth'

const router = useRouter()
const authenticated = computed(isAuthenticated)

async function onLogout(): Promise<void> {
  const oidcLogoutUrl = buildOidcLogoutUrl()
  logout()
  if (oidcLogoutUrl) {
    window.location.assign(oidcLogoutUrl)
    return
  }
  await router.push('/login')
}
</script>

<template>
  <el-container class="app-shell">
    <el-aside width="220px">
      <div class="brand">领域数据工程化平台</div>
      <el-menu router :default-active="$route.path">
        <el-menu-item index="/">评测看板</el-menu-item>
        <el-menu-item index="/sources">数据源管理</el-menu-item>
        <el-menu-item index="/semantics">语义层编辑</el-menu-item>
        <el-menu-item index="/policies">权限策略</el-menu-item>
        <el-menu-item index="/assets">资产目录</el-menu-item>
        <el-menu-item index="/volumes">Volume 管理</el-menu-item>
        <el-menu-item index="/retrieval">混合检索</el-menu-item>
        <el-menu-item index="/quality">数据质量</el-menu-item>
        <el-menu-item index="/pipelines">数据管线</el-menu-item>
        <el-menu-item index="/agents">智能体与安全</el-menu-item>
        <el-menu-item index="/bi">BI 问数</el-menu-item>
        <el-menu-item index="/traces">审计与轨迹</el-menu-item>
      </el-menu>
    </el-aside>
    <el-main>
      <div v-if="authenticated" class="top-actions">
        <el-button size="small" @click="onLogout">退出登录</el-button>
      </div>
      <RouterView />
    </el-main>
  </el-container>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
}
.brand {
  padding: 20px 16px;
  font-weight: 600;
}
.top-actions {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 12px;
}
</style>
