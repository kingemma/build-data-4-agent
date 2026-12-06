<script setup lang="ts">
defineProps<{
  label: string
  value: number | null
  milestone: string | null
}>()
</script>

<template>
  <el-card class="metric-card" shadow="hover">
    <template #header>{{ label }}</template>
    <div class="metric-value">
      {{ value === null ? '未评测' : `${(value * 100).toFixed(1)}%` }}
    </div>
    <div class="metric-milestone">{{ milestone ?? '—' }}</div>
  </el-card>
</template>

<style scoped>
.metric-value {
  font-size: 28px;
  font-weight: 600;
}
.metric-milestone {
  color: #909399;
  font-size: 12px;
}
</style>
