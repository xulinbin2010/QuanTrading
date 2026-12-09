import { useEffect, useMemo, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { HoverTip, TipHintIcon } from './HoverTip'

export type FearGreedRating = 'extreme fear' | 'fear' | 'neutral' | 'greed' | 'extreme greed'

export interface FearGreedData {
  available: boolean
  score?: number
  rating?: FearGreedRating
  label?: string
  timestamp?: string
  previous_close?: number | null
  previous_close_label?: string
  previous_1_week?: number | null
  previous_1_week_label?: string
  previous_1_month?: number | null
  previous_1_month_label?: string
  previous_1_year?: number | null
  previous_1_year_label?: string
  history?: Array<{ date: string; score: number; rating: string; label?: string }>
  source?: string
  source_url?: string
  is_stale?: boolean
  stale_reason?: string
  error?: string
  updated_at?: string
}

const SEGMENTS: Array<{
  rating: FearGreedRating
  label: string
  from: number
  to: number
  color: string
  textCls: string
  badgeCls: string
}> = [
  {
    rating: 'extreme fear',
    label: '极度恐惧',
    from: 0,
    to: 25,
    color: '#ef4444',
    textCls: 'text-red-400',
    badgeCls: 'bg-red-900/40 text-red-300 border-red-700/60',
  },
  {
    rating: 'fear',
    label: '恐惧',
    from: 25,
    to: 45,
    color: '#f97316',
    textCls: 'text-orange-400',
    badgeCls: 'bg-orange-900/40 text-orange-300 border-orange-700/60',
  },
  {
    rating: 'neutral',
    label: '中性',
    from: 45,
    to: 55,
    color: '#eab308',
    textCls: 'text-amber-400',
    badgeCls: 'bg-amber-900/40 text-amber-300 border-amber-700/60',
  },
  {
    rating: 'greed',
    label: '贪婪',
    from: 55,
    to: 75,
    color: '#22c55e',
    textCls: 'text-green-400',
    badgeCls: 'bg-green-900/40 text-green-300 border-green-700/60',
  },
  {
    rating: 'extreme greed',
    label: '极度贪婪',
    from: 75,
    to: 100,
    color: '#10b981',
    textCls: 'text-emerald-400',
    badgeCls: 'bg-emerald-900/40 text-emerald-300 border-emerald-700/60',
  },
]

const TICKS = [0, 25, 45, 55, 75, 100]

function segmentForScore(score: number | null | undefined) {
  if (score == null || !Number.isFinite(score)) return SEGMENTS[2]
  if (score < 25) return SEGMENTS[0]
  if (score < 45) return SEGMENTS[1]
  if (score <= 55) return SEGMENTS[2]
  if (score <= 75) return SEGMENTS[3]
  return SEGMENTS[4]
}

function polar(cx: number, cy: number, r: number, deg: number) {
  const rad = (deg * Math.PI) / 180
  return {
    x: cx + r * Math.cos(rad),
    y: cy - r * Math.sin(rad),
  }
}

function arcPath(cx: number, cy: number, r: number, startDeg: number, endDeg: number) {
  const start = polar(cx, cy, r, startDeg)
  const end = polar(cx, cy, r, endDeg)
  const largeArc = Math.abs(startDeg - endDeg) > 180 ? 1 : 0
  // sweep=1 表示顺时针（从左侧 180° 经过顶部 90° 到右侧 0°）
  return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${end.x.toFixed(2)} ${end.y.toFixed(2)}`
}

export default function FearGreedGauge({
  data,
}: {
  data?: FearGreedData | null
}) {
  const [themeClass, setThemeClass] = useState(() => document.documentElement.className)
  useEffect(() => {
    const obs = new MutationObserver(() => setThemeClass(document.documentElement.className))
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
    return () => obs.disconnect()
  }, [])

  const chartColors = useMemo(() => {
    const cs = getComputedStyle(document.documentElement)
    return {
      axis: cs.getPropertyValue('--color-slate-400').trim() || '#94a3b8',
      grid: cs.getPropertyValue('--color-slate-700').trim() || '#334155',
      border: cs.getPropertyValue('--color-slate-600').trim() || '#475569',
      needle: cs.getPropertyValue('--color-slate-100').trim() || '#f1f5f9',
      pivotInner: cs.getPropertyValue('--color-slate-800').trim() || '#1e293b',
    }
  }, [themeClass])

  const score = data?.available && typeof data.score === 'number' ? Math.max(0, Math.min(100, data.score)) : null
  const activeSeg = segmentForScore(score)
  const history = data?.history ?? []

  // 半圆弧几何参数
  const cx = 180
  const cy = 154
  const R = 114
  const gapDeg = 1.4
  const needleDeg = score != null ? 180 - score * 1.8 : 90
  const tipPt = polar(cx, cy, R - 14, needleDeg)
  const baseLeft = polar(cx, cy, 8, needleDeg + 90)
  const baseRight = polar(cx, cy, 8, needleDeg - 90)

  const historyOption = useMemo(() => {
    if (!history.length) return null
    return {
      backgroundColor: 'transparent',
      grid: { left: 34, right: 14, top: 14, bottom: 24 },
      tooltip: {
        trigger: 'axis',
        formatter: (params: any) => {
          const item = Array.isArray(params) ? params[0] : params
          if (!item) return ''
          const pt = history[item.dataIndex]
          return `${pt.date}<br/>情绪分：<b>${pt.score}</b>（${pt.label || pt.rating}）`
        },
      },
      xAxis: {
        type: 'category',
        data: history.map(h => h.date.slice(5)),
        axisLabel: { color: chartColors.axis, fontSize: 10, showMaxLabel: true },
        axisLine: { lineStyle: { color: chartColors.border } },
      },
      yAxis: {
        type: 'value',
        min: 0,
        max: 100,
        interval: 25,
        axisLabel: { color: chartColors.axis, fontSize: 10 },
        splitLine: { lineStyle: { color: chartColors.grid, opacity: 0.45 } },
      },
      series: [{
        type: 'line',
        smooth: true,
        showSymbol: false,
        data: history.map(h => h.score),
        lineStyle: { color: activeSeg.color, width: 2 },
        areaStyle: { color: `${activeSeg.color}1f` },
        markLine: {
          symbol: 'none',
          silent: true,
          data: [
            { yAxis: 25, lineStyle: { color: '#ef4444', type: 'dashed', opacity: 0.65 }, label: { show: false } },
            { yAxis: 75, lineStyle: { color: '#10b981', type: 'dashed', opacity: 0.65 }, label: { show: false } },
          ],
        },
      }],
    }
  }, [history, chartColors, activeSeg.color])

  const comparisons = [
    { label: '前收盘', value: data?.previous_close, tag: data?.previous_close_label },
    { label: '1 周前', value: data?.previous_1_week, tag: data?.previous_1_week_label },
    { label: '1 月前', value: data?.previous_1_month, tag: data?.previous_1_month_label },
    { label: '1 年前', value: data?.previous_1_year, tag: data?.previous_1_year_label },
  ]

  const staleByAge =
    data?.timestamp && Date.now() - Date.parse(data.timestamp) > 4 * 24 * 60 * 60 * 1000

  return (
    <section
      aria-labelledby="fear-greed-title"
      className="rounded-xl border border-slate-700 bg-slate-800 p-4 space-y-3"
    >
      {/* 顶栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h2 id="fear-greed-title" className="text-sm font-semibold text-white">
            Fear &amp; Greed Index
          </h2>
          <span className="text-xs text-slate-400">美股市场情绪</span>
          <HoverTip
            title="CNN Fear & Greed Index（0–100）"
            body="综合美股 7 项情绪指标（标普500动量、股价强度、市场广度、看跌/看涨期权比、VIX 波动率、垃圾债需求、避险资产需求）合成。0–25 极度恐惧，25–45 恐惧，45–55 中性，55–75 贪婪，75–100 极度贪婪。仅作整体市场情绪观测，不计入综合灯号权重，也不作为个股买卖信号。"
          >
            <span className="inline-flex items-center cursor-help"><TipHintIcon /></span>
          </HoverTip>
          {(data?.is_stale || staleByAge) && (
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-amber-900/40 text-amber-300 border border-amber-700/60">
              缓存旧档
            </span>
          )}
        </div>

        <div className="flex items-center gap-3 text-xs">
          <a
            href={data?.source_url || 'https://www.cnn.com/markets/fear-and-greed'}
            target="_blank"
            rel="noopener noreferrer"
            className="text-slate-400 hover:text-blue-400 transition-colors"
          >
            CNN ↗
          </a>
        </div>
      </div>

      {data?.available && score != null ? (
        <div className="grid grid-cols-1 lg:grid-cols-[340px_1fr] gap-5 items-center">
          {/* 左侧：官方风格 180° 圆弧形仪表盘 */}
          <div className="flex flex-col items-center">
            <svg
              viewBox="0 0 360 210"
              className="w-full max-w-[330px] select-none"
              role="img"
              aria-label={`CNN 美股恐惧与贪婪指数：${score.toFixed(1)}，${data.label || activeSeg.label}`}
            >
              {/* 5 段官方区间色弧 */}
              {SEGMENTS.map((seg, i) => {
                const startDeg = 180 - seg.from * 1.8 - (i === 0 ? 0 : gapDeg / 2)
                const endDeg = 180 - seg.to * 1.8 + (i === SEGMENTS.length - 1 ? 0 : gapDeg / 2)
                const isActive = seg.rating === activeSeg.rating
                return (
                  <path
                    key={seg.rating}
                    d={arcPath(cx, cy, R, startDeg, endDeg)}
                    fill="none"
                    stroke={seg.color}
                    strokeWidth={isActive ? 24 : 20}
                    strokeLinecap="butt"
                    opacity={isActive ? 1 : 0.36}
                  />
                )
              })}

              {/* 刻度标签：0 / 25 / 45 / 55 / 75 / 100 */}
              {TICKS.map(val => {
                const deg = 180 - val * 1.8
                const pt = polar(cx, cy, R + 22, deg)
                return (
                  <text
                    key={val}
                    x={pt.x}
                    y={pt.y + 3}
                    textAnchor="middle"
                    fontSize="10.5"
                    fill={chartColors.axis}
                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                  >
                    {val}
                  </text>
                )
              })}

              {/* 指针（置于中心圆盘下方，任意角度绝不遮挡数字与文字） */}
              <polygon
                points={`${tipPt.x.toFixed(1)},${tipPt.y.toFixed(1)} ${baseLeft.x.toFixed(1)},${baseLeft.y.toFixed(1)} ${baseRight.x.toFixed(1)},${baseRight.y.toFixed(1)}`}
                fill={chartColors.needle}
              />

              {/* 官方风格中心圆盘 + 分数与评级 */}
              <circle
                cx={cx}
                cy={cy}
                r="34"
                fill={chartColors.pivotInner}
                stroke={activeSeg.color}
                strokeWidth="2.5"
              />
              <text
                x={cx}
                y={cy + 10}
                textAnchor="middle"
                fontSize="30"
                fontWeight="700"
                fill={activeSeg.color}
                fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
              >
                {Math.round(score)}
              </text>
              <text
                x={cx}
                y={cy + 52}
                textAnchor="middle"
                fontSize="13.5"
                fontWeight="600"
                fill={chartColors.needle}
              >
                {data.label || activeSeg.label}
              </text>
            </svg>

            {/* 5 段区间色块图例 */}
            <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 text-[11px] text-slate-400 -mt-1">
              {SEGMENTS.map(seg => (
                <span
                  key={seg.rating}
                  className={`inline-flex items-center gap-1 ${
                    seg.rating === activeSeg.rating ? 'text-slate-100 font-medium' : ''
                  }`}
                >
                  <span className="w-2 h-2 rounded-full" style={{ backgroundColor: seg.color }} />
                  {seg.label}
                </span>
              ))}
            </div>
          </div>

          {/* 右侧：历史对照 4 格 + 近 90 日情绪走势 */}
          <div className="space-y-3 min-w-0">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              {comparisons.map(item => {
                const seg = segmentForScore(item.value)
                return (
                  <div
                    key={item.label}
                    className="rounded-lg border border-slate-700/80 bg-slate-900/40 px-3 py-2"
                  >
                    <div className="text-[11px] text-slate-400">{item.label}</div>
                    <div className="flex items-baseline justify-between gap-1.5 mt-1">
                      <span className={`text-lg font-mono font-semibold ${item.value != null ? seg.textCls : 'text-slate-500'}`}>
                        {item.value != null ? Math.round(item.value) : '—'}
                      </span>
                      {item.tag && (
                        <span className={`text-[10px] px-1.5 py-0.5 rounded border ${seg.badgeCls}`}>
                          {item.tag}
                        </span>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>

            {historyOption && (
              <div className="rounded-lg border border-slate-700/70 bg-slate-900/30 px-2 pt-2 pb-1">
                <div className="flex items-center justify-between px-2 text-[11px] text-slate-400">
                  <span>近 90 日情绪走势</span>
                  <span className="font-mono">当前 {score.toFixed(1)} / 100</span>
                </div>
                <ReactECharts option={historyOption} style={{ height: 136 }} notMerge />
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="py-6 text-center text-sm text-slate-400">
          {data?.error || '情绪快照尚未生成，请前往「任务调度」运行「风险快照预热」'}
        </div>
      )}
    </section>
  )
}
