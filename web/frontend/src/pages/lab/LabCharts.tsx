import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { LabEquityPoint, LabMarket, LabPortfolioCard } from '../../api/client'
import { useChartTheme } from '../../hooks/useChartTheme'
import { fmtMoney } from '../../utils/format'

export function LabEquityChart({
  points,
  market,
  benchName,
  forwardStartDate,
  hasWarmup,
}: {
  points: LabEquityPoint[]
  market: LabMarket
  benchName: string
  forwardStartDate: string
  hasWarmup: boolean
}) {
  const ref = useRef<HTMLDivElement | null>(null)
  const { isLight, accent, accentAreaTop, accentAreaBottom } = useChartTheme()

  useEffect(() => {
    if (!ref.current) return
    const el = ref.current
    const chart = echarts.init(el)

    const dates = points.map(p => p.date)
    const navs = points.map(p => Number(p.net_liquidation.toFixed(2)))
    const benchs = points.map(p => (p.bench_equity == null ? null : Number(p.bench_equity.toFixed(2))))
    const bulletEnabled = points.some(p => p.bullet_total > 0)
    const bullets = points.map(p => Number(p.bullet_total.toFixed(2)))

    let warmupEndIdx = -1
    for (let i = 0; i < points.length; i++) {
      if (points[i].is_warmup) warmupEndIdx = i
    }
    const forwardIdx = points.findIndex(p => !p.is_warmup && p.date >= forwardStartDate)

    const textColor = isLight ? '#4f5e72' : '#94a3b8'
    const gridColor = isLight ? '#e2e8f0' : '#1e293b'
    const areaWarmupColor = isLight ? 'rgba(148, 163, 184, 0.16)' : 'rgba(148, 163, 184, 0.10)'

    const series: any[] = [
      {
        name: '组合净值',
        type: 'line',
        data: navs,
        showSymbol: false,
        smooth: 0.15,
        lineStyle: { width: 2.5, color: accent },
        itemStyle: { color: accent },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: accentAreaTop },
            { offset: 1, color: accentAreaBottom },
          ]),
        },
        markArea:
          hasWarmup && warmupEndIdx >= 0
            ? {
                silent: true,
                itemStyle: { color: areaWarmupColor },
                label: {
                  show: true,
                  position: 'insideTopLeft',
                  formatter: '历史预热区间',
                  color: textColor,
                  fontSize: 11,
                },
                data: [[{ xAxis: dates[0] }, { xAxis: dates[warmupEndIdx] }]],
              }
            : undefined,
        markLine:
          hasWarmup && forwardIdx >= 0
            ? {
                silent: true,
                symbol: 'none',
                lineStyle: { type: 'dashed', color: isLight ? '#64748b' : '#94a3b8', width: 1.5 },
                label: {
                  formatter: '实盘起点',
                  color: isLight ? '#334155' : '#cbd5e1',
                  fontSize: 11,
                  position: 'insideEndTop',
                },
                data: [{ xAxis: dates[forwardIdx] }],
              }
            : undefined,
      },
      {
        name: `基准 ${benchName}`,
        type: 'line',
        data: benchs,
        showSymbol: false,
        smooth: 0.15,
        lineStyle: { width: 1.8, type: 'dashed', color: isLight ? '#0369a1' : '#38bdf8' },
        itemStyle: { color: isLight ? '#0369a1' : '#38bdf8' },
      },
    ]

    if (bulletEnabled) {
      series.push({
        name: '恐慌子弹账户',
        type: 'line',
        data: bullets,
        showSymbol: false,
        smooth: 0.15,
        lineStyle: { width: 1.6, color: isLight ? '#7e22ce' : '#c084fc' },
        itemStyle: { color: isLight ? '#7e22ce' : '#c084fc' },
      })
    }

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: isLight ? '#ffffff' : '#0f172a',
        borderColor: isLight ? '#cbd5e1' : '#334155',
        textStyle: { color: isLight ? '#0f172a' : '#e2e8f0', fontSize: 12 },
        formatter: (params: any) => {
          if (!Array.isArray(params) || params.length === 0) return ''
          const idx = params[0].dataIndex
          const pt = points[idx]
          const tag = pt?.is_warmup ? ' [预热]' : ' [实盘]'
          const lines = [`<div style="font-weight:600;margin-bottom:4px">${pt?.date}${tag}</div>`]
          for (const item of params) {
            if (item.value == null) continue
            lines.push(
              `<div>${item.marker}${item.seriesName}: <b>${fmtMoney(Number(item.value), market)}</b></div>`,
            )
          }
          if (pt?.regime_state) {
            lines.push(`<div style="color:${textColor};margin-top:2px">大盘状态: ${pt.regime_state.toUpperCase()} · 持仓 ${pt.positions_count} 只</div>`)
          }
          return lines.join('')
        },
      },
      legend: {
        top: 2,
        right: 8,
        textStyle: { color: textColor, fontSize: 12 },
      },
      grid: { left: 68, right: 20, top: 34, bottom: 28 },
      xAxis: {
        type: 'category',
        data: dates,
        axisLine: { lineStyle: { color: gridColor } },
        axisLabel: { color: textColor, fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        scale: true,
        splitLine: { lineStyle: { color: gridColor } },
        axisLabel: {
          color: textColor,
          fontSize: 11,
          formatter: (val: number) => fmtMoney(val, market),
        },
      },
      series,
    })

    const ro = new ResizeObserver(() => chart.resize())
    ro.observe(el)
    return () => {
      ro.disconnect()
      chart.dispose()
    }
  }, [points, market, benchName, forwardStartDate, hasWarmup, isLight, accent, accentAreaTop, accentAreaBottom])

  if (points.length === 0) {
    return (
      <div className="h-64 flex items-center justify-center text-sm text-slate-500 border border-dashed border-slate-700 rounded-lg">
        暂无净值快照（点击右上角「立即推进」开始生成每日净值）
      </div>
    )
  }

  return <div ref={ref} className="w-full h-72" />
}

