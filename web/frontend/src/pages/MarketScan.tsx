import { useMemo, useState, Component } from 'react'
import type { ReactNode, ErrorInfo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  getDataFreshness,
  scanFactors,
} from '../api/client'
import SymbolLink from '../components/SymbolLink'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import { useStockChart } from '../components/StockChartProvider'
import type { ScanUniverse } from '../api/client'

const US_SCAN_COL_TIPS = {
  rs: { title: 'RS 相对强度', body: '个股 63 日收益率相对 SPY 同期的超额表现（> 0 表示跑赢标普500）。' },
  volRatio: { title: '当日量比', body: '当日成交量 ÷ 近 20 日均量，≥ 1.2x 视为放量确认。' },
  breakout: { title: '突破蓄势', body: '收盘价接近或突破近 50 日高点（距高点不超过阈值），体现强势突破结构。' },
  volSurge: { title: '放量确认', body: '成交量放大达到策略设定的量比门槛，确认资金介入。' },
  uptrend: { title: '趋势多头', body: '满足策略多头趋势过滤条件（价格位于中期趋势均线上方）。' },
  signal: { title: '买入 / 预警信号', body: 'T 日收盘同时满足 RS > 0、突破、放量、回撤受控与趋势多头 5 项条件触发「买入」；高位缩量或破位时标记预警。' },
} as const

// ── 错误边界（捕获渲染崩溃，显示错误信息而不是白屏）────────────
class ScanErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  constructor(props: { children: ReactNode }) {
    super(props)
    this.state = { error: null }
  }
  static getDerivedStateFromError(error: Error) { return { error } }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[MarketScan render crash]', error, info)
  }
  render() {
    if (this.state.error) {
      return (
        <div className="p-6 bg-red-900/30 border border-red-700 rounded-lg">
          <div className="text-red-300 font-semibold mb-2">渲染错误（请截图报告）</div>
          <pre className="text-red-400 text-xs whitespace-pre-wrap break-all">{String(this.state.error)}</pre>
          <pre className="text-slate-500 text-xs mt-2 whitespace-pre-wrap break-all">{this.state.error.stack}</pre>
          <button
            onClick={() => this.setState({ error: null })}
            className="mt-3 px-3 py-1 text-xs bg-red-800 hover:bg-red-700 text-white rounded"
          >重试</button>
        </div>
      )
    }
    return this.props.children
  }
}

// ── 基础组件 ──────────────────────────────────────────────

function SignalBadge({ signal }: { signal: number }) {
  if (signal === 1) return <span className="inline-block whitespace-nowrap px-1.5 py-0.5 rounded text-xs bg-green-900 text-green-300 font-medium">买入</span>
  if (signal === -1) return <span className="inline-block whitespace-nowrap px-1.5 py-0.5 rounded text-xs bg-red-900 text-red-300 font-medium">卖出</span>
  return <span className="inline-block whitespace-nowrap px-1.5 py-0.5 rounded text-xs bg-slate-700 text-slate-400">-</span>
}

function BoolIcon({ v }: { v: boolean }) {
  return v ? <span className="text-green-400">✓</span> : <span className="text-slate-500">✗</span>
}

function RsBar({ v }: { v: number }) {
  const pct = Math.min(Math.max((v + 0.5) / 1 * 100, 0), 100)
  const textCls = v > 0.1
    ? 'text-green-400'
    : v > 0
      ? 'text-emerald-400'
      : v > -0.1
        ? 'text-orange-400'
        : 'text-red-400'
  const barCls = v > 0.1
    ? 'bg-green-500'
    : v > 0
      ? 'bg-emerald-500'
      : v > -0.1
        ? 'bg-orange-400'
        : 'bg-red-500'
  return (
    <div className="flex items-center gap-1.5">
      <div className="w-16 h-1.5 bg-slate-700 rounded-full overflow-hidden">
        <div className={`h-full rounded-full ${barCls}`} style={{ width: `${pct}%` }} />
      </div>
      <span className={`text-xs font-mono font-medium ${textCls}`}>{(v * 100).toFixed(1)}%</span>
    </div>
  )
}

