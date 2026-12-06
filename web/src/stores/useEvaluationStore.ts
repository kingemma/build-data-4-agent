import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { getEvaluations, type MetricSummary } from '../api/client'

export const useEvaluationStore = defineStore('evaluation', () => {
  const metrics = ref<MetricSummary[]>([])
  const isLoading = ref(false)
  const errorMessage = ref('')

  const blockedRate = computed(() => {
    const item = metrics.value.find((metric) => metric.name === 'permission_block_rate')
    return item?.value ?? null
  })

  async function load(): Promise<void> {
    isLoading.value = true
    errorMessage.value = ''
    try {
      const summary = await getEvaluations()
      metrics.value = summary.metrics
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '加载失败'
    } finally {
      isLoading.value = false
    }
  }

  return { metrics, isLoading, errorMessage, blockedRate, load }
})
