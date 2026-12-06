<script setup lang="ts">
import { onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { handleOidcCallback } from '../auth'

const router = useRouter()

onMounted(async () => {
  try {
    await handleOidcCallback()
    await router.replace('/')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'OIDC 回调处理失败')
    await router.replace('/login')
  }
})
</script>

<template>
  <div>正在完成登录...</div>
</template>