function CoverageBar({ label, valid, total }: { label: string; valid: number; total: number }) {
  const pct = total > 0 ? valid / total * 100 : 0
  const textCls = pct > 90 ? 'text-green-400' : pct > 60 ? 'text-amber-400' : 'text-red-400'
  const barCls = pct > 90 ? 'bg-green-500' : pct > 60 ? 'bg-amber-500' : 'bg-red-500'
  return (
    <div className="flex flex-col gap-0.5 min-w-20">
      <div className="flex justify-between text-xs text-slate-400">
        <span>{label}</span>
        <span className={textCls}>{pct.toFixed(0)}%</span>
      </div>
      <div className="h-1 bg-slate-700 rounded-full overflow-hidden">
        <div className={`h-full rounded-full transition-all ${barCls}`} style={{ width: `${pct}%` }} />
      </div>
      <div className="text-xs text-slate-500">{valid}/{total}</div>
    </div>
  )
}

function FmtPct({ v, decimals = 1 }: { v: number | null | undefined; decimals?: number }) {
  const n = typeof v === 'number' ? v : (v != null ? Number(v) : NaN)
  if (!Number.isFinite(n)) return <span className="text-slate-500">-</span>
  const color = n > 0 ? 'text-green-400' : n < 0 ? 'text-red-400' : 'text-slate-400'
  return <span className={`font-mono text-xs ${color}`}>{(n * 100).toFixed(decimals)}%</span>
}

function FmtNum({ v, decimals = 1, suffix = '' }: { v: number | null | undefined; decimals?: number; suffix?: string }) {
  const n = typeof v === 'number' ? v : (v != null ? Number(v) : NaN)
  if (!Number.isFinite(n)) return <span className="text-slate-500">-</span>
  return <span className="font-mono text-xs text-slate-300">{n.toFixed(decimals)}{suffix}</span>
}

type QuickFilter = 'all' | 'buy' | 'breakout' | 'uptrend'
type SortKey =
  | 'rs_score'
  | 'close'
  | 'vol_ratio'
  | 'signal'
  | 'revenue_growth'
  | 'earnings_growth'
  | 'roe'
  | 'pe_ratio'
  | 'pb_ratio'
  | 'market_cap_b'

const UNIVERSES: { key: ScanUniverse; label: string; sub?: string }[] = [
  { key: 'sp500+ndx', label: 'SP500+NDX', sub: '默认大盘核心池（约 520 只）' },
  { key: 'sp500', label: 'SP500' },
  { key: 'nasdaq100', label: 'NDX' },
  { key: 'russell2000', label: 'Russell2000', sub: '小盘股池（补数约 1–2 分钟）' },
  { key: 'sp500+ndx+russell2000', label: '三池合并', sub: 'SP500 + NASDAQ100 + Russell2000（~2500 只）' },
]

// ── 主页面 ────────────────────────────────────────────────

