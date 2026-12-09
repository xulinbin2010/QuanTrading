import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import ReactECharts from 'echarts-for-react'
import {
  getPaperEquity,
  getPaperSummary,
  getPaperTrades,
  resetPaperPortfolio,
  stepPaperPortfolio,
} from '../api/client'
import type { PaperTrade } from '../api/client'
import DatePicker, { dateToStr } from '../components/DatePicker'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'

const PORTFOLIO_RULES = [
  '独立本地模拟盘（Paper Portfolio），零券商依赖；所有成交均按 T-1 收盘信号在 T 日开盘价撮合并扣减 IBKR 阶梯佣金。',
  '模拟盘推进仅读取本地 Parquet 行情；如需补齐缺失或落后的 K 线，请前往「任务调度」执行美股行情补齐或开启 data_update / paper_trader 定时任务。',
  '持仓相关性数据会自动同步给「风险监控」页的组合结构评估；点击任意股票代码可弹出 K 线与基本面详情。',
]

function fmtMoney(v: number, signed = false): string {
  const abs = Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 })
  if (signed) return `${v >= 0 ? '+' : '-'}$${abs}`
  return `$${abs}`
}

function fmtPct(v: number | null | undefined, decimals = 2): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(decimals)}%`
}

function daysAgoStr(days: number): string {
  const d = new Date()
  d.setDate(d.getDate() - days)
  return dateToStr(d)
}

function ResetPortfolioModal({
  account,
  onClose,
  onDone,
}: {
  account: any
  onClose: () => void
  onDone: () => void
}) {
  const [universe, setUniverse] = useState<string>(
    account?.universe && account.universe !== 'ai' ? account.universe : 'sp500+ndx'
  )
  const [initialCash, setInitialCash] = useState<string>(String(account?.initial_cash ?? 60000))
  const [startDate, setStartDate] = useState<string>(account?.start_date ?? daysAgoStr(45))
  const [autoBackfill, setAutoBackfill] = useState<boolean>(true)
  const [error, setError] = useState<string | null>(null)

  const mutation = useMutation({
    mutationFn: () =>
      resetPaperPortfolio({
        strategy: 'rs_momentum',
        initial_cash: Math.max(1000, parseFloat(initialCash) || 60000),
        start_date: startDate || undefined,
        pool_mode: 'strict',
        universe,
        auto_backfill: autoBackfill,
        auto_update: false,
      }),
    onSuccess: () => {
      onDone()
      onClose()
    },
    onError: (err: any) => {
      setError(err?.response?.data?.detail || err?.message || '重置失败')
    },
  })

  return (
    <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="bg-slate-800 rounded-xl border border-slate-700 w-[480px] max-w-[94vw] p-5 space-y-4"
        onClick={e => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-700 pb-3">
          <div>
            <h2 className="text-base font-semibold text-white">初始化 / 重置模拟盘</h2>
            <p className="text-xs text-slate-400 mt-0.5">
              清空当前模拟持仓与成交账本，按所选策略与起跑日重建本地模拟账户
            </p>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-white text-lg leading-none">
            ✕
          </button>
        </div>

        <div className="space-y-3">
          <div className="rounded-lg border border-blue-500/50 bg-blue-900/20 px-3 py-2.5">
            <div className="text-xs font-semibold text-white">RS 动量 + 止损（客观严格单路）</div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              63 日 RS 相对强度 + 突破放量 + 行业分散约束 + 多层止损风控
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-slate-400 mb-1 block">初始资金 (USD)</label>
              <input
                type="number"
                value={initialCash}
                onChange={e => setInitialCash(e.target.value)}
                className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm font-mono text-white focus:outline-none focus:border-blue-500"
              />
            </div>
            <div>
              <DatePicker label="模拟起始日期" value={startDate} onChange={setStartDate} />
            </div>
          </div>

          <div>
            <label className="text-xs text-slate-400 mb-1 block">客观指数股票池</label>
            <select
              value={universe}
              onChange={e => setUniverse(e.target.value)}
              className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm text-white focus:outline-none focus:border-blue-500"
            >
              <option value="sp500+ndx">SP500 + NDX（推荐）</option>
              <option value="sp500">SP500</option>
              <option value="nasdaq100">NASDAQ 100</option>
            </select>
          </div>

          <div className="flex flex-col gap-2 pt-1 text-xs text-slate-300">
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={autoBackfill}
                onChange={e => setAutoBackfill(e.target.checked)}
                className="accent-blue-500"
              />
              <span>重建后立即使用本地 Parquet 行情逐日回补模拟到最新收盘日</span>
            </label>
            <div className="text-[11px] text-slate-400">
              如需联网补齐最新 K 线，请先前往「任务调度」执行美股行情补齐任务。
            </div>
          </div>
        </div>

        {error && (
          <div className="rounded border border-red-800 bg-red-950/30 px-3 py-2 text-xs text-red-300">
            {error}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-2 border-t border-slate-700">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 text-xs border border-slate-600 text-slate-300 hover:text-white rounded transition-colors"
          >
            取消
          </button>
          <button
            type="button"
            disabled={mutation.isPending}
            onClick={() => mutation.mutate()}
            className="px-4 py-1.5 text-xs bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded font-medium transition-colors"
          >
            {mutation.isPending ? '重建与推进中…' : '确认重置并启动'}
          </button>
        </div>
      </div>
    </div>
  )
}

function exportTradesCsv(trades: PaperTrade[]) {
  const header = ['trade_date', 'symbol', 'action', 'shares', 'price', 'commission', 'pnl', 'ret', 'reason', 'pool_name']
  const rows = trades.map(t => [
    t.trade_date,
    t.symbol,
    t.action,
    t.shares,
    t.price.toFixed(4),
    t.commission.toFixed(4),
    t.pnl != null ? t.pnl.toFixed(2) : '',
    t.ret != null ? (t.ret * 100).toFixed(2) + '%' : '',
    (t.reason ?? '').replace(/,/g, ' '),
    t.pool_name ?? '',
  ])
  const csv = [header, ...rows].map(r => r.join(',')).join('\n')
  const blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `paper_trades_${dateToStr(new Date())}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

