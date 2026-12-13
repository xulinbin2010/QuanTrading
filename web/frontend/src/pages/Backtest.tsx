import { useState, useEffect, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import ReactECharts from 'echarts-for-react'
import {
  runBacktest,
  getBacktestStatus,
  getBacktestResult,
  getBacktestHistory,
  deleteBacktestHistoryItem,
  clearBacktestHistory,
  getDataFreshness,
  getFactorRegistry,
  listFactorCombos,
  saveFactorCombo,
  deleteFactorCombo,
  getConfig,
  type BacktestHistoryItem,
  type FactorCombo,
  type PeriodBreakdown,
  type ScanUniverse,
} from '../api/client'
import { useChartTheme } from '../hooks/useChartTheme'
import DatePicker, { dateToStr } from '../components/DatePicker'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'

const US_BT_RULES = [
  '美股客观严格单路 RS 动量回测：纯读取本地 Parquet 行情缓存（零网络秒跑），如需补齐最新数据请前往「任务调度」。',
  '严格 T 日收盘生成信号、T+1 开盘撮合，杜绝前瞻偏差；内置大盘熔断（SPY / VIX / 市场宽度）与 MSS 市场强度自适应。',
  '支持多层风控止损与精简 EMA21 出场模式对比，并可开启 10% 恐慌子弹（SPY）插件；结果内嵌分年度/分季度表现对比表检验跨周期稳健性。',
  '在「高级设置」中覆盖的市值、止损与实验因子仅作用于本次回测，不会改动模拟盘或系统配置。',
]

const UNIVERSES: { key: ScanUniverse; label: string; desc: string }[] = [
  { key: 'sp500+ndx',             label: 'SP500+NDX',  desc: '默认大盘核心池（标普500 + 纳指100）' },
  { key: 'sp500',                 label: 'SP500',      desc: '标普 500 成分股' },
  { key: 'nasdaq100',             label: 'NDX',        desc: '纳斯达克 100 科技成长池' },
  { key: 'russell2000',           label: 'Russell2000', desc: '罗素 2000 小盘成长池' },
  { key: 'sp500+ndx+russell2000', label: '三池合并',    desc: 'SP500 + NDX + Russell2000 全覆盖' },
]

const UNIVERSE_LABEL_MAP: Record<string, string> = Object.fromEntries(
  UNIVERSES.map(u => [u.key, u.label])
)

const PERIODS = [
  { key: '3mo', label: '近3月' },
  { key: '6mo', label: '近6月' },
  { key: '1y',  label: '近1年' },
  { key: '2y',  label: '近2年' },
  { key: '3y',  label: '近3年' },
  { key: '5y',  label: '近5年' },
]

const EXIT_MODES = [
  {
    key: 'legacy' as const,
    label: '多层风控止损',
    title: '多层风控止损（默认）',
    body: '结合固定硬止损、14 日 ATR 自适应止损、3 档分级移动止盈、RS 衰退出场与时间止损，适合追求稳健回撤控制的波段节奏。',
  },
  {
    key: 'simple' as const,
    label: '精简 EMA21',
    title: '精简 EMA21 止损',
    body: '采用 -15% 固定硬止损 + 收盘价连续 2 个交易日跌破 EMA21 趋势线离场，结构简洁、让强势趋势股更充分奔跑。',
  },
]

const STOP_TIPS: Record<string, string> = {
  stop_loss_pct: '单笔持仓相对买入价的固定硬止损幅度（负数），收盘触发后 T+1 开盘平仓。',
  atr_stop_multiplier: '按买入时 14 日 ATR 波动率计算动态止损距离（倍数越大容忍波动越宽）。',
  atr_stop_floor: 'ATR 动态止损的最深下限保护，防止高波动股止损过宽。',
  trail_stop_activate_pct: '持仓浮盈达到该比例后激活移动止盈跟踪（第 1 档）。',
  trail_stop_pct: '第 1 档移动止盈触发线：从持仓最高点回撤超过该比例时止盈出场。',
  trail_stop_tier1_threshold: '浮盈进一步超过第 2 档门槛后，切换为更紧/更稳的第 2 档回撤保护。',
  trail_stop_tier1_pct: '第 2 档移动止盈的最高点回撤触发线。',
  trail_stop_tier2_threshold: '浮盈突破第 3 档高盈利门槛后启用的最终锁利档位。',
  trail_stop_tier2_pct: '第 3 档移动止盈的最高点回撤触发线。',
  rs_decay_enabled: '开启后，当持仓股相对 SPY 的 RS 动量显著衰退且已有一定浮盈时提前落袋。',
  rs_decay_threshold: '触发 RS 衰退出场的 RS 相对强度下限阈值。',
  rs_decay_min_profit: '仅当持仓浮盈不低于该比例时才允许 RS 衰退止盈（避免小亏割肉）。',
  time_stop_days: '持仓达到指定交易日后仍未跑出最低预期收益，则触发时间止损释放槽位。',
  time_stop_min_return: '时间止损考核的最低收益率门槛，到期低于该收益则平仓换股。',
}

const STOP_PARAM_DEFS = [
  { key: 'stop_loss_pct',              cfgKey: 'STOP_LOSS_PCT',              label: '硬止损',           type: 'pct' },
  { key: 'atr_stop_multiplier',        cfgKey: 'ATR_STOP_MULTIPLIER',        label: 'ATR止损倍数',      type: 'float' },
  { key: 'atr_stop_floor',             cfgKey: 'ATR_STOP_FLOOR',             label: 'ATR止损下限',      type: 'pct' },
  { key: 'trail_stop_activate_pct',    cfgKey: 'TRAIL_STOP_ACTIVATE_PCT',    label: '移动止损激活',     type: 'pct' },
  { key: 'trail_stop_pct',             cfgKey: 'TRAIL_STOP_PCT',             label: '移动止损触发',     type: 'pct' },
  { key: 'trail_stop_tier1_threshold', cfgKey: 'TRAIL_STOP_TIER1_THRESHOLD', label: '第2档激活门槛',    type: 'pct' },
  { key: 'trail_stop_tier1_pct',       cfgKey: 'TRAIL_STOP_TIER1_PCT',       label: '第2档触发线',      type: 'pct' },
  { key: 'trail_stop_tier2_threshold', cfgKey: 'TRAIL_STOP_TIER2_THRESHOLD', label: '第3档激活门槛',    type: 'pct' },
  { key: 'trail_stop_tier2_pct',       cfgKey: 'TRAIL_STOP_TIER2_PCT',       label: '第3档触发线',      type: 'pct' },
  { key: 'rs_decay_enabled',           cfgKey: 'RS_DECAY_ENABLED',           label: 'RS衰退出场',       type: 'bool' },
  { key: 'rs_decay_threshold',         cfgKey: 'RS_DECAY_THRESHOLD',         label: 'RS衰退阈值',       type: 'pct' },
  { key: 'rs_decay_min_profit',        cfgKey: 'RS_DECAY_MIN_PROFIT',        label: 'RS衰退最低浮盈',   type: 'pct' },
  { key: 'time_stop_days',             cfgKey: 'TIME_STOP_DAYS',             label: '时间止损（天）',   type: 'int' },
  { key: 'time_stop_min_return',       cfgKey: 'TIME_STOP_MIN_RETURN',       label: '时间止损最低盈利', type: 'pct' },
] as const

const CATEGORY_LABELS: Record<string, string> = {
  momentum: '动量', volume: '成交量', trend: '趋势', growth: '成长', quality: '质量', value: '估值',
}

function pct(v: number | null | undefined, digits = 1) {
  if (v == null || !Number.isFinite(v)) return '-'
  return (v >= 0 ? '+' : '') + (v * 100).toFixed(digits) + '%'
}

function fmtUsd(v: number | null | undefined) {
  if (v == null || !Number.isFinite(v)) return '-'
  const abs = Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 })
  return v < 0 ? `-$${abs}` : `$${abs}`
}