const COMPARE_COLORS = ['#f97316', '#38bdf8', '#10b981', '#a855f7', '#eab308', '#ef4444']

export function MultiPortfolioCompareChart({
  cards,
  curvesMap,
}: {
  cards: LabPortfolioCard[]
  curvesMap: Record<number, LabEquityPoint[]>
}) {
  const ref = useRef<HTMLDivElement | null>(null)
  const { isLight } = useChartTheme()

  useEffect(() => {
    if (!ref.current) return
    const el = ref.current
    const chart = echarts.init(el)
    const allDates = Array.from(
      new Set(cards.flatMap(c => (curvesMap[c.id] || []).map(p => p.date))),
    ).sort()

    const textColor = isLight ? '#4f5e72' : '#94a3b8'
    const gridColor = isLight ? '#e2e8f0' : '#1e293b'

    const series = cards.map((card, i) => {
      const pts = curvesMap[card.id] || []
      const map = new Map<string, number>()
      const base = pts[0]?.net_liquidation || card.metrics.initial_cash || 1
      for (const p of pts) {
        map.set(p.date, Number((((p.net_liquidation / base) - 1) * 100).toFixed(2)))
      }
      return {
        name: card.name,
        type: 'line',
        connectNulls: true,
        showSymbol: false,
        smooth: 0.15,
        lineStyle: { width: 2, color: COMPARE_COLORS[i % COMPARE_COLORS.length] },
        itemStyle: { color: COMPARE_COLORS[i % COMPARE_COLORS.length] },
        data: allDates.map(d => (map.has(d) ? map.get(d)! : null)),
      }
    })

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: isLight ? '#ffffff' : '#0f172a',
        borderColor: isLight ? '#cbd5e1' : '#334155',
        textStyle: { color: isLight ? '#0f172a' : '#e2e8f0', fontSize: 12 },
        valueFormatter: (val: any) => (val == null ? '—' : `${Number(val) >= 0 ? '+' : ''}${Number(val).toFixed(2)}%`),
      },
      legend: {
        top: 0,
        type: 'scroll',
        textStyle: { color: textColor, fontSize: 12 },
      },
      grid: { left: 56, right: 20, top: 34, bottom: 28 },
      xAxis: {
        type: 'category',
        data: allDates,
        axisLine: { lineStyle: { color: gridColor } },
        axisLabel: { color: textColor, fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        splitLine: { lineStyle: { color: gridColor } },
        axisLabel: {
          color: textColor,
          fontSize: 11,
          formatter: (v: number) => `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`,
        },
      },
      series,
    })

    const ro = new ResizeObserver(() => chart.resize())
    ro.observe(el)
    return () => {
      ro.disconnect()
      chart.dispose()
    }
  }, [cards, curvesMap, isLight])

  const hasAny = cards.some(c => (curvesMap[c.id] || []).length > 0)
  if (!hasAny) {
    return (
      <div className="h-52 flex items-center justify-center text-sm text-slate-500">
        已选组合尚无足够净值快照用于同框对比
      </div>
    )
  }

  return <div ref={ref} className="w-full h-60" />
}
