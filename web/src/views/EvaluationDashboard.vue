<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { TooltipComponent, GridComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import MetricCard from '../components/MetricCard.vue'
import { useEvaluationStore } from '../stores/useEvaluationStore'

echarts.use([BarChart, TooltipComponent, GridComponent, CanvasRenderer])

const store = useEvaluationStore()
const chartElement = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null

const labels: Record<string, string> = {
  business_qa_accuracy: '业务问答准确率',
  timeseries_anomaly_recall: '时序异常召回率',
  video_key_event_coverage: '视频关键事件覆盖率',
  trajectory_reduction_accuracy: '轨迹归约正确率',
  permission_block_rate: '越权拦截率',
}

function renderChart(): void {
  if (!chart) return
  chart.setOption({
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'value', max: 1, min: 0 },
    yAxis: {
      type: 'category',
      data: store.metrics.map((metric) => labels[metric.name] ?? metric.name),
    },
    series: [
      {
        type: 'bar',
        data: store.metrics.map((metric) => metric.value ?? 0),
        itemStyle: { color: '#409eff' },
      },
    ],
  })
}

onMounted(() => {
  if (chartElement.value) {
    chart = echarts.init(chartElement.value)
    renderChart()
  }
  void store.load()
})

watch(() => store.metrics, renderChart, { deep: true })
</script>

<template>
  <div>
    <h2>评测看板</h2>
    <el-alert
      v-if="store.errorMessage"
      :title="store.errorMessage"
      type="error"
      show-icon
    />
    <el-skeleton v-if="store.isLoading" :rows="4" animated />
    <template v-else>
      <el-row :gutter="16">
        <el-col
          v-for="metric in store.metrics"
          :key="metric.name"
          :xs="24"
          :sm="12"
          :md="8"
        >
          <MetricCard
            :label="labels[metric.name] ?? metric.name"
            :value="metric.value"
            :milestone="metric.milestone"
          />
        </el-col>
      </el-row>
      <el-card class="chart-card">
        <div ref="chartElement" class="chart"></div>
      </el-card>
    </template>
  </div>
</template>

<style scoped>
.metric-card,
.chart-card {
  margin-bottom: 16px;
}
.chart {
  height: 320px;
  width: 100%;
}
</style>