function fmtSignedUsd(v: number | null | undefined) {
  if (v == null || !Number.isFinite(v)) return '-'
  const abs = Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 })
  return `${v >= 0 ? '+' : '-'}$${abs}`
}

function exportTradesCsv(universe: string, btStart: string, btEnd: string, trades: any[]) {
  const headers = ['代码', '账户层', '买入日', '卖出日', '持仓天', '股数', '买入价', '卖出价', '收益率', '盈亏($)', '原因']
  const rows = trades.map(t => [
    t.symbol,
    t.sleeve === 'bullet' ? '恐慌子弹' : '主策略',
    t.entry_date ?? '',
    t.exit_date ?? '',
    t.days_held != null ? String(t.days_held) : '',
    t.qty != null ? String(t.qty) : '',
    t.entry_price != null ? Number(t.entry_price).toFixed(2) : '',
    t.exit_price != null ? Number(t.exit_price).toFixed(2) : '',
    t.return != null ? `${(t.return * 100).toFixed(2)}%` : '',
    t.pnl != null ? Number(t.pnl).toFixed(2) : '',
    String(t.exit_reason ?? '').replace(/"/g, '""'),
  ])
  const csv = [headers, ...rows].map(r => r.map(c => `"${c}"`).join(',')).join('\n')
  const blob = new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `us_backtest_${universe}_${btStart}_${btEnd}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

function SummaryCard({ label, value, color, tip, sub }: {
  label: string
  value: string
  color?: string
  tip?: string
  sub?: string
}) {
  return (
    <div className="bg-slate-700/50 rounded-lg p-3 border border-slate-600/50">
      <div className="text-xs text-slate-400 mb-1">
        {tip ? (
          <HoverTip title={label} body={tip} align="left">
            <span className="inline-flex items-center cursor-help">
              {label}
              <TipHintIcon />
            </span>
          </HoverTip>
        ) : (
          label
        )}
      </div>
      <div className={`text-base font-semibold ${color ?? 'text-white'}`}>{value}</div>
      {sub && <div className="text-[11px] text-slate-400 mt-0.5 truncate">{sub}</div>}
    </div>
  )
}

function EquityChart({ data }: { data: { date: string; equity: number; spy_equity: number }[] }) {
  const ct = useChartTheme()
  const chartColors = useMemo(() => {
    const cs = getComputedStyle(document.documentElement)
    return {
      axis: ct.axis,
      grid: cs.getPropertyValue('--color-slate-700').trim() || ct.grid,
      border: ct.border,
      tooltipBg: ct.tooltipBg,
      tooltipBorder: ct.tooltipBorder,
      tooltipText: ct.tooltipText,
      strategy: ct.isLight ? '#ea580c' : '#f97316',
      spy: ct.isLight ? '#64748b' : '#94a3b8',
    }
  }, [ct])

  if (!data.length) return null
  const option = {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: chartColors.tooltipBg,
      borderColor: chartColors.tooltipBorder,
      textStyle: { color: chartColors.tooltipText, fontSize: 12 },
    },
    legend: { data: ['策略净值', 'SPY'], textStyle: { color: chartColors.axis }, top: 0 },
    grid: { left: 64, right: 20, top: 32, bottom: 38 },
    xAxis: {
      type: 'category',
      data: data.map(d => d.date),
      axisLabel: { color: chartColors.axis, fontSize: 10 },
      axisLine: { lineStyle: { color: chartColors.border } },
    },
    yAxis: {
      scale: true,
      axisLabel: {
        color: chartColors.axis,
        fontSize: 10,
        formatter: (v: number) => '$' + (v / 1000).toFixed(0) + 'K',
      },
      splitLine: { lineStyle: { color: chartColors.grid } },
    },
    series: [
      {
        name: '策略净值',
        type: 'line',
        smooth: true,
        symbol: 'none',
        data: data.map(d => d.equity),
        lineStyle: { color: chartColors.strategy, width: 2 },
        itemStyle: { color: chartColors.strategy },
      },
      {
        name: 'SPY',
        type: 'line',
        smooth: true,
        symbol: 'none',
        data: data.map(d => d.spy_equity),
        lineStyle: { color: chartColors.spy, width: 1.5, type: 'dashed' },
        itemStyle: { color: chartColors.spy },
      },
    ],
  }
  return <ReactECharts option={option} style={{ height: 290 }} notMerge />
}

function PeriodBreakdownCard({ breakdown }: { breakdown?: PeriodBreakdown | null }) {
  if (!breakdown || !breakdown.rows?.length) return null
  const { granularity, rows, summary } = breakdown
  const isYear = granularity === 'year'
  const unit = isYear ? '年份' : '季度'

  return (
    <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
      <div className="px-4 py-3 border-b border-slate-700 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <span className="text-sm font-medium text-slate-200">
            {isYear ? '分年度表现对比' : '分季度表现对比'}
          </span>
          <HoverTip
            title={isYear ? '分年度稳健性检验' : '分季度阶段拆解'}
            body={
              isYear
                ? '将本次连续回测按自然年拆解，直接观察策略在不同牛熊年份的收益、超额收益（Alpha）、Sharpe 与最大回撤一致性，无需重复切窗口跑 Walk-Forward。'
                : '本次回测在单个自然年内，系统自动按季度拆分展示阶段收益、超额收益与回撤表现；选择「近2年 / 近3年 / 近5年」即可查看完整分年度对比。'
            }
            align="left"
          >
            <TipHintIcon />
          </HoverTip>
        </div>

        {summary && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              className={`px-2 py-0.5 rounded border font-medium ${
                summary.positive_return_pct >= 0.7
                  ? 'bg-emerald-900/40 text-emerald-300 border-emerald-800/70'
                  : summary.positive_return_pct >= 0.5
                    ? 'bg-amber-900/30 text-amber-300 border-amber-800/70'
                    : 'bg-red-900/30 text-red-300 border-red-800/70'
              }`}
            >
              盈利{unit} {summary.positive_return_count}/{summary.total_periods} ({Math.round(summary.positive_return_pct * 100)}%)
            </span>
            <span
              className={`px-2 py-0.5 rounded border font-medium ${
                summary.beat_bench_pct >= 0.6
                  ? 'bg-emerald-900/40 text-emerald-300 border-emerald-800/70'
                  : summary.beat_bench_pct >= 0.4
                    ? 'bg-sky-900/40 text-sky-300 border-sky-800/70'
                    : 'bg-amber-900/30 text-amber-300 border-amber-800/70'
              }`}
            >
              跑赢 SPY {summary.beat_bench_count}/{summary.total_periods} ({Math.round(summary.beat_bench_pct * 100)}%)
            </span>
            <span className="px-2 py-0.5 rounded border bg-slate-900/60 border-slate-700 text-slate-300 font-mono">
              最佳 {summary.best_period} ({pct(summary.best_return)}) · 最差 {summary.worst_period} ({pct(summary.worst_return)})
            </span>
          </div>
        )}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-slate-400 border-b border-slate-700 bg-slate-900/30">
              {[isYear ? '年份' : '季度', '交易日', '策略收益', 'SPY 同期', '超额收益', 'Sharpe', '最大回撤', '平仓笔数', '胜率'].map(h => (
                <th key={h} className="px-3 py-2 text-left font-medium whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-700/50">
            {rows.map(r => (
              <tr key={r.label} className="hover:bg-slate-700/30">
                <td className="px-3 py-2 whitespace-nowrap">
                  <span className="font-mono font-medium text-slate-100">{r.label}</span>
                  {r.is_partial && (
                    <span className="ml-1.5 text-[11px] text-slate-400 font-mono">
                      ({r.start_date.slice(5)}~{r.end_date.slice(5)})
                    </span>
                  )}
                </td>
                <td className="px-3 py-2 font-mono text-slate-400">{r.trading_days}</td>
                <td className={`px-3 py-2 font-mono font-medium ${r.strategy_return >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                  {pct(r.strategy_return)}
                </td>
                <td className={`px-3 py-2 font-mono ${r.spy_return >= 0 ? 'text-slate-300' : 'text-red-400'}`}>
                  {pct(r.spy_return)}
                </td>
                <td className={`px-3 py-2 font-mono font-medium ${r.excess_return >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                  {pct(r.excess_return)}
                </td>
                <td className={`px-3 py-2 font-mono ${
                  r.sharpe == null ? 'text-slate-500'
                    : r.sharpe >= 1.0 ? 'text-emerald-400'
                    : r.sharpe >= 0 ? 'text-slate-300'
                    : 'text-red-400'
                }`}>
                  {r.sharpe != null ? r.sharpe.toFixed(2) : '-'}
                </td>
                <td className="px-3 py-2 font-mono text-red-400">{pct(r.max_drawdown)}</td>
                <td className="px-3 py-2 font-mono text-slate-300">{r.trades}</td>
                <td className="px-3 py-2 font-mono text-slate-300">
                  {r.win_rate != null ? `${(r.win_rate * 100).toFixed(0)}%` : '-'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function BacktestResult({ taskId, onCompleted }: { taskId: string; onCompleted?: () => void }) {
  const { data: status } = useQuery({
    queryKey: ['bt-status', taskId],
    queryFn: () => getBacktestStatus(taskId),
    refetchInterval: q => (q.state.data?.status === 'running' || q.state.data?.status === 'pending' ? 1500 : false),
  })

  useEffect(() => {
    if (status?.status === 'completed' || status?.status === 'failed') {
      onCompleted?.()
    }
  }, [status?.status, onCompleted])

  const { data: result } = useQuery({
    queryKey: ['bt-result', taskId],
    queryFn: () => getBacktestResult(taskId),
    enabled: status?.status === 'completed',
  })

  if (status?.status === 'failed') {
    return (
      <div className="bg-red-900/30 border border-red-800 rounded-lg p-4 text-red-300 text-sm">
        {status.error ?? '回测失败'}
      </div>
    )
  }

  if (status?.status !== 'completed' || !result) {
    return (
      <div className="bg-slate-800 rounded-lg border border-slate-700 p-8 text-center">
        <div className="text-slate-300 text-sm mb-2">美股回测执行中（纯本地缓存计算）...</div>
        <div className="w-48 h-1.5 bg-slate-700 rounded-full mx-auto overflow-hidden">
          <div className="h-full bg-blue-500 rounded-full animate-pulse w-3/4" />
        </div>
      </div>
    )
  }

  const s = result.summary
  const trades: any[] = result.trades ?? []
  const wins = trades.filter((t: any) => t.pnl > 0)
  const avgDays = s.avg_hold_days != null
    ? s.avg_hold_days
    : trades.length
      ? Math.round(trades.reduce((acc, t) => acc + (Number(t.days_held) || 0), 0) / trades.length)
      : 0
  const poolLabel = UNIVERSE_LABEL_MAP[s.universe] ?? s.universe
  const exitLabel = s.exit_mode === 'simple' ? '精简 EMA21' : '多层风控止损'

  return (
    <div className="space-y-4">
      {/* 10 格摘要指标卡（对齐 CNBacktest 5 列布局） */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <SummaryCard label="总收益率" value={pct(s.total_return)} color={s.total_return >= 0 ? 'text-emerald-400' : 'text-red-400'} />
        <SummaryCard label="年化收益" value={pct(s.annual_return)} color={s.annual_return >= 0 ? 'text-emerald-400' : 'text-red-400'} />
        <SummaryCard label="超额收益 vs SPY" value={pct(s.excess_return)} color={s.excess_return >= 0 ? 'text-emerald-400' : 'text-red-400'} />
        <SummaryCard label="SPY 同期" value={pct(s.spy_return)} />
        <SummaryCard
          label="Sharpe"
          value={Number(s.sharpe ?? 0).toFixed(2)}
          tip="年化夏普比率（严格按实际回测区间日收益率计算），通常 > 1.0 较优。"
        />
        <SummaryCard
          label="最大回撤"
          value={pct(s.max_drawdown)}
          color="text-red-400"
          tip="实际回测区间内净值从阶段最高点到后续最低点的最大跌幅。"
        />
        <SummaryCard label="胜率" value={s.win_rate != null ? `${(s.win_rate * 100).toFixed(1)}%` : '-'} />
        <SummaryCard label="交易笔数" value={`${s.total_trades} 笔`} sub={`均持 ${avgDays} 天`} />
        <SummaryCard
          label="大盘熔断 / 限仓"
          value={`${s.spy_brake_days ?? 0} / ${s.vix_brake_days ?? 0} / ${s.breadth_cap_days ?? 0} 天`}
          sub="SPY急跌 / VIX恐慌 / 宽度限仓"
          tip="回测期间触发 SPY 20 日急跌熔断、^VIX 高位恐慌熔断以及市场宽度不足限仓的交易日数。"
        />
        <SummaryCard
          label="最终净值"
          value={fmtUsd(s.final_equity)}
          sub={`初始 ${fmtUsd(s.initial_cash)} · 佣金 ${fmtUsd(s.total_commission)}`}
        />
      </div>

      {s.bullet_enabled && (
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 rounded-lg bg-purple-900/30 border border-purple-800/70 text-xs">
          <span className="font-medium text-purple-300">
            恐慌子弹 10% (SPY) 插件已启用：主策略按 90% 净值分配
          </span>
          <span className="text-slate-200 font-mono">
            子弹买入 {s.bullet_trades ?? 0} 笔 · 已实现盈亏 {fmtSignedUsd(s.bullet_realized_pnl ?? 0)}
          </span>
        </div>
      )}

      {/* 净值曲线 */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex flex-wrap items-center gap-2 text-sm text-slate-200 font-medium">
            <span>
              {poolLabel}
              {s.universe_count ? `（${s.universe_count} 只）` : ''} · 净值曲线 vs SPY
            </span>
            <span className="px-2 py-0.5 text-xs rounded bg-slate-700 text-slate-300 border border-slate-600 font-normal">
              {exitLabel}
            </span>
            {s.strategy_id === 'dynamic_factor' && (
              <span className="px-2 py-0.5 text-xs rounded bg-amber-900/30 text-amber-300 border border-amber-800/70 font-normal">
                自定义因子
              </span>
            )}
          </div>
          <div className="text-xs text-slate-400 font-mono">
            {s.bt_start} ~ {s.bt_end}
          </div>
        </div>
        <EquityChart data={result.equity_curve ?? []} />
        <div className="mt-2 text-xs text-slate-400 text-right">
          初始资金：{fmtUsd(s.initial_cash)} → 最终净值：{fmtUsd(s.final_equity)} ｜ 手续费：{fmtUsd(s.total_commission)}
        </div>
      </div>

      {/* 内嵌分年度 / 分季度稳健性表现对比 */}
      <PeriodBreakdownCard breakdown={result.period_breakdown} />

      {/* 交易明细 */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-700 flex items-center justify-between gap-2">
          <div className="text-sm font-medium text-slate-200">
            已平仓交易（{trades.length} 笔，胜 {wins.length} 笔）
          </div>
          {trades.length > 0 && (
            <button
              type="button"
              onClick={() => exportTradesCsv(s.universe || 'us', s.bt_start || '', s.bt_end || '', trades)}
              className="px-2.5 py-1 text-xs rounded border border-slate-600 text-slate-300 hover:border-blue-500 hover:text-blue-400 transition-colors"
            >
              导出 CSV
            </button>
          )}
        </div>
        <div className="overflow-x-auto max-h-72">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-slate-800">
              <tr className="text-slate-400 border-b border-slate-700">
                {['股票', '买入日', '卖出日', '持仓天数', '买入价', '卖出价', '收益率', '盈亏', '原因'].map(h => (
                  <th key={h} className="px-3 py-2 text-left font-medium whitespace-nowrap">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-700/50">
              {trades.map((t: any, i: number) => (
                <tr key={i} className="hover:bg-slate-700/30">
                  <td className="px-3 py-1.5 whitespace-nowrap">
                    <SymbolLink symbol={t.symbol} className="font-mono font-semibold text-white" />
                    {t.sleeve === 'bullet' && (
                      <span className="ml-1.5 px-1.5 py-0.5 text-[10px] rounded bg-purple-900/40 text-purple-300 border border-purple-800/70">
                        子弹
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-1.5 text-slate-400 font-mono">{t.entry_date}</td>
                  <td className="px-3 py-1.5 text-slate-400 font-mono">{t.exit_date}</td>
                  <td className="px-3 py-1.5 text-slate-400 font-mono">{t.days_held != null ? `${t.days_held}天` : '-'}</td>
                  <td className="px-3 py-1.5 font-mono text-slate-300">${Number(t.entry_price).toFixed(2)}</td>
                  <td className="px-3 py-1.5 font-mono text-slate-300">{t.exit_price != null ? `$${Number(t.exit_price).toFixed(2)}` : '-'}</td>
                  <td className={`px-3 py-1.5 font-mono ${t.return >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>{pct(t.return)}</td>
                  <td className={`px-3 py-1.5 font-mono ${t.pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>{fmtSignedUsd(t.pnl)}</td>
                  <td className="px-3 py-1.5 text-slate-400">{t.exit_reason ?? '-'}</td>
                </tr>
              ))}
              {!trades.length && (
                <tr>
                  <td colSpan={9} className="px-4 py-6 text-center text-slate-400">该区间无已平仓交易</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 未平仓持仓 */}
      {result.open_positions?.length > 0 && (
        <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-700 text-sm font-medium text-slate-200">
            期末未平仓持仓（{result.open_positions.length} 只）
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-slate-400 border-b border-slate-700">
                  {['股票', '买入日', '买入价', '现价', '收益率', '浮盈', '持仓天数'].map(h => (
                    <th key={h} className="px-3 py-2 text-left font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-700/50">
                {result.open_positions.map((p: any) => (
                  <tr key={`${p.symbol}-${p.sleeve || 'main'}`} className="hover:bg-slate-700/30">
                    <td className="px-3 py-1.5 whitespace-nowrap">
                      <SymbolLink symbol={p.symbol} className="font-mono font-semibold text-white" />
                      {p.sleeve === 'bullet' && (
                        <span className="ml-1.5 px-1.5 py-0.5 text-[10px] rounded bg-purple-900/40 text-purple-300 border border-purple-800/70">
                          子弹
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-1.5 text-slate-400 font-mono">{p.entry_date}</td>
                    <td className="px-3 py-1.5 font-mono text-slate-300">${Number(p.entry_price).toFixed(2)}</td>
                    <td className="px-3 py-1.5 font-mono text-slate-300">${Number(p.cur_price).toFixed(2)}</td>
                    <td className={`px-3 py-1.5 font-mono ${p.return >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>{pct(p.return)}</td>
                    <td className={`px-3 py-1.5 font-mono ${p.pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>{fmtSignedUsd(p.pnl)}</td>
                    <td className="px-3 py-1.5 text-slate-400 font-mono">{p.days_held}天</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

interface StoredBacktestParams {
  period: string
  start: string
  end: string
  universe: ScanUniverse
  top_n: number
  initial_cash: number
  position_pct_ui: number
  exit_mode: 'legacy' | 'simple'
  min_cap_b: number
  max_cap_b: number
  deny_industries: string[]
  useCustomDate: boolean
  enable_panic_bullet: boolean
  stop_loss_pct?: number
  atr_stop_multiplier?: number
  atr_stop_floor?: number
  trail_stop_activate_pct?: number
  trail_stop_pct?: number
  trail_stop_tier1_threshold?: number
  trail_stop_tier1_pct?: number
  trail_stop_tier2_threshold?: number
  trail_stop_tier2_pct?: number
  rs_decay_enabled?: boolean
  rs_decay_threshold?: number
  rs_decay_min_profit?: number
  time_stop_days?: number
  time_stop_min_return?: number
}

function makeDefaultStart(): string {
  const d = new Date()
  d.setFullYear(d.getFullYear() - 2)
  return dateToStr(d)
}

const DEFAULT_PARAMS: StoredBacktestParams = {
  period: '2y',
  start: makeDefaultStart(),
  end: dateToStr(new Date()),
  universe: 'sp500+ndx',
  top_n: 8,
  initial_cash: 100_000,
  position_pct_ui: 15,
  exit_mode: 'legacy',
  min_cap_b: 10,
  max_cap_b: 5000,
  deny_industries: [],
  useCustomDate: false,
  enable_panic_bullet: false,
}

function loadStored<T>(key: string, fallback: T): T {
  try {
    const s = localStorage.getItem(key)
    if (!s) return fallback
    const parsed = JSON.parse(s)
    if (typeof fallback === 'object' && fallback !== null && !Array.isArray(fallback)) {
      return { ...fallback, ...parsed }
    }
    return parsed
  } catch {
    return fallback
  }
}

export default function Backtest() {
  const queryClient = useQueryClient()
  const [params, setParams] = useState<StoredBacktestParams>(() => {
    const loaded = loadStored('bt_params', DEFAULT_PARAMS)
    // 兼容旧版 localStorage 可能留存的 '1mo' 或空日期
    const validPeriods = new Set(PERIODS.map(p => p.key))
    const validUniverses = new Set(UNIVERSES.map(u => u.key))
    return {
      ...DEFAULT_PARAMS,
      ...loaded,
      period: validPeriods.has(loaded.period) ? loaded.period : '2y',
      universe: validUniverses.has(loaded.universe) ? loaded.universe : 'sp500+ndx',
      exit_mode: loaded.exit_mode === 'simple' ? 'simple' : 'legacy',
      start: loaded.start || makeDefaultStart(),
      end: loaded.end || dateToStr(new Date()),
      initial_cash: Number(loaded.initial_cash) > 0 ? Number(loaded.initial_cash) : 100_000,
      position_pct_ui: Number(loaded.position_pct_ui) > 0 ? Number(loaded.position_pct_ui) : 15,
    }
  })
  const [activeTask, setActiveTask] = useState<string | null>(null)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [confirmClear, setConfirmClear] = useState(false)
  const [selectedFactors, setSelectedFactors] = useState<string[]>(() => loadStored('bt_factors', []))
  const [comboSaveName, setComboSaveName] = useState('')
  const [showComboSave, setShowComboSave] = useState(false)

  useEffect(() => { localStorage.setItem('bt_params', JSON.stringify(params)) }, [params])
  useEffect(() => { localStorage.setItem('bt_factors', JSON.stringify(selectedFactors)) }, [selectedFactors])

  const { data: cfg } = useQuery({ queryKey: ['config'], queryFn: getConfig, staleTime: 60_000 })
  const { data: freshness } = useQuery({
    queryKey: ['us-bt-freshness', params.universe],
    queryFn: () => getDataFreshness(params.universe),
    staleTime: 60_000,
  })
  const { data: history = [], refetch: refetchHistory } = useQuery<BacktestHistoryItem[]>({
    queryKey: ['bt-history'],
    queryFn: getBacktestHistory,
    staleTime: 10_000,
  })

  // 首次加载从系统配置填充止损默认值
  useEffect(() => {
    if (!cfg) return
    setParams(prev => {
      if (prev.stop_loss_pct !== undefined) return prev
      const allCfg: any[] = [...(cfg.strategy ?? []), ...(cfg.risk ?? [])]
      const findVal = (k: string) => allCfg.find(p => p.key === k)?.value
      const g = (k: string) => parseFloat(findVal(k) ?? 'NaN')
      const gb = (k: string) => { const v = findVal(k); return v === 'true' ? true : v === 'false' ? false : undefined }
      const gi = (k: string) => parseInt(findVal(k) ?? 'NaN')
      return {
        ...prev,
        stop_loss_pct:              isNaN(g('STOP_LOSS_PCT'))              ? prev.stop_loss_pct              : g('STOP_LOSS_PCT'),
        atr_stop_multiplier:        isNaN(g('ATR_STOP_MULTIPLIER'))        ? prev.atr_stop_multiplier        : g('ATR_STOP_MULTIPLIER'),
        atr_stop_floor:             isNaN(g('ATR_STOP_FLOOR'))             ? prev.atr_stop_floor             : g('ATR_STOP_FLOOR'),
        trail_stop_activate_pct:    isNaN(g('TRAIL_STOP_ACTIVATE_PCT'))    ? prev.trail_stop_activate_pct    : g('TRAIL_STOP_ACTIVATE_PCT'),
        trail_stop_pct:             isNaN(g('TRAIL_STOP_PCT'))             ? prev.trail_stop_pct             : g('TRAIL_STOP_PCT'),
        trail_stop_tier1_threshold: isNaN(g('TRAIL_STOP_TIER1_THRESHOLD')) ? prev.trail_stop_tier1_threshold : g('TRAIL_STOP_TIER1_THRESHOLD'),
        trail_stop_tier1_pct:       isNaN(g('TRAIL_STOP_TIER1_PCT'))       ? prev.trail_stop_tier1_pct       : g('TRAIL_STOP_TIER1_PCT'),
        trail_stop_tier2_threshold: isNaN(g('TRAIL_STOP_TIER2_THRESHOLD')) ? prev.trail_stop_tier2_threshold : g('TRAIL_STOP_TIER2_THRESHOLD'),
        trail_stop_tier2_pct:       isNaN(g('TRAIL_STOP_TIER2_PCT'))       ? prev.trail_stop_tier2_pct       : g('TRAIL_STOP_TIER2_PCT'),
        rs_decay_enabled:           gb('RS_DECAY_ENABLED')                 ?? prev.rs_decay_enabled,
        rs_decay_threshold:         isNaN(g('RS_DECAY_THRESHOLD'))         ? prev.rs_decay_threshold         : g('RS_DECAY_THRESHOLD'),
        rs_decay_min_profit:        isNaN(g('RS_DECAY_MIN_PROFIT'))        ? prev.rs_decay_min_profit        : g('RS_DECAY_MIN_PROFIT'),
        time_stop_days:             isNaN(gi('TIME_STOP_DAYS'))            ? prev.time_stop_days             : gi('TIME_STOP_DAYS'),
        time_stop_min_return:       isNaN(g('TIME_STOP_MIN_RETURN'))       ? prev.time_stop_min_return       : g('TIME_STOP_MIN_RETURN'),
      }
    })
  }, [cfg])

  const { data: registry = [] } = useQuery({
    queryKey: ['factor-registry'],
    queryFn: getFactorRegistry,
    staleTime: 300_000,
    enabled: advancedOpen || selectedFactors.length > 0,
  })
  const techFactors = (registry as any[]).filter((f: any) => f.data_type === 'technical' && !f.is_dependency)

  const { data: combos = [], refetch: refetchCombos } = useQuery<FactorCombo[]>({
    queryKey: ['factor-combos'],
    queryFn: listFactorCombos,
    staleTime: 60_000,
    enabled: advancedOpen,
  })
  const { mutate: saveMutate, isPending: isSaving } = useMutation({
    mutationFn: () => saveFactorCombo(comboSaveName, selectedFactors),
    onSuccess: () => {
      setShowComboSave(false)
      setComboSaveName('')
      refetchCombos()
    },
  })
  const { mutate: deleteComboMutate } = useMutation({
    mutationFn: (id: string) => deleteFactorCombo(id),
    onSuccess: () => refetchCombos(),
  })

  const { mutate: runMutate, isPending, error: runError } = useMutation({
    mutationFn: () => runBacktest({
      period: params.useCustomDate ? undefined : params.period,
      start: params.useCustomDate ? params.start : undefined,
      end: params.useCustomDate ? params.end : undefined,
      universe: params.universe,
      top_n: params.top_n,
      initial_cash: params.initial_cash,
      position_pct: params.position_pct_ui / 100,
      exit_mode: params.exit_mode,
      min_cap_b: params.min_cap_b > 0 ? params.min_cap_b : undefined,
      max_cap_b: params.max_cap_b > 0 ? params.max_cap_b : undefined,
      deny_industries: params.deny_industries.length ? params.deny_industries : undefined,
      factors: selectedFactors.length > 0 ? selectedFactors : undefined,
      pool_mode: 'strict',
      strategy: 'rs_momentum',
      plugins: params.enable_panic_bullet ? { panic_bullet: { enabled: true, reserve_pct: 0.1 } } : undefined,
      stop_loss_pct:              params.stop_loss_pct,
      atr_stop_multiplier:        params.atr_stop_multiplier,
      atr_stop_floor:             params.atr_stop_floor,
      trail_stop_activate_pct:    params.trail_stop_activate_pct,
      trail_stop_pct:             params.trail_stop_pct,
      trail_stop_tier1_threshold: params.trail_stop_tier1_threshold,
      trail_stop_tier1_pct:       params.trail_stop_tier1_pct,
      trail_stop_tier2_threshold: params.trail_stop_tier2_threshold,
      trail_stop_tier2_pct:       params.trail_stop_tier2_pct,
      rs_decay_enabled:           params.rs_decay_enabled,
      rs_decay_threshold:         params.rs_decay_threshold,
      rs_decay_min_profit:        params.rs_decay_min_profit,
      time_stop_days:             params.time_stop_days,
      time_stop_min_return:       params.time_stop_min_return,
    }),
    onSuccess: data => {
      setActiveTask(data.task_id)
      queryClient.invalidateQueries({ queryKey: ['bt-history'] })
    },
  })

  const deleteHistoryMut = useMutation({
    mutationFn: (taskId: string) => deleteBacktestHistoryItem(taskId),
    onSuccess: (_res, taskId) => {
      if (activeTask === taskId) setActiveTask(null)
      queryClient.invalidateQueries({ queryKey: ['bt-history'] })
    },
  })

  const clearHistoryMut = useMutation({
    mutationFn: clearBacktestHistory,
    onSuccess: () => {
      setActiveTask(null)
      setConfirmClear(false)
      queryClient.invalidateQueries({ queryKey: ['bt-history'] })
    },
  })

  const currentUniverse = UNIVERSES.find(u => u.key === params.universe) ?? UNIVERSES[0]
  const localAvailCount = freshness
    ? freshness.up_to_date_count + freshness.behind_recent_count + freshness.long_stale_count
    : null

  const advancedBadgeCount = useMemo(() => {
    let n = 0
    if (selectedFactors.length > 0) n += 1
    if (params.min_cap_b !== 10 || params.max_cap_b !== 5000) n += 1
    return n
  }, [selectedFactors.length, params.min_cap_b, params.max_cap_b])

  function resetStopParamsToConfig() {
    const cfgMap: Record<string, string> = {}
    ;(cfg?.strategy ?? []).forEach((p: any) => { cfgMap[p.key] = p.value })
    const g = (k: string) => parseFloat(cfgMap[k] ?? 'NaN')
    const gb = (k: string) => cfgMap[k] === 'true' ? true : cfgMap[k] === 'false' ? false : undefined
    const gi = (k: string) => parseInt(cfgMap[k] ?? 'NaN')
    setParams(p => ({
      ...p,
      stop_loss_pct:              isNaN(g('STOP_LOSS_PCT'))              ? p.stop_loss_pct              : g('STOP_LOSS_PCT'),
      atr_stop_multiplier:        isNaN(g('ATR_STOP_MULTIPLIER'))        ? p.atr_stop_multiplier        : g('ATR_STOP_MULTIPLIER'),
      atr_stop_floor:             isNaN(g('ATR_STOP_FLOOR'))             ? p.atr_stop_floor             : g('ATR_STOP_FLOOR'),
      trail_stop_activate_pct:    isNaN(g('TRAIL_STOP_ACTIVATE_PCT'))    ? p.trail_stop_activate_pct    : g('TRAIL_STOP_ACTIVATE_PCT'),
      trail_stop_pct:             isNaN(g('TRAIL_STOP_PCT'))             ? p.trail_stop_pct             : g('TRAIL_STOP_PCT'),
      trail_stop_tier1_threshold: isNaN(g('TRAIL_STOP_TIER1_THRESHOLD')) ? p.trail_stop_tier1_threshold : g('TRAIL_STOP_TIER1_THRESHOLD'),
      trail_stop_tier1_pct:       isNaN(g('TRAIL_STOP_TIER1_PCT'))       ? p.trail_stop_tier1_pct       : g('TRAIL_STOP_TIER1_PCT'),
      trail_stop_tier2_threshold: isNaN(g('TRAIL_STOP_TIER2_THRESHOLD')) ? p.trail_stop_tier2_threshold : g('TRAIL_STOP_TIER2_THRESHOLD'),
      trail_stop_tier2_pct:       isNaN(g('TRAIL_STOP_TIER2_PCT'))       ? p.trail_stop_tier2_pct       : g('TRAIL_STOP_TIER2_PCT'),
      rs_decay_enabled:           gb('RS_DECAY_ENABLED')                 ?? p.rs_decay_enabled,
      rs_decay_threshold:         isNaN(g('RS_DECAY_THRESHOLD'))         ? p.rs_decay_threshold         : g('RS_DECAY_THRESHOLD'),
      rs_decay_min_profit:        isNaN(g('RS_DECAY_MIN_PROFIT'))        ? p.rs_decay_min_profit        : g('RS_DECAY_MIN_PROFIT'),
      time_stop_days:             isNaN(gi('TIME_STOP_DAYS'))            ? p.time_stop_days             : gi('TIME_STOP_DAYS'),
      time_stop_min_return:       isNaN(g('TIME_STOP_MIN_RETURN'))       ? p.time_stop_min_return       : g('TIME_STOP_MIN_RETURN'),
    }))
  }

  const toggleFactor = (key: string) => {
    setSelectedFactors(prev =>
      prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key]
    )
  }

  const userCombos = combos.filter(c => !c.builtin)

  return (
    <div className="space-y-4">
      {/* ── 顶部配置卡片（单页结构，对齐 CNBacktest） ───────────── */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 p-4 space-y-4">
        {/* 标题 + 右上角股票池胶囊切换 */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-semibold text-slate-100">美股策略回测</h1>
              <PageRuleTip title="美股策略回测规则与边界" items={US_BT_RULES} />
            </div>
            <p className="text-xs text-slate-400 mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span>{currentUniverse.desc} · RS 动量（客观严格单路）</span>
              {freshness && localAvailCount != null && (
                <span>
                  · 本地可用 {localAvailCount}/{freshness.total_symbols} 只
                  {freshness.local_as_of ? `（截至 ${freshness.local_as_of}）` : ''}
                </span>
              )}
              {freshness?.needs_sync && (
                <Link to="/scheduler" className="text-amber-400 hover:underline">
                  行情有待补齐 → 前往任务调度
                </Link>
              )}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-1 bg-slate-900/60 p-1 rounded-lg border border-slate-700">
            {UNIVERSES.map(u => (
              <button
                key={u.key}
                type="button"
                title={u.desc}
                onClick={() => setParams(p => ({ ...p, universe: u.key }))}
                className={`px-2.5 py-1.5 text-xs rounded-md font-medium transition-colors whitespace-nowrap ${
                  params.universe === u.key
                    ? 'bg-blue-600 text-white'
                    : 'text-slate-300 hover:bg-slate-700'
                }`}
              >
                {u.label}
              </button>
            ))}
          </div>
        </div>

        {/* 高频核心参数行 */}
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-12 gap-3 pt-2 border-t border-slate-700/70">
          {/* 出场止损模式 */}
          <div className="lg:col-span-3">
            <label className="block text-xs text-slate-400 mb-1">出场止损模式</label>
            <div className="flex gap-1.5">
              {EXIT_MODES.map((m, idx) => (
                <HoverTip
                  key={m.key}
                  title={m.title}
                  body={m.body}
                  placement="bottom"
                  align={idx === 0 ? 'left' : 'center'}
                  className="flex-1"
                >
                  <button
                    type="button"
                    onClick={() => setParams(p => ({ ...p, exit_mode: m.key }))}
                    className={`w-full px-2.5 py-1.5 text-xs rounded border transition-colors whitespace-nowrap ${
                      params.exit_mode === m.key
                        ? 'bg-blue-600 border-blue-500 text-white font-medium'
                        : 'bg-slate-700/60 border-slate-600 text-slate-300 hover:bg-slate-700'
                    }`}
                  >
                    {m.label}
                  </button>
                </HoverTip>
              ))}
            </div>
          </div>

          {/* 回测区间 */}
          <div className="lg:col-span-5">
            <div className="flex items-center justify-between mb-1">
              <label className="text-xs text-slate-400">回测区间</label>
              <button
                type="button"
                onClick={() => setParams(p => ({ ...p, useCustomDate: !p.useCustomDate }))}
                className="text-xs text-blue-400 hover:underline"
              >
                {params.useCustomDate ? '切换快捷周期' : '自定义日期'}
              </button>
            </div>
            {params.useCustomDate ? (
              <div className="flex items-center gap-1.5">
                <DatePicker
                  value={params.start}
                  onChange={v => setParams(p => ({ ...p, start: v }))}
                />
                <span className="text-slate-400 text-xs">~</span>
                <DatePicker
                  value={params.end}
                  onChange={v => setParams(p => ({ ...p, end: v }))}
                />
              </div>
            ) : (
              <div className="flex gap-1">
                {PERIODS.map(p => (
                  <button
                    key={p.key}
                    type="button"
                    onClick={() => setParams(prev => ({ ...prev, period: p.key }))}
                    className={`flex-1 py-1.5 text-xs rounded border transition-colors whitespace-nowrap ${
                      params.period === p.key
                        ? 'bg-blue-600 border-blue-500 text-white font-medium'
                        : 'bg-slate-700/60 border-slate-600 text-slate-300 hover:bg-slate-700'
                    }`}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* 初始资金 / 最大持仓 / 单仓% */}
          <div className="lg:col-span-4 grid grid-cols-[minmax(110px,1.5fr)_1fr_1fr] gap-2">
            <div>
              <div className="h-5 flex items-center mb-1">
                <label className="text-xs text-slate-400 whitespace-nowrap">初始资金 ($)</label>
              </div>
              <input
                type="number"
                min={5000}
                step={10000}
                value={params.initial_cash}
                onChange={e => setParams(p => ({ ...p, initial_cash: Math.max(1000, Number(e.target.value) || 100000) }))}
                className="w-full px-2.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 font-mono focus:outline-none focus:border-blue-500"
              />
            </div>
            <div>
              <div className="h-5 flex items-center mb-1">
                <HoverTip title="最大持仓数" body="策略允许同时持有的最大股票数量（实际开仓仍受大盘 MSS 强弱状态与市场宽度上限约束）。" align="center">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help whitespace-nowrap">
                    最大持仓
                    <TipHintIcon />
                  </label>
                </HoverTip>
              </div>
              <input
                type="number"
                min={1}
                max={30}
                value={params.top_n}
                onChange={e => setParams(p => ({ ...p, top_n: Math.max(1, Math.min(30, Number(e.target.value) || 8)) }))}
                className="w-full px-2.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 font-mono focus:outline-none focus:border-blue-500"
              />
            </div>
            <div>
              <div className="h-5 flex items-center mb-1">
                <HoverTip title="单仓目标比例 (%)" body="单只股票建仓时占总净值的目标仓位上限（实际仓位还会结合 ATR 波动率风险预算动态缩放）。" align="right">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help whitespace-nowrap">
                    单仓%
                    <TipHintIcon />
                  </label>
                </HoverTip>
              </div>
              <input
                type="number"
                min={5}
                max={50}
                value={params.position_pct_ui}
                onChange={e => setParams(p => ({ ...p, position_pct_ui: Math.max(5, Math.min(50, Number(e.target.value) || 15)) }))}
                className="w-full px-2.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 font-mono focus:outline-none focus:border-blue-500"
              />
            </div>
          </div>
        </div>

        {/* 插件开关 + 高级设置折叠 + 运行按钮 */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-700/70">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
            <label className="flex items-center gap-2 text-slate-200 cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(params.enable_panic_bullet)}
                onChange={e => setParams(p => ({ ...p, enable_panic_bullet: e.target.checked }))}
                className="rounded border-slate-600 accent-blue-500"
              />
              <span className="font-medium">启用恐慌子弹 10% (SPY)</span>
              <HoverTip
                title="恐慌子弹 10% 备用仓"
                body="常规 RS 策略按 90% 净值分仓，预留 10% 现金作为独立子弹账户。当 ^VIX ≥ 35 且 SPY 252 日回撤 ≤ -15% 时分 3 批（间隔 ≥ 5 交易日）抄底 SPY，VIX < 20 或持有满 120 交易日止盈。"
                placement="top"
                align="left"
              >
                <TipHintIcon />
              </HoverTip>
            </label>

            <button
              type="button"
              onClick={() => setAdvancedOpen(v => !v)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded border text-xs transition-colors ${
                advancedOpen || advancedBadgeCount > 0
                  ? 'border-blue-500/70 text-blue-400 bg-blue-900/40'
                  : 'border-slate-600 text-slate-300 hover:border-slate-500 hover:text-slate-100'
              }`}
            >
              <span>高级设置（市值 / 止损微调 / 实验因子）</span>
              {advancedBadgeCount > 0 && (
                <span className="px-1.5 py-0.2 rounded-full text-[10px] bg-blue-600 text-white font-medium">
                  {advancedBadgeCount}
                </span>
              )}
              <span>{advancedOpen ? '▾' : '▸'}</span>
            </button>
          </div>

          <button
            type="button"
            onClick={() => runMutate()}
            disabled={isPending}
            className="px-4 py-1.5 text-sm font-medium bg-blue-600 hover:bg-blue-500 text-white rounded-md disabled:opacity-50 transition-colors"
          >
            {isPending ? '提交中...' : '▶ 运行美股回测'}
          </button>
        </div>

        {/* 折叠高级设置面板 */}
        {advancedOpen && (
          <div className="pt-3 border-t border-slate-700/70 space-y-4">
            {/* 1. 市值过滤 */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
              <div>
                <label className="block text-xs text-slate-400 mb-1">最小市值（$B，0=不限）</label>
                <input
                  type="number"
                  min={0}
                  value={params.min_cap_b}
                  onChange={e => setParams(p => ({ ...p, min_cap_b: Math.max(0, Number(e.target.value) || 0) }))}
                  className="w-full px-2.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 font-mono focus:outline-none focus:border-blue-500"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">最大市值（$B，0=不限）</label>
                <input
                  type="number"
                  min={0}
                  value={params.max_cap_b}
                  onChange={e => setParams(p => ({ ...p, max_cap_b: Math.max(0, Number(e.target.value) || 0) }))}
                  className="w-full px-2.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 font-mono focus:outline-none focus:border-blue-500"
                />
              </div>
              <div className="text-xs text-slate-400 pb-1.5">
                提示：切到 Russell2000 小盘池时可将最小市值调为 0 或 1（$B）。
              </div>
            </div>

            {/* 2. 止损与出场参数微调 */}
            <div className="rounded-lg border border-slate-700 bg-slate-900/35 p-3 space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-slate-200">
                  止损与出场参数微调
                  <span className="ml-1.5 text-slate-400 font-normal">（仅作用于本次回测，不改系统配置）</span>
                </span>
                {params.exit_mode === 'legacy' && (
                  <button
                    type="button"
                    onClick={resetStopParamsToConfig}
                    className="text-xs text-blue-400 hover:underline"
                  >
                    ↺ 恢复系统配置
                  </button>
                )}
              </div>

              {params.exit_mode === 'simple' ? (
                <div className="text-xs text-slate-400">
                  当前为「精简 EMA21」出场模式（固定 -15% 硬止损 + 收盘连续 2 日跌破 EMA21），无需调整多层止损参数。
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-6 gap-y-2.5">
                  {STOP_PARAM_DEFS.map(def => {
                    const rawVal = (params as any)[def.key]
                    return (
                      <div key={def.key} className="flex items-center justify-between gap-2 min-w-0">
                        <HoverTip title={def.label} body={STOP_TIPS[def.key] || def.label} align="left">
                          <span className="inline-flex items-center text-xs text-slate-400 truncate cursor-help">
                            {def.label}
                            <TipHintIcon />
                          </span>
                        </HoverTip>
                        {def.type === 'bool' ? (
                          <label className="flex items-center gap-1.5 cursor-pointer">
                            <input
                              type="checkbox"
                              className="w-3.5 h-3.5 accent-blue-500"
                              checked={rawVal === true}
                              onChange={e => setParams(p => ({ ...p, [def.key]: e.target.checked }))}
                            />
                            <span className="text-xs text-slate-400">{rawVal === true ? '开' : '关'}</span>
                          </label>
                        ) : (
                          <div className="flex items-center gap-1">
                            <input
                              type="number"
                              step={def.type === 'int' ? '1' : '0.1'}
                              className="w-16 text-xs px-1.5 py-0.5 bg-slate-900 border border-slate-600 rounded text-slate-200 font-mono focus:outline-none focus:border-blue-500"
                              value={def.type === 'pct' && rawVal != null ? (rawVal * 100).toFixed(1) : (rawVal ?? '')}
                              onChange={e => {
                                const raw = parseFloat(e.target.value)
                                if (Number.isNaN(raw)) return
                                setParams(p => ({
                                  ...p,
                                  [def.key]: def.type === 'pct' ? raw / 100 : def.type === 'int' ? parseInt(e.target.value, 10) : raw,
                                }))
                              }}
                            />
                            {def.type === 'pct' && <span className="text-xs text-slate-500">%</span>}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>

            {/* 3. 实验性自定义技术因子组合 */}
            <div className="rounded-lg border border-slate-700 bg-slate-900/35 p-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs">
                  <span className="font-medium text-slate-200">实验性技术因子组合</span>
                  {selectedFactors.length === 0 ? (
                    <span className="text-slate-400">（未选择 = 标准 RS 动量）</span>
                  ) : (
                    <span className="text-blue-400 font-medium">已选 {selectedFactors.length} 个（DynamicFactor）</span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    className="w-44 bg-slate-900 border border-slate-600 rounded px-2 py-1 text-xs text-slate-200 cursor-pointer focus:outline-none focus:border-blue-500"
                    value=""
                    onChange={e => {
                      const combo = combos.find(c => c.id === e.target.value)
                      if (combo) setSelectedFactors(combo.factors)
                      e.target.value = ''
                    }}
                  >
                    <option value="">— 加载已保存组合 —</option>
                    {combos.map(c => (
                      <option key={c.id} value={c.id}>
                        {c.builtin ? '★ ' : ''}{c.name}
                      </option>
                    ))}
                  </select>

                  {showComboSave ? (
                    <div className="flex items-center gap-1.5">
                      <input
                        autoFocus
                        value={comboSaveName}
                        onChange={e => setComboSaveName(e.target.value)}
                        onKeyDown={e => {
                          if (e.key === 'Enter' && comboSaveName.trim() && selectedFactors.length > 0) saveMutate()
                          if (e.key === 'Escape') setShowComboSave(false)
                        }}
                        placeholder="组合名称"
                        className="bg-slate-900 border border-blue-500 rounded px-2 py-1 text-xs text-slate-100 w-28 focus:outline-none"
                      />
                      <button
                        type="button"
                        onClick={() => saveMutate()}
                        disabled={isSaving || !comboSaveName.trim() || selectedFactors.length === 0}
                        className="px-2.5 py-1 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-xs rounded font-medium"
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowComboSave(false)}
                        className="text-xs text-slate-400 hover:text-slate-200 px-1"
                      >
                        ✕
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setShowComboSave(true)}
                      disabled={selectedFactors.length === 0}
                      className="px-2 py-1 rounded text-xs border border-slate-600 text-slate-300 hover:border-blue-500 hover:text-blue-400 disabled:opacity-40 transition-colors"
                    >
                      保存组合
                    </button>
                  )}

                  {selectedFactors.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setSelectedFactors([])}
                      className="text-xs text-slate-400 hover:text-slate-200"
                    >
                      ↺ 恢复默认 RS 动量
                    </button>
                  )}
                </div>
              </div>

              {userCombos.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="text-slate-400">已保存：</span>
                  {userCombos.map(c => (
                    <span
                      key={c.id}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 border border-slate-600 text-slate-300"
                    >
                      <button
                        type="button"
                        onClick={() => setSelectedFactors(c.factors)}
                        className="hover:text-blue-400"
                      >
                        {c.name}
                      </button>
                      <button
                        type="button"
                        onClick={() => deleteComboMutate(c.id)}
                        title={`删除组合 ${c.name}`}
                        className="text-slate-400 hover:text-red-400 ml-0.5"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}

              <div className="space-y-2">
                {Object.entries(
                  techFactors.reduce((acc: Record<string, any[]>, f: any) => {
                    ;(acc[f.category] = acc[f.category] || []).push(f)
                    return acc
                  }, {})
                ).map(([cat, factors]) => (
                  <div key={cat}>
                    <div className="text-[11px] text-slate-400 mb-1 font-medium">
                      {CATEGORY_LABELS[cat] ?? cat}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {factors.map((f: any) => {
                        const checked = selectedFactors.includes(f.key)
                        return (
                          <label
                            key={f.key}
                            className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs cursor-pointer factor-tag ${checked ? 'factor-tag-selected' : ''}`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleFactor(f.key)}
                              className="hidden"
                            />
                            {f.name}
                            <span className="font-mono text-[11px] factor-tag-key">{f.key}</span>
                            <span className="text-[11px] factor-tag-signal">
                              {f.signal_type === 'sell_alert' ? '卖出' : f.signal_type === 'filter' ? '✓过滤' : '↑分数'}
                            </span>
                          </label>
                        )
                      })}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}

        {runError && (
          <div className="bg-red-900/30 border border-red-800 rounded p-3 text-xs text-red-300">
            {(runError as any)?.response?.data?.detail || (runError as Error)?.message || '提交回测失败'}
          </div>
        )}
      </div>

      {/* ── 中部单次回测结果 ───────────────────────────────────── */}
      {activeTask && <BacktestResult taskId={activeTask} onCompleted={refetchHistory} />}

      {/* ── 底部最近回测记录（对齐 CNBacktest，单次点击切换 + 删除/清空） */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5">
          <div className="text-sm font-medium text-slate-200">
            最近回测记录{history.length > 0 ? `（${history.length} 条）` : ''}
          </div>
          {history.length > 0 && (
            confirmClear ? (
              <div className="flex items-center gap-2 text-xs">
                <span className="text-amber-300">确定清空所有历史回测记录？</span>
                <button
                  type="button"
                  disabled={clearHistoryMut.isPending}
                  onClick={() => clearHistoryMut.mutate()}
                  className="px-2 py-0.5 rounded bg-red-900/50 border border-red-800 text-red-300 hover:bg-red-900/80"
                >
                  确认清空
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmClear(false)}
                  className="text-slate-400 hover:text-slate-200"
                >
                  取消
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmClear(true)}
                className="text-xs text-slate-400 hover:text-red-400 transition-colors"
              >
                清空历史
              </button>
            )
          )}
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-slate-400 border-b border-slate-700">
                {['时间', '股票池', '模式 / 插件', '区间', '总收益', '超额收益', 'Sharpe', '最大回撤', '操作'].map(h => (
                  <th key={h} className="text-left px-2.5 py-1.5 font-medium whitespace-nowrap">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-700/50">
              {history.map(item => {
                const isActive = activeTask === item.task_id
                const isRunning = item.status === 'running' || item.status === 'pending'
                return (
                  <tr
                    key={item.task_id}
                    className={`transition-colors ${
                      isActive ? 'bg-blue-900/35 border-l-2 border-l-blue-500' : 'hover:bg-slate-700/30'
                    }`}
                  >
                    <td className="px-2.5 py-2 text-slate-400 whitespace-nowrap font-mono">{item.created_at}</td>
                    <td className="px-2.5 py-2 text-slate-200 whitespace-nowrap font-medium">
                      {UNIVERSE_LABEL_MAP[item.universe] ?? item.universe}
                    </td>
                    <td className="px-2.5 py-2 whitespace-nowrap">
                      <div className="flex flex-wrap items-center gap-1">
                        <span className="px-1.5 py-0.5 rounded bg-slate-700/70 border border-slate-600 text-slate-300">
                          {item.exit_mode === 'simple' ? '精简EMA21' : '多层止损'}
                        </span>
                        {item.bullet_enabled && (
                          <span className="px-1.5 py-0.5 rounded bg-purple-900/40 border border-purple-800/70 text-purple-300">
                            恐慌子弹10%
                          </span>
                        )}
                        {item.factors?.length > 0 && (
                          <span className="px-1.5 py-0.5 rounded bg-amber-900/30 border border-amber-800/70 text-amber-300">
                            {item.factors.length}因子
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-2.5 py-2 text-slate-400 whitespace-nowrap font-mono">
                      {item.bt_start && item.bt_end ? `${item.bt_start} ~ ${item.bt_end}` : (isRunning ? '执行中...' : '-')}
                    </td>
                    <td className={`px-2.5 py-2 font-mono ${(item.total_return ?? 0) >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                      {pct(item.total_return)}
                    </td>
                    <td className={`px-2.5 py-2 font-mono ${(item.excess_return ?? 0) >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                      {pct(item.excess_return)}
                    </td>
                    <td className="px-2.5 py-2 font-mono text-slate-300">
                      {item.sharpe != null ? item.sharpe.toFixed(2) : '-'}
                    </td>
                    <td className="px-2.5 py-2 font-mono text-red-400">
                      {pct(item.max_drawdown)}
                    </td>
                    <td className="px-2.5 py-2 whitespace-nowrap">
                      <div className="flex items-center gap-3">
                        <button
                          type="button"
                          onClick={() => setActiveTask(item.task_id)}
                          className={`hover:underline ${isActive ? 'text-blue-400 font-medium' : 'text-blue-400'}`}
                        >
                          {isActive ? '当前' : '查看'}
                        </button>
                        {!isRunning && (
                          <button
                            type="button"
                            disabled={deleteHistoryMut.isPending}
                            onClick={() => deleteHistoryMut.mutate(item.task_id)}
                            className="text-slate-400 hover:text-red-400 transition-colors"
                          >
                            删除
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
              {history.length === 0 && (
                <tr>
                  <td colSpan={9} className="px-4 py-8 text-center text-slate-400">
                    暂无历史回测记录，选择股票池与区间后点击「运行美股回测」
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