export default function MarketScan() {
  const navigate = useNavigate()
  const [universe, setUniverse] = useState<ScanUniverse>('sp500+ndx')
  const { openChart } = useStockChart()
  const [showCoverage, setShowCoverage] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const [searchText, setSearchText] = useState('')
  const [quickFilter, setQuickFilter] = useState<QuickFilter>('all')
  const [sortKey, setSortKey] = useState<SortKey>('rs_score')
  const [sortAsc, setSortAsc] = useState(false)
  const [visibleLimit, setVisibleLimit] = useState(100)
  const queryClient = useQueryClient()

  // 1. 纯本地因子扫描（零网络，秒开）
  const { data: scanResult, error: scanError, isFetching } = useQuery({
    queryKey: ['factors-scan', universe],
    queryFn: () => scanFactors(universe, 0),
    staleTime: Infinity,
    gcTime: 24 * 3_600_000,
    refetchOnWindowFocus: false,
    retry: false,
    refetchInterval: query => !query.state.error && query.state.data?.scanning ? 1500 : false,
  })

  // 2. 纯本地行情新鲜度只读检查
  const { data: freshness } = useQuery({
    queryKey: ['data-freshness', universe],
    queryFn: () => getDataFreshness(universe),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  })

  const allRows: any[] = scanResult?.rows ?? []
  const coverage: Record<string, any> = scanResult?.coverage ?? {}
  const totalScanned = scanResult?.scanned_count ?? scanResult?.total ?? allRows.length
  const scanState: 'idle' | 'scanning' =
    refreshing || (!scanError && scanResult?.scanning) || (!scanResult && isFetching) ? 'scanning' : 'idle'
  const errorMessage = refreshError || scanResult?.error || (scanError instanceof Error ? scanError.message : null)

  // 重算本地因子（纯本地，不联网下载）
  const recomputeLocal = () => {
    if (scanState === 'scanning') return
    setRefreshing(true)
    setRefreshError(null)
    scanFactors(universe, 0, true)
      .then(d => queryClient.setQueryData(['factors-scan', universe], d))
      .catch(e => setRefreshError(e instanceof Error ? e.message : '重算请求失败'))
      .finally(() => setRefreshing(false))
  }

  const fundamentalCols: { key: SortKey; label: string; render: (v: any) => ReactNode }[] = [
    { key: 'revenue_growth', label: '营收增长', render: (v: any) => <FmtPct v={v} /> },
    { key: 'earnings_growth', label: '盈利增长', render: (v: any) => <FmtPct v={v} /> },
    { key: 'roe', label: 'ROE', render: (v: any) => <FmtPct v={v} /> },
    { key: 'pe_ratio', label: 'PE', render: (v: any) => <FmtNum v={v} decimals={1} suffix="x" /> },
    { key: 'pb_ratio', label: 'PB', render: (v: any) => <FmtNum v={v} decimals={2} suffix="x" /> },
  ]

  const activeFundCols = fundamentalCols.filter(col => {
    const cov = coverage[col.key]
    return cov && cov.pct > 10
  })

  const coverageEntries = Object.entries(coverage).filter(([, v]: any) => v.total > 0)

  // 快捷筛选计数
  const filterCounts = useMemo(() => {
    let buy = 0
    let breakout = 0
    let uptrend = 0
    for (const r of allRows) {
      if (r.signal === 1) buy++
      if (r.breakout) breakout++
      if (r.uptrend) uptrend++
    }
    return { all: allRows.length, buy, breakout, uptrend }
  }, [allRows])

  // 前端搜索 + 快捷筛选 + 列排序
  const filteredRows = useMemo(() => {
    const q = searchText.trim().toLowerCase()
    const list = allRows.filter(r => {
      if (quickFilter === 'buy' && r.signal !== 1) return false
      if (quickFilter === 'breakout' && !r.breakout) return false
      if (quickFilter === 'uptrend' && !r.uptrend) return false
      if (q) {
        const symMatch = String(r.symbol ?? '').toLowerCase().includes(q)
        const indMatch = String(r.industry ?? '').toLowerCase().includes(q)
        const secMatch = String(r.sector ?? '').toLowerCase().includes(q)
        if (!symMatch && !indMatch && !secMatch) return false
      }
      return true
    })

    const sorted = [...list].sort((a, b) => {
      const av = a[sortKey]
      const bv = b[sortKey]
      const aNum = typeof av === 'number' && Number.isFinite(av) ? av : null
      const bNum = typeof bv === 'number' && Number.isFinite(bv) ? bv : null
      if (aNum === null && bNum === null) return 0
      if (aNum === null) return 1
      if (bNum === null) return -1
      return sortAsc ? aNum - bNum : bNum - aNum
    })
    return sorted
  }, [allRows, quickFilter, searchText, sortKey, sortAsc])

  const displayedRows = filteredRows.slice(0, visibleLimit)

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortAsc(a => !a)
    } else {
      setSortKey(key)
      setSortAsc(false)
    }
  }

  const sortArrow = (key: SortKey) => {
    if (sortKey !== key) return ''
    return sortAsc ? ' ↑' : ' ↓'
  }

  const lastScan = scanResult?.updated_at
    ? new Date(scanResult.updated_at).toLocaleString('zh-CN')
    : null

  const marketLabel = freshness?.market_status?.label ?? scanResult?.market_status?.label ?? ''
  const localAsOf = freshness?.local_as_of ?? scanResult?.data_as_of ?? null
  const targetDate = freshness?.target_date ?? scanResult?.target_date ?? null
  const lagDays = freshness?.lag_trading_days ?? scanResult?.lag_trading_days ?? null

  const statusBadge = () => {
    if (!freshness) return null
    if (freshness.status === 'up_to_date') {
      return (
        <span className="px-2 py-0.5 rounded text-xs bg-emerald-900/50 border border-emerald-700 text-emerald-300 font-medium">
          已最新
        </span>
      )
    }
    if (freshness.status === 'partial') {
      return (
        <span className="px-2 py-0.5 rounded text-xs bg-amber-900/40 border border-amber-700 text-amber-300 font-medium">
          部分标的待补
        </span>
      )
    }
    return (
      <span className="px-2 py-0.5 rounded text-xs bg-amber-900/40 border border-amber-700 text-amber-300 font-medium">
        {lagDays != null && lagDays > 0 ? `落后 ${lagDays} 个交易日` : '待初始化'}
      </span>
    )
  }

  return (
    <ScanErrorBoundary>
    <div className="space-y-4">
      {errorMessage && (
        <div role="alert" className="p-3 border border-red-700 bg-red-900/30 rounded text-sm text-red-300">
          本地扫描异常：{errorMessage}{allRows.length > 0 ? '；已保留上次成功结果。' : '。'}
        </div>
      )}

      {/* 标题与股票池切换 */}
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-semibold text-white">市场扫描（纯本地因子计算）</h1>
            <PageRuleTip
              title="美股市场扫描规则"
              items={[
                '仅基于本地 Parquet 缓存计算因子，打开页面不会自动联网；如需补齐 K 线请前往「任务调度」。',
                '「目标收盘日」严格按美东 16:15 后且跳过周末及 NYSE 节假日判定，盘中绝不写入未收盘 K 线；点击任意股票行弹出 K 线与基本面详情。',
                ...Object.entries(scanResult?.sources ?? {}).map(
                  ([name, meta]) => `${name}：${meta.source}（${meta.cached ? '本地成分缓存' : '在线/本地维护'}，更新时间 ${meta.as_of ?? '未知'}）`
                ),
              ]}
            />
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
            {lastScan && <span>因子计算：{lastScan}</span>}
            <span>总池 {scanResult?.universe_count ?? freshness?.total_symbols ?? '—'} · 有效 {totalScanned} · 未覆盖 {scanResult?.uncovered_count ?? '—'}</span>
          </div>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {UNIVERSES.map(u => (
            <button
              key={u.key}
              onClick={() => {
                if (u.key !== universe) {
                  setUniverse(u.key)
                  setRefreshError(null)
                  setVisibleLimit(100)
                }
              }}
              title={u.sub}
              className={`whitespace-nowrap px-2.5 py-1 text-xs rounded transition-colors border ${
                universe === u.key
                  ? 'bg-blue-600 border-blue-500 text-white'
                  : 'bg-slate-700 border-slate-600 text-slate-400 hover:text-white hover:border-slate-400'
              }`}
            >
              {u.label}
            </button>
          ))}
        </div>
      </div>

      {/* 本地行情状态只读条（数据补齐已统一收口至「任务调度」） */}
      <div className="bg-slate-800 border border-slate-700 rounded-lg p-3.5 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5 text-sm">
            <span className="font-medium text-slate-200">本地行情状态</span>
            {statusBadge()}
            <span className="text-xs text-slate-400 font-mono">
              本地截止：{localAsOf ?? '暂无'} · 目标收盘日：{targetDate ?? '—'}
              {marketLabel ? `（${marketLabel}）` : ''}
            </span>
          </div>

          <button
            onClick={() => navigate('/scheduler')}
            className={`px-3 py-1.5 text-xs rounded transition-colors ${
              freshness?.needs_sync
                ? 'bg-blue-600 hover:bg-blue-500 text-white font-medium'
                : 'border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400'
            }`}
          >
            {freshness?.needs_sync ? '前往任务调度补齐 →' : '数据更新与调度 →'}
          </button>
        </div>

        {/* 当前池覆盖明细 */}
        {freshness && (() => {
          const unfillable = freshness.unfillable_symbols ?? []
          const unfillableSet = new Set(unfillable)
          const actionableBehind = (freshness.behind_recent_symbols ?? []).filter(s => !unfillableSet.has(s))
          const actionableMissing = (freshness.missing_symbols ?? []).filter(s => !unfillableSet.has(s))
          const behindCount = freshness.behind_recent_symbols ? actionableBehind.length : freshness.behind_recent_count
          const missingCount = freshness.missing_symbols ? actionableMissing.length : freshness.missing_count
          return (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-400">
              <span>当前池最新：<span className="text-emerald-400 font-mono">{freshness.up_to_date_count}</span>/{freshness.total_symbols}</span>
              {behindCount > 0 && (
                <span title={actionableBehind.slice(0, 10).join(', ')}>
                  待增量补齐：<span className="text-amber-400 font-mono">{behindCount}</span>
                </span>
              )}
              {missingCount > 0 && (
                <span title={actionableMissing.slice(0, 10).join(', ')}>
                  本地缺失：<span className="text-amber-400 font-mono">{missingCount}</span>
                </span>
              )}
              {unfillable.length > 0 && (
                <span
                  title="上游数据源本次返回断档或缺失重叠K线，系统已自动保留本地旧档防止损坏；下个交易日将自动重试"
                  className="text-slate-300"
                >
                  上游异常保留旧档：<span className="font-mono text-amber-400">{unfillable.slice(0, 5).join(', ')}{unfillable.length > 5 ? ` 等${unfillable.length}只` : ''}</span>
                </span>
              )}
              {freshness.long_stale_count > 0 && (
                <span title="超过 30 天未更新的标的，多为历史退市或停牌，不会影响正常扫描">
                  疑似退市/停牌（&gt;30天）：<span className="font-mono">{freshness.long_stale_count}</span>
                </span>
              )}
            </div>
          )
        })()}
      </div>

      {/* 筛选、搜索与本地重算工具栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            value={searchText}
            onChange={e => { setSearchText(e.target.value); setVisibleLimit(100) }}
            placeholder="搜代码 / 行业..."
            className="px-2.5 py-1 text-xs rounded border border-slate-600 bg-slate-800 text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500 w-40"
          />
          {[
            { key: 'all' as QuickFilter, label: `全部 (${filterCounts.all})` },
            { key: 'buy' as QuickFilter, label: `买入信号 (${filterCounts.buy})` },
            { key: 'breakout' as QuickFilter, label: `突破 (${filterCounts.breakout})` },
            { key: 'uptrend' as QuickFilter, label: `上升趋势 (${filterCounts.uptrend})` },
          ].map(f => (
            <button
              key={f.key}
              onClick={() => { setQuickFilter(f.key); setVisibleLimit(100) }}
              className={`px-2.5 py-1 text-xs rounded border transition-colors ${
                quickFilter === f.key
                  ? 'bg-blue-600 border-blue-500 text-white'
                  : 'bg-slate-800 border-slate-600 text-slate-400 hover:text-white hover:border-slate-400'
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => setShowCoverage(s => !s)}
            className="px-2.5 py-1 text-xs border border-slate-600 text-slate-400 hover:text-white hover:border-slate-400 rounded transition-colors"
          >
            {showCoverage ? '收起覆盖率' : '覆盖率'}
          </button>
          <HoverTip title="重算本地因子" body="仅基于当前本地 Parquet 重新计算全池因子与信号排名，不联网拉取行情。" align="right">
            <button
              onClick={recomputeLocal}
              disabled={scanState === 'scanning'}
              className="px-2.5 py-1 text-xs border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 rounded transition-colors disabled:opacity-50"
            >
              {scanState === 'scanning' ? '计算中...' : '重算因子'}
            </button>
          </HoverTip>
        </div>
      </div>

      {showCoverage && coverageEntries.length > 0 && (
        <div className="bg-slate-800 border border-slate-700 rounded-lg p-3">
          <div className="text-xs text-slate-400 mb-3 font-medium">因子数据覆盖率（共 {totalScanned} 只有效股票）</div>
          <div className="flex flex-wrap gap-4">
            {coverageEntries.map(([key, cov]: any) => (
              <CoverageBar key={key} label={key} valid={cov.valid} total={cov.total} />
            ))}
          </div>
        </div>
      )}

      {/* 主表格 */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 overflow-x-auto max-h-[68vh]">
        <table className="w-full text-sm">
          <thead className="sticky top-0 z-10 bg-slate-800">
            <tr className="text-slate-400 text-xs border-b border-slate-700 bg-slate-800/80">
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">#</th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">股票</th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-pointer hover:text-white" onClick={() => toggleSort('close')}>
                收盘价{sortArrow('close')}
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-pointer hover:text-white" onClick={() => toggleSort('rs_score')}>
                <HoverTip title={US_SCAN_COL_TIPS.rs.title} body={US_SCAN_COL_TIPS.rs.body} align="center">
                  <span className="inline-flex items-center">RS 强度{sortArrow('rs_score')}<TipHintIcon /></span>
                </HoverTip>
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-pointer hover:text-white" onClick={() => toggleSort('vol_ratio')}>
                <HoverTip title={US_SCAN_COL_TIPS.volRatio.title} body={US_SCAN_COL_TIPS.volRatio.body} align="center">
                  <span className="inline-flex items-center">量比{sortArrow('vol_ratio')}<TipHintIcon /></span>
                </HoverTip>
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">
                <HoverTip title={US_SCAN_COL_TIPS.breakout.title} body={US_SCAN_COL_TIPS.breakout.body} align="center">
                  <span className="inline-flex items-center cursor-help">突破<TipHintIcon /></span>
                </HoverTip>
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">
                <HoverTip title={US_SCAN_COL_TIPS.volSurge.title} body={US_SCAN_COL_TIPS.volSurge.body} align="center">
                  <span className="inline-flex items-center cursor-help">放量<TipHintIcon /></span>
                </HoverTip>
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">
                <HoverTip title={US_SCAN_COL_TIPS.uptrend.title} body={US_SCAN_COL_TIPS.uptrend.body} align="center">
                  <span className="inline-flex items-center cursor-help">趋势<TipHintIcon /></span>
                </HoverTip>
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-pointer hover:text-white" onClick={() => toggleSort('signal')}>
                <HoverTip title={US_SCAN_COL_TIPS.signal.title} body={US_SCAN_COL_TIPS.signal.body} align="center">
                  <span className="inline-flex items-center">信号{sortArrow('signal')}<TipHintIcon /></span>
                </HoverTip>
              </th>
              {activeFundCols.map(c => (
                <th
                  key={c.key}
                  onClick={() => toggleSort(c.key)}
                  className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-pointer hover:text-white"
                >
                  {c.label}{sortArrow(c.key)}
                </th>
              ))}
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">行业</th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-pointer hover:text-white" onClick={() => toggleSort('market_cap_b')}>
                市值(B){sortArrow('market_cap_b')}
              </th>
              <th className="px-3 py-2 text-left font-medium whitespace-nowrap">K线日期</th>
            </tr>
          </thead>
          <tbody>
            {scanState === 'scanning' && allRows.length === 0 ? (
              <tr>
                <td colSpan={12 + activeFundCols.length} className="px-4 py-10 text-center text-slate-400">
                  正在基于本地行情计算因子排名...
                </td>
              </tr>
            ) : displayedRows.length === 0 ? (
              <tr>
                <td colSpan={12 + activeFundCols.length} className="px-4 py-10 text-center text-slate-400">
                  {allRows.length === 0 ? '暂无本地有效因子数据，请前往「任务调度」执行美股行情补齐' : '当前筛选条件下无匹配股票'}
                </td>
              </tr>
            ) : displayedRows.map((r: any, i: number) => (
              <tr
                key={r.symbol}
                className="border-b border-slate-700/50 hover:bg-slate-700/40 cursor-pointer transition-colors"
                onClick={() => openChart(r.symbol)}
              >
                <td className="px-3 py-2 text-slate-400 text-xs">{i + 1}</td>
                <td className="px-3 py-2"><SymbolLink symbol={r.symbol} className="font-mono font-medium text-white" /></td>
                <td className="px-3 py-2 font-mono">{r.close != null ? `$${r.close.toFixed(2)}` : '-'}</td>
                <td className="px-3 py-2"><RsBar v={r.rs_score} /></td>
                <td className="px-3 py-2 font-mono text-xs">{r.vol_ratio != null ? `${r.vol_ratio.toFixed(1)}x` : '-'}</td>
                <td className="px-3 py-2"><BoolIcon v={r.breakout} /></td>
                <td className="px-3 py-2"><BoolIcon v={r.vol_surge} /></td>
                <td className="px-3 py-2"><BoolIcon v={r.uptrend} /></td>
                <td className="px-3 py-2"><SignalBadge signal={r.signal} /></td>
                {activeFundCols.map(col => (
                  <td key={col.key} className="px-3 py-2">{col.render(r[col.key])}</td>
                ))}
                <td className="px-3 py-2 text-xs text-slate-400 max-w-28 truncate">{r.industry ?? '-'}</td>
                <td className="px-3 py-2 text-xs text-slate-400">{r.market_cap_b?.toFixed(0) ?? '-'}</td>
                <td className="px-3 py-2 text-xs font-mono text-slate-400">{r.as_of ?? '-'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {filteredRows.length > visibleLimit && (
        <div className="flex items-center justify-center gap-3">
          <span className="text-xs text-slate-400">当前展示 {displayedRows.length} / {filteredRows.length} 条</span>
          <button
            onClick={() => setVisibleLimit(v => v + 200)}
            className="px-3 py-1 text-xs rounded border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400"
          >
            加载更多 (+200)
          </button>
          <button
            onClick={() => setVisibleLimit(filteredRows.length)}
            className="px-3 py-1 text-xs rounded border border-slate-600 text-slate-400 hover:text-white hover:border-slate-400"
          >
            显示全部
          </button>
        </div>
      )}
    </div>
    </ScanErrorBoundary>
  )
}