export default function Portfolio() {
  const qc = useQueryClient()
  const [showReset, setShowReset] = useState(false)
  const [subTab, setSubTab] = useState<'positions' | 'trades' | 'signals'>('positions')
  const [symbolFilter, setSymbolFilter] = useState('')
  const [stepMsg, setStepMsg] = useState<string | null>(null)
  const [stepErr, setStepErr] = useState<string | null>(null)

  const [theme, setTheme] = useState(() => document.documentElement.className)
  useEffect(() => {
    const root = document.documentElement
    const obs = new MutationObserver(() => setTheme(root.className))
    obs.observe(root, { attributes: true, attributeFilter: ['class'] })
    return () => obs.disconnect()
  }, [])
  const chartColors = useMemo(() => {
    const css = getComputedStyle(document.documentElement)
    return {
      axis: css.getPropertyValue('--color-slate-400').trim() || '#94a3b8',
      grid: css.getPropertyValue('--color-slate-700').trim() || '#334155',
    }
  }, [theme])

  const { data: summary, isLoading, error } = useQuery({
    queryKey: ['paper-summary'],
    queryFn: () => getPaperSummary(true),
    staleTime: 30_000,
  })
  const { data: equity = [] } = useQuery({
    queryKey: ['paper-equity'],
    queryFn: () => getPaperEquity(500),
    staleTime: 30_000,
  })
  const { data: trades = [] } = useQuery({
    queryKey: ['paper-trades', symbolFilter],
    queryFn: () => getPaperTrades(symbolFilter.trim() || undefined, 200),
    staleTime: 30_000,
  })

  const invalidateAll = () => {
    qc.invalidateQueries({ queryKey: ['paper-summary'] })
    qc.invalidateQueries({ queryKey: ['paper-equity'] })
    qc.invalidateQueries({ queryKey: ['paper-trades'] })
    qc.invalidateQueries({ queryKey: ['risk-dashboard'] })
    qc.invalidateQueries({ queryKey: ['risk-thermometer'] })
  }

  const stepMutation = useMutation({
    mutationFn: () => stepPaperPortfolio(false),
    onSuccess: (res: any) => {
      setStepErr(null)
      const s = res?.step
      if (s) {
        setStepMsg(
          s.advanced_days > 0
            ? `已推进 ${s.advanced_days} 个交易日，成交 ${s.trades_executed} 笔，最新日期 ${s.last_run_date}`
            : `已是最新交易日（${s.last_run_date || s.latest_market_date}），无需重复推进`
        )
      }
      invalidateAll()
    },
    onError: (err: any) => {
      setStepMsg(null)
      setStepErr(err?.response?.data?.detail || err?.message || '推进失败')
    },
  })

  const equityOption = useMemo(() => {
    if (!equity.length) return null
    return {
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: {
        data: ['模拟盘净值', 'SPY 基准'],
        textStyle: { color: chartColors.axis },
        top: 0,
      },
      grid: { left: 64, right: 20, top: 32, bottom: 28 },
      xAxis: {
        type: 'category',
        data: equity.map(e => e.date),
        axisLabel: { color: chartColors.axis, fontSize: 10 },
        axisLine: { lineStyle: { color: chartColors.grid } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: {
          color: chartColors.axis,
          fontSize: 10,
          formatter: (v: number) => `$${(v / 1000).toFixed(1)}K`,
        },
        splitLine: { lineStyle: { color: chartColors.grid } },
      },
      series: [
        {
          name: '模拟盘净值',
          type: 'line',
          smooth: true,
          showSymbol: false,
          data: equity.map(e => e.equity),
          lineStyle: { color: '#3b82f6', width: 2.2 },
          areaStyle: { color: 'rgba(59,130,246,0.10)' },
        },
        {
          name: 'SPY 基准',
          type: 'line',
          smooth: true,
          showSymbol: false,
          data: equity.map(e => e.spy_equity),
          lineStyle: { color: '#94a3b8', width: 1.5, type: 'dashed' },
        },
      ],
    }
  }, [equity, chartColors])

  if (isLoading && !summary) {
    return <div className="text-slate-400 text-sm py-16 text-center">加载本地模拟盘中…</div>
  }
  if (error || !summary) {
    return (
      <div className="rounded-lg border border-red-800 bg-red-950/30 p-4 text-sm text-red-300">
        模拟盘加载失败：{(error as any)?.message || '未知错误'}
      </div>
    )
  }

  const { account, metrics, positions, next_signals } = summary
  const strategyLabel = `RS 动量（客观严格 · ${account.universe}）`

  return (
    <div className="space-y-5">
      {/* 顶栏 */}
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <div className="flex items-center gap-2.5 flex-wrap">
            <h1 className="text-lg font-semibold text-white">模拟持仓总览</h1>
            <PageRuleTip title="本地模拟盘运行规则" items={PORTFOLIO_RULES} />
            <HoverTip
              title="客观严格 RS 动量策略"
              body="在客观指数成分池内每日收盘筛选满足 5 项条件（63日相对 SPY 超额 > 0、接近/突破 50 日高点、放量、回撤受控、趋势多头）的领涨股，配合大盘熔断、MSS 强度自适应与多层移动止盈止损。"
            >
              <span className="px-2 py-0.5 rounded text-xs border border-blue-700/60 bg-blue-900/30 text-blue-300 font-medium cursor-help">
                {strategyLabel}
              </span>
            </HoverTip>
            <span className="text-xs text-slate-400 font-mono">
              起点 {account.start_date} · 已推进至 {account.last_run_date || '尚未运行'}
            </span>
          </div>
        </div>

        <div className="flex items-center gap-2.5 flex-wrap">
          <HoverTip
            title="推进至最新交易日"
            body="纯本地读取 Parquet 行情缓存，按 T-1 收盘信号与 T 日开盘价将模拟账本逐日推进至最新已收盘交易日（不联网拉取行情）。"
            align="right"
          >
            <button
              type="button"
              disabled={stepMutation.isPending}
              onClick={() => stepMutation.mutate()}
              className="px-4 py-1.5 rounded bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-sm font-medium transition-colors"
            >
              {stepMutation.isPending ? '推进中…' : '▶ 推进至最新'}
            </button>
          </HoverTip>
          <button
            type="button"
            onClick={() => setShowReset(true)}
            className="px-3 py-1.5 rounded border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 text-sm transition-colors"
          >
            ⚙ 初始化 / 重置
          </button>
        </div>
      </div>

      {stepMsg && (
        <div className="rounded-lg border border-emerald-700/60 bg-emerald-950/25 px-4 py-2 text-sm text-emerald-300">
          {stepMsg}
        </div>
      )}
      {stepErr && (
        <div className="rounded-lg border border-red-800/70 bg-red-950/30 px-4 py-2 text-sm text-red-300">
          推进失败：{stepErr}
        </div>
      )}

      {/* 核心指标卡片 */}
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
        <div className="bg-slate-800 rounded-lg border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">模拟总净值</div>
          <div className="text-xl font-mono font-semibold text-white mt-1">
            {fmtMoney(metrics.net_liquidation)}
          </div>
          <div className="text-xs text-slate-500 mt-0.5 font-mono">
            初始 {fmtMoney(account.initial_cash)}
          </div>
        </div>

        <div className="bg-slate-800 rounded-lg border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">累计收益 / 超额</div>
          <div className={`text-xl font-mono font-semibold mt-1 ${metrics.total_return >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {fmtPct(metrics.total_return)}
          </div>
          <div className={`text-xs mt-0.5 font-mono ${metrics.excess_return >= 0 ? 'text-emerald-400' : 'text-amber-400'}`}>
            vs SPY {fmtPct(metrics.excess_return)}
          </div>
        </div>

        <div className="bg-slate-800 rounded-lg border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">可用现金</div>
          <div className="text-xl font-mono font-semibold text-white mt-1">
            {fmtMoney(metrics.cash)}
          </div>
          <div className="text-xs text-slate-400 mt-0.5 font-mono">
            现金占比 {(metrics.cash_pct * 100).toFixed(1)}%
          </div>
        </div>

        <div className="bg-slate-800 rounded-lg border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">浮动盈亏 / 已实现</div>
          <div className={`text-xl font-mono font-semibold mt-1 ${metrics.unrealized_pnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {fmtMoney(metrics.unrealized_pnl, true)}
          </div>
          <div className="text-xs text-slate-400 mt-0.5 font-mono">
            已实现 {fmtMoney(metrics.realized_pnl, true)}
          </div>
        </div>

        <div className="bg-slate-800 rounded-lg border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">当前持仓 / 胜率</div>
          <div className="text-xl font-mono font-semibold text-white mt-1">
            {metrics.positions_count} 只
          </div>
          <div className="text-xs text-slate-400 mt-0.5 font-mono">
            平仓 {metrics.total_trades} 笔 · 胜率 {(metrics.win_rate * 100).toFixed(0)}%
          </div>
        </div>

        <div className="bg-slate-800 rounded-lg border border-slate-700 p-3.5">
          <HoverTip title="最大回撤 / 累计佣金" body="历史净值从峰值到谷底的最大跌幅；佣金按 IBKR 阶梯费率自动计入每笔模拟成交。" align="right">
            <div className="inline-flex items-center text-xs text-slate-400 cursor-help">
              最大回撤 / 佣金
              <TipHintIcon />
            </div>
          </HoverTip>
          <div className="text-xl font-mono font-semibold text-amber-400 mt-1">
            {fmtPct(metrics.max_drawdown)}
          </div>
          <div className="text-xs text-slate-500 mt-0.5 font-mono">
            累计佣金 ${metrics.total_commission.toFixed(1)}
          </div>
        </div>
      </div>

      {/* 未启动提示 */}
      {!account.last_run_date && (
        <div className="rounded-lg border border-amber-700/60 bg-amber-950/20 px-4 py-3 flex items-center justify-between gap-3 flex-wrap">
          <div className="text-sm text-amber-300">
            模拟盘尚未运行任何交易日。点击右上角「▶ 推进至最新」即可用本地行情回补持仓，或点击「⚙ 初始化 / 重置」自选策略与起跑日期。
          </div>
        </div>
      )}

      {/* 净值曲线 */}
      {equityOption && (
        <div className="bg-slate-800 rounded-lg border border-slate-700 p-4">
          <div className="flex items-center justify-between mb-2">
            <span className="text-sm font-medium text-slate-200">模拟盘净值曲线 vs SPY</span>
            <span className="text-xs text-slate-400 font-mono">
              共 {equity.length} 个交易日
            </span>
          </div>
          <ReactECharts option={equityOption} style={{ height: 240 }} notMerge />
        </div>
      )}

      {/* 子标签页：当前持仓 / 成交记录 / 下日信号预览 */}
      <div className="space-y-3">
        <div className="flex items-center justify-between border-b border-slate-700">
          <div className="flex gap-2">
            {([
              { key: 'positions', label: `当前模拟持仓 (${positions.length})` },
              { key: 'signals',   label: `下日候选信号预览 (${next_signals.length})` },
              { key: 'trades',    label: `模拟成交记录 (${trades.length})` },
            ] as const).map(t => (
              <button
                key={t.key}
                type="button"
                onClick={() => setSubTab(t.key)}
                className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px transition-colors ${
                  subTab === t.key
                    ? 'border-blue-500 text-white'
                    : 'border-transparent text-slate-400 hover:text-slate-200'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          {subTab === 'trades' && (
            <div className="flex items-center gap-2 pb-1.5">
              <input
                value={symbolFilter}
                onChange={e => setSymbolFilter(e.target.value.toUpperCase())}
                placeholder="筛选代码如 NVDA"
                className="w-36 bg-slate-700 border border-slate-600 rounded px-2 py-1 text-xs font-mono text-white focus:outline-none focus:border-blue-500"
              />
              {trades.length > 0 && (
                <button
                  type="button"
                  onClick={() => exportTradesCsv(trades)}
                  className="px-2.5 py-1 text-xs border border-slate-600 text-slate-300 hover:text-white rounded transition-colors"
                >
                  导出 CSV
                </button>
              )}
            </div>
          )}
        </div>

        {/* Tab 1: 当前持仓 */}
        {subTab === 'positions' && (
          <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-slate-400 text-xs border-b border-slate-700">
                  <th className="px-3 py-2.5 text-left font-medium">股票</th>
                  <th className="px-3 py-2.5 text-left font-medium">来源池 / 行业</th>
                  <th className="px-3 py-2.5 text-right font-medium">股数</th>
                  <th className="px-3 py-2.5 text-right font-medium">成本价</th>
                  <th className="px-3 py-2.5 text-right font-medium">最新价</th>
                  <th className="px-3 py-2.5 text-right font-medium">市值 / 占比</th>
                  <th className="px-3 py-2.5 text-right font-medium">浮盈亏</th>
                  <th className="px-3 py-2.5 text-right font-medium">持有天数</th>
                  <th className="px-3 py-2.5 text-right font-medium">参考止损</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-700/50">
                {positions.map(p => (
                  <tr key={p.symbol} className="hover:bg-slate-700/30 transition-colors">
                    <td className="px-3 py-2.5 font-mono font-semibold text-white">
                      <SymbolLink symbol={p.symbol} />
                    </td>
                    <td className="px-3 py-2.5 text-xs text-slate-400">
                      <span className="text-slate-300">{p.pool_name || '—'}</span>
                      {p.sector && <span className="ml-1.5 text-slate-500">· {p.sector}</span>}
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs text-slate-200">{p.shares}</td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs text-slate-300">${p.avg_cost.toFixed(2)}</td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs text-white">${p.cur_price.toFixed(2)}</td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs text-slate-200">
                      ${p.market_value.toLocaleString('en-US', { maximumFractionDigits: 0 })}
                      <span className="text-slate-500 ml-1">({(p.weight * 100).toFixed(1)}%)</span>
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs">
                      <div className={p.unrealized_pnl >= 0 ? 'text-green-400' : 'text-red-400'}>
                        {fmtMoney(p.unrealized_pnl, true)} ({fmtPct(p.unrealized_pnl_pct)})
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-right text-xs text-slate-400 font-mono">
                      {p.days_held} 天
                      <div className="text-[11px] text-slate-500">{p.entry_date}</div>
                    </td>
                    <td className="px-3 py-2.5 text-right text-xs font-mono">
                      {p.stop_price != null ? (
                        <div>
                          <span className="text-red-400">${p.stop_price.toFixed(2)}</span>
                          <div className="text-[11px] text-slate-500">
                            {p.stop_type} · 距 {((p.stop_dist_pct ?? 0) * 100).toFixed(1)}%
                          </div>
                        </div>
                      ) : (
                        <span className="text-slate-500">{p.stop_type || '—'}</span>
                      )}
                    </td>
                  </tr>
                ))}
                {positions.length === 0 && (
                  <tr>
                    <td colSpan={9} className="px-4 py-10 text-center text-slate-400 text-sm">
                      当前模拟盘空仓（全部为现金或尚待触发买入信号）
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* Tab 2: 下日候选信号预览 */}
        {subTab === 'signals' && (
          <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-slate-400 text-xs border-b border-slate-700">
                  <th className="px-3 py-2.5 text-left font-medium">#</th>
                  <th className="px-3 py-2.5 text-left font-medium">股票</th>
                  <th className="px-3 py-2.5 text-left font-medium">所属池 / 行业</th>
                  <th className="px-3 py-2.5 text-right font-medium">参考收盘价</th>
                  <th className="px-3 py-2.5 text-right font-medium">策略评分</th>
                  <th className="px-3 py-2.5 text-right font-medium">状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-700/50">
                {next_signals.map((sig, i) => (
                  <tr key={sig.symbol} className="hover:bg-slate-700/30 transition-colors">
                    <td className="px-3 py-2 text-xs text-slate-500">{i + 1}</td>
                    <td className="px-3 py-2 font-mono font-semibold text-white">
                      <SymbolLink symbol={sig.symbol} />
                    </td>
                    <td className="px-3 py-2 text-xs text-slate-400">
                      {sig.pool || '—'} {sig.sector ? `· ${sig.sector}` : ''}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-xs text-slate-200">${sig.close.toFixed(2)}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs text-blue-400">{sig.score_label}</td>
                    <td className="px-3 py-2 text-right text-xs">
                      {sig.in_position ? (
                        <span className="px-2 py-0.5 rounded bg-emerald-900/40 text-emerald-300">已在持仓</span>
                      ) : (
                        <span className="px-2 py-0.5 rounded bg-slate-700 text-slate-300">待观察/候补</span>
                      )}
                    </td>
                  </tr>
                ))}
                {next_signals.length === 0 && (
                  <tr>
                    <td colSpan={6} className="px-4 py-10 text-center text-slate-400 text-sm">
                      当前策略在本地最新收盘日暂无候选买入信号（可能受熔断、持仓已满或严格过滤限制）
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* Tab 3: 模拟成交记录 */}
        {subTab === 'trades' && (
          <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-x-auto max-h-[60vh]">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-slate-800">
                <tr className="text-slate-400 text-xs border-b border-slate-700">
                  <th className="px-3 py-2.5 text-left font-medium">成交日期</th>
                  <th className="px-3 py-2.5 text-left font-medium">股票</th>
                  <th className="px-3 py-2.5 text-left font-medium">方向</th>
                  <th className="px-3 py-2.5 text-right font-medium">股数</th>
                  <th className="px-3 py-2.5 text-right font-medium">成交价</th>
                  <th className="px-3 py-2.5 text-right font-medium">佣金</th>
                  <th className="px-3 py-2.5 text-right font-medium">平仓盈亏</th>
                  <th className="px-3 py-2.5 text-left font-medium">触发原因</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-700/50">
                {trades.map(t => (
                  <tr key={t.id} className="hover:bg-slate-700/30 transition-colors">
                    <td className="px-3 py-2 font-mono text-xs text-slate-400">{t.trade_date}</td>
                    <td className="px-3 py-2 font-mono font-medium text-white">
                      <SymbolLink symbol={t.symbol} />
                    </td>
                    <td className="px-3 py-2 text-xs">
                      <span className={`px-1.5 py-0.5 rounded font-medium ${
                        t.action === 'BUY' ? 'bg-green-900/50 text-green-300' : 'bg-red-900/50 text-red-300'
                      }`}>
                        {t.action}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-xs text-slate-200">{t.shares}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs text-slate-200">${t.price.toFixed(2)}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs text-slate-400">${t.commission.toFixed(2)}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs">
                      {t.pnl != null ? (
                        <span className={t.pnl >= 0 ? 'text-green-400' : 'text-red-400'}>
                          {fmtMoney(t.pnl, true)} ({fmtPct(t.ret)})
                        </span>
                      ) : (
                        <span className="text-slate-500">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-xs text-slate-400">{t.reason || '—'}</td>
                  </tr>
                ))}
                {trades.length === 0 && (
                  <tr>
                    <td colSpan={8} className="px-4 py-10 text-center text-slate-400 text-sm">
                      暂无模拟成交记录
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {showReset && (
        <ResetPortfolioModal
          account={account}
          onClose={() => setShowReset(false)}
          onDone={invalidateAll}
        />
      )}
    </div>
  )
}
