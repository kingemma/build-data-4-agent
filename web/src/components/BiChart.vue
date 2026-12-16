<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { BiResultRow } from '../api/client'

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
])

const props = withDefaults(
  defineProps<{
    rows: BiResultRow[]
    dimensions: string[]
    chartType: string
    height?: number
  }>(),
  { height: 300 },
)

const chartElement = ref<HTMLDivElement | null>(null)
let instance: echarts.ECharts | null = null

function labels(): string[] {
  return props.rows.map((row) => {
    const parts = props.dimensions.map((dimension) => row.group[dimension] ?? 'null')
    return parts.length ? parts.join(' / ') : '全部'
  })
}

function render(): void {
  if (!instance) return
  const values = props.rows.map((row) => row.value)
  const names = labels()
  const chartType = props.chartType === 'line' || props.chartType === 'pie'
    ? props.chartType
    : 'bar'
  if (chartType === 'pie') {
    instance.setOption(
      {
        tooltip: { trigger: 'item' },
        legend: { bottom: 0 },
        series: [
          {
            type: 'pie',
            radius: ['35%', '65%'],
            data: names.map((name, index) => ({ name, value: values[index] })),
          },
        ],
      },
      true,
    )
    return
  }
  instance.setOption(
    {
      tooltip: { trigger: 'axis' },
      grid: { left: 48, right: 24, top: 24, bottom: 48 },
      xAxis: { type: 'category', data: names, axisLabel: { rotate: names.length > 6 ? 30 : 0 } },
      yAxis: { type: 'value' },
      series: [
        {
          type: chartType,
          data: values,
          smooth: chartType === 'line',
          itemStyle: { color: chartType === 'line' ? '#67c23a' : '#409eff' },
        },
      ],
    },
    true,
  )
}

function resize(): void {
  instance?.resize()
}

onMounted(() => {
  if (chartElement.value) {
    instance = echarts.init(chartElement.value)
    render()
  }
  window.addEventListener('resize', resize)
})

watch(
  () => [props.rows, props.dimensions, props.chartType],
  render,
  { deep: true },
)

onBeforeUnmount(() => {
  window.removeEventListener('resize', resize)
  instance?.dispose()
  instance = null
})
</script>

<template>
  <div ref="chartElement" :style="{ height: `${height}px`, width: '100%' }"></div>
</template>
