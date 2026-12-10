import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import ReactECharts from 'echarts-for-react'
import {
  getCnPaperEquity,
  getCnPaperSummary,
  getCnPaperTrades,
  resetCnPaperPortfolio,
  stepCnPaperPortfolio,
} from '../api/client'
import type { CNBoardKey, CNPaperAccount, CNPaperTrade } from '../api/client'
import DatePicker, { dateToStr } from '../components/DatePicker'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'

const CN_PORTFOLIO_RULES = [
  '独立 A 股本地模拟盘（cn_paper_* 账本），零券商依赖；严格 T-1 收盘生成信号 → T 日开盘价撮合 → T 日收盘估值，绝无前瞻偏差。',
  '完整模拟 A 股交易制度：T+1 锁仓、一字涨跌停拦截与跌停/停牌顺延卖出、100 股整手（科创板 200 股起步/100 股步进）、双向佣金万 2.5（最低 ¥5）+ 卖出印花税万 5。',
  '默认运行沪深主板核心池（自动剔除 ST/*ST、退市警示与北交所），以沪深300为业绩基准；支持在「初始化 / 重置」切换策略、初始资金、仓位上限与大盘温度风控。',
  '模拟盘推进仅读取本地 data/stocks_a/ Parquet 缓存；如需补齐收盘行情，请前往「任务调度」执行 cn_data_update（15:35）与 cn_paper_trader（15:50）。',
]

const BOARD_OPTIONS: { key: CNBoardKey; label: string; desc: string }[] = [
  { key: 'main',    label: '沪深主板', desc: '±10% · 100股整手 · 沪深300基准' },
  { key: 'chinext', label: '创业板',   desc: '±20% · 100股整手 · 创业板指基准' },
  { key: 'star',    label: '科创板',   desc: '±20% · 200股起/100股步进 · 科创50基准' },
]

function fmtCny(v: number, signed = false, decimals = 0): string {
  const abs = Math.abs(v).toLocaleString('zh-CN', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })
  if (signed) return `${v >= 0 ? '+' : '-'}¥${abs}`
  return `¥${abs}`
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

function ResetCNPortfolioModal({
  account,
  onClose,
  onDone,
}: {
  account?: CNPaperAccount
  onClose: () => void
  onDone: () => void
}) {
  const [board, setBoard] = useState<CNBoardKey>(account?.board ?? 'main')
  const [strategy, setStrategy] = useState<'cn_rs_momentum' | 'cn_rotation'>(
    account?.strategy ?? 'cn_rs_momentum'
  )
  const [initialCash, setInitialCash] = useState<string>(String(account?.initial_cash ?? 50000))
  const [maxPositions, setMaxPositions] = useState<string>(String(account?.max_positions ?? 4))
  const [positionPct, setPositionPct] = useState<string>(
    String(Math.round((account?.position_pct ?? 0.25) * 100))
  )
  const [rebalanceDays, setRebalanceDays] = useState<string>(String(account?.rebalance_days ?? 10))
  const [startDate, setStartDate] = useState<string>(account?.start_date ?? daysAgoStr(45))
  const [regimeEnabled, setRegimeEnabled] = useState<boolean>(
    account ? Boolean(account.regime_enabled) : true
  )
  const [forceFlatInBear, setForceFlatInBear] = useState<boolean>(
    account ? Boolean(account.force_flat_in_bear) : false
  )
  const [autoBackfill, setAutoBackfill] = useState<boolean>(true)
  const [error, setError] = useState<string | null>(null)

  const mutation = useMutation({
    mutationFn: () =>
      resetCnPaperPortfolio({
        board,
        strategy,
        initial_cash: Math.max(10000, parseFloat(initialCash) || 50000),
        max_positions: Math.min(20, Math.max(1, parseInt(maxPositions, 10) || 4)),
        position_pct: Math.min(1, Math.max(0.05, (parseFloat(positionPct) || 25) / 100)),
        rebalance_days: Math.max(1, parseInt(rebalanceDays, 10) || 10),
        regime_enabled: regimeEnabled,
        force_flat_in_bear: forceFlatInBear,
        start_date: startDate || undefined,
        auto_backfill: autoBackfill,
      }),
    onSuccess: () => {
      onDone()
      onClose()
    },
    onError: (err: any) => {
      setError(err?.response?.data?.detail || err?.message || '重置失败')
    },
  })

  const estPerPos =
    (Math.max(10000, parseFloat(initialCash) || 50000) *
      Math.min(1, Math.max(0.05, (parseFloat(positionPct) || 25) / 100)))

  return (
    <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="bg-slate-800 rounded-xl border border-slate-700 w-[520px] max-w-[94vw] p-5 space-y-4 max-h-[92vh] overflow-y-auto"
        onClick={e => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-700 pb-3">
          <div>
            <h2 className="text-base font-semibold text-white">初始化 / 重置 A 股模拟盘</h2>
            <p className="text-xs text-slate-400 mt-0.5">
              清空当前 A 股模拟持仓与成交账本，按新参数重建本地账户
            </p>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-white text-lg leading-none">
            ✕
          </button>
        </div>

        <div className="space-y-3">
          {/* 策略二选一 */}
          <div>
            <label className="text-xs text-slate-400 mb-1.5 block">量化策略</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setStrategy('cn_rs_momentum')}
                className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                  strategy === 'cn_rs_momentum'
                    ? 'border-blue-500 bg-blue-900/20 text-white'
                    : 'border-slate-700 bg-slate-900/40 text-slate-300 hover:border-slate-600'
                }`}
              >
                <div className="text-xs font-semibold">RS 趋势动量</div>
                <div className="text-[11px] text-slate-400 mt-0.5">相对强度 + 突破放量 + 多层止损</div>
              </button>
              <button
                type="button"
                onClick={() => setStrategy('cn_rotation')}
                className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                  strategy === 'cn_rotation'
                    ? 'border-blue-500 bg-blue-900/20 text-white'
                    : 'border-slate-700 bg-slate-900/40 text-slate-300 hover:border-slate-600'
                }`}
              >
                <div className="text-xs font-semibold">周期动能轮动</div>
                <div className="text-[11px] text-slate-400 mt-0.5">固定周期换入综合动能 Top N</div>
              </button>
            </div>
          </div>

          {/* 板块选择 */}
          <div>
            <label className="text-xs text-slate-400 mb-1 block">交易板块（严格拆池，剔除 ST/退市）</label>
            <select
              value={board}
              onChange={e => setBoard(e.target.value as CNBoardKey)}
              className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm text-white focus:outline-none focus:border-blue-500"
            >
              {BOARD_OPTIONS.map(o => (
                <option key={o.key} value={o.key}>
                  {o.label}（{o.desc}）
                </option>
              ))}
            </select>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-slate-400 mb-1 block">初始资金 (CNY ¥)</label>
              <input
                type="number"
                min={10000}
                step={5000}
                value={initialCash}
                onChange={e => setInitialCash(e.target.value)}
                className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm font-mono text-white focus:outline-none focus:border-blue-500"
              />
            </div>
            <div>
              <DatePicker label="模拟起始日期" value={startDate} onChange={setStartDate} />
            </div>
          </div>

          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="text-xs text-slate-400 mb-1 block">最大持仓(只)</label>
              <input
                type="number"
                min={1}
                max={20}
                value={maxPositions}
                onChange={e => setMaxPositions(e.target.value)}
                className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm font-mono text-white focus:outline-none focus:border-blue-500"
              />
            </div>
            <div>
              <label className="text-xs text-slate-400 mb-1 block">单仓上限(%)</label>
              <input
                type="number"
                min={5}
                max={100}
                value={positionPct}
                onChange={e => setPositionPct(e.target.value)}
                className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm font-mono text-white focus:outline-none focus:border-blue-500"
              />
            </div>
            <div>
              <label className="text-xs text-slate-400 mb-1 block">
                {strategy === 'cn_rotation' ? '轮动周期(日)' : '单仓约合'}
              </label>
              {strategy === 'cn_rotation' ? (
                <input
                  type="number"
                  min={1}
                  max={60}
                  value={rebalanceDays}
                  onChange={e => setRebalanceDays(e.target.value)}
                  className="w-full bg-slate-700 border border-slate-600 rounded px-2.5 py-1.5 text-sm font-mono text-white focus:outline-none focus:border-blue-500"
                />
              ) : (
                <div className="bg-slate-900/50 border border-slate-700 rounded px-2.5 py-1.5 text-sm font-mono text-slate-300">
                  {fmtCny(estPerPos)}
                </div>
              )}
            </div>
          </div>

          <div className="space-y-2 pt-1">
            <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={regimeEnabled}
                onChange={e => setRegimeEnabled(e.target.checked)}
                className="rounded border-slate-600"
              />
              <span>开启板块大盘温度风控（弱市避险时暂停新开仓、收紧移动止盈）</span>
            </label>
            {regimeEnabled && (
              <label className="flex items-center gap-2 text-xs text-slate-400 cursor-pointer pl-5">
                <input
                  type="checkbox"
                  checked={forceFlatInBear}
                  onChange={e => setForceFlatInBear(e.target.checked)}
                  className="rounded border-slate-600"
                />
                <span>弱市触发时主动清仓（默认仅暂停新开仓，已有持仓按止损线退出）</span>
              </label>
            )}
            <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={autoBackfill}
                onChange={e => setAutoBackfill(e.target.checked)}
                className="rounded border-slate-600"
              />
              <span>重置后立即按本地历史 K 线回放推进至最新收盘日</span>
            </label>
          </div>
        </div>

        {error && (
          <div className="text-xs text-red-400 bg-red-900/20 border border-red-700/40 rounded px-3 py-2">
            {error}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-2 border-t border-slate-700">
          <button
            onClick={onClose}
            className="px-3.5 py-1.5 rounded text-xs bg-slate-700 hover:bg-slate-600 text-slate-200"
          >
            取消
          </button>
          <button
            onClick={() => mutation.mutate()}
            disabled={mutation.isPending}
            className="px-4 py-1.5 rounded text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50"
          >
            {mutation.isPending ? '重建回放中...' : '确认重建'}
          </button>
        </div>
      </div>
    </div>
  )
}

function exportTradesCsv(trades: CNPaperTrade[]) {
  const header = ['成交日期', '代码', '名称', '方向', '股数', '成交价(¥)', '佣金+印花税(¥)', '盈亏(¥)', '收益率', '原因']
  const rows = trades.map(t => [
    t.trade_date,
    t.symbol,
    t.name,
    t.action === 'BUY' ? '买入' : '卖出',
    t.shares,
    t.price.toFixed(2),
    t.commission.toFixed(2),
    t.pnl == null ? '' : t.pnl.toFixed(2),
    t.ret == null ? '' : `${(t.ret * 100).toFixed(2)}%`,
    t.reason || '',
  ])
  const csv = '\uFEFF' + [header, ...rows].map(r => r.map(c => `"${String(c).replace(/"/g, '""')}"`).join(',')).join('\n')
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `cn_paper_trades_${dateToStr(new Date())}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

export default function CNPortfolio() {
  const qc = useQueryClient()
  const [showReset, setShowReset] = useState(false)
  const [subTab, setSubTab] = useState<'positions' | 'signals' | 'trades'>('positions')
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
      primary: css.getPropertyValue('--color-blue-500').trim() || '#f97316',
    }
  }, [theme])

  const { data: summary, isLoading, error } = useQuery({
    queryKey: ['cn-paper-summary'],
    queryFn: () => getCnPaperSummary(true),
    staleTime: 30_000,
  })
  const { data: equity = [] } = useQuery({
    queryKey: ['cn-paper-equity'],
    queryFn: () => getCnPaperEquity(500),
    staleTime: 30_000,
  })
  const { data: trades = [] } = useQuery({
    queryKey: ['cn-paper-trades', symbolFilter],
    queryFn: () => getCnPaperTrades(symbolFilter.trim() || undefined, 200),
    staleTime: 30_000,
  })

  const invalidateAll = () => {
    qc.invalidateQueries({ queryKey: ['cn-paper-summary'] })
    qc.invalidateQueries({ queryKey: ['cn-paper-equity'] })
    qc.invalidateQueries({ queryKey: ['cn-paper-trades'] })
  }

  const stepMutation = useMutation({
    mutationFn: () => stepCnPaperPortfolio(),
    onSuccess: (res: any) => {
      setStepErr(null)
      const s = res?.step
      if (s) {
        setStepMsg(
          s.days_processed > 0
            ? `已推进 ${s.days_processed} 个交易日，成交 ${s.trades_executed} 笔，最新日期 ${s.last_run_date}`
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

  const account = summary?.account
  const regime = summary?.regime
  const positions = summary?.positions ?? []
  const preview = summary?.next_day_preview
  const freshness = summary?.freshness

  const equityOption = useMemo(() => {
    if (!equity.length) return null
    const benchLabel = `${account?.benchmark_name || '沪深300'} 基准`
    return {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        valueFormatter: (val: any) => `${Number(val).toFixed(2)}%`,
      },
      legend: {
        data: ['模拟盘收益率', benchLabel],
        textStyle: { color: chartColors.axis },
        top: 0,
      },
      grid: { left: 56, right: 20, top: 32, bottom: 28 },
      xAxis: {
        type: 'category',
        data: equity.map(e => e.date),
        axisLabel: { color: chartColors.axis, fontSize: 11 },
        axisLine: { lineStyle: { color: chartColors.grid } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: chartColors.axis, fontSize: 11, formatter: '{value}%' },
        splitLine: { lineStyle: { color: chartColors.grid, type: 'dashed' } },
      },
      series: [
        {
          name: '模拟盘收益率',
          type: 'line',
          showSymbol: false,
          smooth: false,
          lineStyle: { width: 2, color: chartColors.primary },
          data: equity.map(e => Number((e.return_pct * 100).toFixed(2))),
        },
        {
          name: benchLabel,
          type: 'line',
          showSymbol: false,
          smooth: false,
          lineStyle: { width: 1.5, type: 'dashed', color: '#94a3b8' },
          data: equity.map(e => Number((e.bench_return_pct * 100).toFixed(2))),
        },
      ],
    }
  }, [equity, chartColors, account?.benchmark_name])

  if (isLoading) {
    return (
      <div className="bg-slate-800 rounded-xl border border-slate-700 p-8 text-center text-sm text-slate-400">
        正在加载 A 股模拟盘持仓与最新净值...
      </div>
    )
  }

  if (error || !account) {
    const errMsg = (error as any)?.response?.data?.detail || (error as any)?.message || '加载失败'
    return (
      <div className="bg-slate-800 rounded-xl border border-red-700/40 p-6 space-y-3">
        <div className="text-sm font-semibold text-red-400">A 股模拟盘加载失败</div>
        <div className="text-xs text-slate-300">{errMsg}</div>
        <div className="flex gap-2">
          <Link
            to="/scheduler"
            className="px-3 py-1.5 rounded text-xs bg-blue-600 hover:bg-blue-500 text-white"
          >
            前往任务调度补齐 A 股行情
          </Link>
          <button
            onClick={() => setShowReset(true)}
            className="px-3 py-1.5 rounded text-xs bg-slate-700 hover:bg-slate-600 text-slate-200"
          >
            初始化 / 重置
          </button>
        </div>
        {showReset && (
          <ResetCNPortfolioModal onClose={() => setShowReset(false)} onDone={invalidateAll} />
        )}
      </div>
    )
  }

  const regimeBadgeCls =
    regime?.state === 'bull'
      ? 'bg-green-900/30 border-green-800/60 text-green-400'
      : regime?.state === 'bear'
        ? 'bg-red-900/30 border-red-800/60 text-red-400'
        : 'bg-amber-900/30 border-amber-800/60 text-amber-400'

  return (
    <div className="space-y-4">
      {/* 顶栏标题 + 状态胶囊 + 操作 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-base font-semibold text-white">A 股本地模拟盘</h2>
          <PageRuleTip title="A 股模拟盘运行规则" items={CN_PORTFOLIO_RULES} />
          <span className="text-xs px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-200">
            {account.board_name}（{account.universe_count} 只）
          </span>
          <span className="text-xs px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300">
            {account.strategy_label}
          </span>
          {regime?.available && (
            <HoverTip
              title="板块大盘温度风控"
              body={
                <div className="space-y-1 text-xs">
                  <div>基准：{regime.bench_name}（20日涨跌 {fmtPct(regime.bench_ret_20d)}）</div>
                  <div>板块宽度：{fmtPct(regime.breadth_pct, 1)}（站上 MA60 比例）</div>
                  <div>风控开关：{account.regime_enabled ? '已开启' : '已关闭'}</div>
                </div>
              }
            >
              <span className={`text-xs px-2 py-0.5 rounded border cursor-help ${regimeBadgeCls}`}>
                {regime.label || '中性'}
                {account.regime_enabled && regime.state === 'bear' ? ' · 禁新仓' : ''}
              </span>
            </HoverTip>
          )}
          <span className="text-xs text-slate-400 font-mono">
            账本截止 {account.last_run_date || '—'} · 行情 {account.latest_market_date}
          </span>
        </div>

        <div className="flex items-center gap-2">
          {freshness?.needs_sync && (
            <Link
              to="/scheduler"
              className="px-2.5 py-1.5 rounded text-xs bg-amber-900/30 border border-amber-700/50 text-amber-400 hover:bg-amber-900/50"
            >
              行情待补齐 → 任务调度
            </Link>
          )}
          <button
            onClick={() => stepMutation.mutate()}
            disabled={stepMutation.isPending}
            className="px-3.5 py-1.5 rounded text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50"
          >
            {stepMutation.isPending ? '推进中...' : account.needs_step ? '推进至最新日' : '刷新推进'}
          </button>
          <button
            onClick={() => setShowReset(true)}
            className="px-3 py-1.5 rounded text-xs bg-slate-700 hover:bg-slate-600 text-slate-200"
          >
            初始化 / 重置
          </button>
        </div>
      </div>

      {stepMsg && (
        <div className="text-xs text-green-400 bg-green-900/20 border border-green-800/60 rounded-lg px-3 py-2 flex items-center justify-between">
          <span>{stepMsg}</span>
          <button onClick={() => setStepMsg(null)} className="text-slate-400 hover:text-white">✕</button>
        </div>
      )}
      {stepErr && (
        <div className="text-xs text-red-400 bg-red-900/20 border border-red-700/40 rounded-lg px-3 py-2 flex items-center justify-between">
          <span>{stepErr}</span>
          <button onClick={() => setStepErr(null)} className="text-slate-400 hover:text-white">✕</button>
        </div>
      )}

      {/* KPI 卡片 */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <div className="bg-slate-800 rounded-xl border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">总净值 (CNY)</div>
          <div className="text-xl font-bold font-mono text-white mt-1">
            {fmtCny(account.net_liquidation, false, 2)}
          </div>
          <div className={`text-xs font-mono mt-1 ${account.total_pnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {fmtCny(account.total_pnl, true, 2)} ({fmtPct(account.total_return)})
          </div>
        </div>

        <div className="bg-slate-800 rounded-xl border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400 flex items-center gap-1">
            <span>相对 {account.benchmark_name} 超额</span>
            <HoverTip body="模拟盘累计收益率减去同期板块基准指数收益率。">
              <TipHintIcon />
            </HoverTip>
          </div>
          <div className={`text-xl font-bold font-mono mt-1 ${account.excess_return >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {fmtPct(account.excess_return)}
          </div>
          <div className="text-xs text-slate-400 font-mono mt-1">
            基准 {fmtPct(account.bench_return)} · 起跑 {account.start_date}
          </div>
        </div>

        <div className="bg-slate-800 rounded-xl border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">可用现金 / 持仓市值</div>
          <div className="text-xl font-bold font-mono text-white mt-1">
            {fmtCny(account.cash, false, 0)}
          </div>
          <div className="text-xs text-slate-400 font-mono mt-1">
            市值 {fmtCny(account.market_value, false, 0)} · 仓位 {(account.position_ratio * 100).toFixed(1)}%
          </div>
        </div>

        <div className="bg-slate-800 rounded-xl border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400">浮动盈亏 / 已实现盈亏</div>
          <div className={`text-xl font-bold font-mono mt-1 ${account.unrealized_pnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {fmtCny(account.unrealized_pnl, true, 2)}
          </div>
          <div className="text-xs text-slate-400 font-mono mt-1">
            已实现 {fmtCny(account.realized_pnl, true, 0)} · 税费 {fmtCny(account.total_commission, false, 0)}
          </div>
        </div>

        <div className="bg-slate-800 rounded-xl border border-slate-700 p-3.5">
          <div className="text-xs text-slate-400 flex items-center gap-1">
            <span>持仓 / 胜率 / 回撤</span>
            <HoverTip body="最大回撤按每日收盘净值快照计算；胜率按已平仓卖出笔数统计。">
              <TipHintIcon />
            </HoverTip>
          </div>
          <div className="text-xl font-bold font-mono text-white mt-1">
            {account.positions_count} / {account.max_positions} 只
          </div>
          <div className="text-xs text-slate-400 font-mono mt-1">
            胜率 {(account.win_rate * 100).toFixed(0)}%({account.total_trades}笔) · 回撤 {(account.max_drawdown * 100).toFixed(2)}%
          </div>
        </div>
      </div>

      {/* 净值曲线 */}
      {equityOption && (
        <div className="bg-slate-800 rounded-xl border border-slate-700 p-4">
          <div className="flex items-center justify-between mb-2">
            <div className="text-xs font-semibold text-slate-200">
              累计收益率曲线（对比 {account.benchmark_name}）
            </div>
            <div className="text-[11px] text-slate-400 font-mono">
              初始本金 {fmtCny(account.initial_cash)} · 单仓上限 {Math.round(account.position_pct * 100)}%
            </div>
          </div>
          <ReactECharts option={equityOption} style={{ height: 230 }} notMerge />
        </div>
      )}

      {/* 子标签：当前持仓 / 下日候选 / 成交记录 */}
      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b border-slate-700">
          <div className="flex gap-2">
            <button
              onClick={() => setSubTab('positions')}
              className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
                subTab === 'positions'
                  ? 'bg-blue-600 text-white'
                  : 'bg-slate-700/60 text-slate-300 hover:text-white'
              }`}
            >
              当前持仓 ({positions.length})
            </button>
            <button
              onClick={() => setSubTab('signals')}
              className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
                subTab === 'signals'
                  ? 'bg-blue-600 text-white'
                  : 'bg-slate-700/60 text-slate-300 hover:text-white'
              }`}
            >
              下日信号预览 ({(preview?.sells.length ?? 0) + (preview?.buys.length ?? 0)})
            </button>
            <button
              onClick={() => setSubTab('trades')}
              className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
                subTab === 'trades'
                  ? 'bg-blue-600 text-white'
                  : 'bg-slate-700/60 text-slate-300 hover:text-white'
              }`}
            >
              成交记录 ({trades.length})
            </button>
          </div>

          {subTab === 'trades' && (
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={symbolFilter}
                onChange={e => setSymbolFilter(e.target.value)}
                placeholder="按代码筛选如 600519"
                className="bg-slate-700 border border-slate-600 rounded px-2.5 py-1 text-xs font-mono text-white w-40 focus:outline-none focus:border-blue-500"
              />
              <button
                onClick={() => exportTradesCsv(trades)}
                disabled={!trades.length}
                className="px-2.5 py-1 rounded text-xs bg-slate-700 hover:bg-slate-600 text-slate-200 disabled:opacity-40"
              >
                导出 CSV
              </button>
            </div>
          )}
        </div>

        {/* 1. 当前持仓表 */}
        {subTab === 'positions' && (
          <div className="overflow-x-auto">
            {positions.length === 0 ? (
              <div className="p-8 text-center space-y-1.5">
                <div className="text-sm text-slate-300">当前空仓（现金 {fmtCny(account.cash, false, 2)}）</div>
                <div className="text-xs text-slate-400">
                  {preview?.block_reason
                    ? `${preview.block_reason}；待行情转暖或触发买点后将按策略自动建仓。`
                    : '最新收盘暂无持仓；可切至「下日信号预览」查看候选标的，或在「初始化 / 重置」调整策略与风控。'}
                </div>
              </div>
            ) : (
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-slate-700 text-slate-400 text-left">
                    <th className="py-2.5 px-3">代码 / 名称</th>
                    <th className="py-2.5 px-3 text-right">股数</th>
                    <th className="py-2.5 px-3 text-right">成本价</th>
                    <th className="py-2.5 px-3 text-right">现价</th>
                    <th className="py-2.5 px-3 text-right">市值 / 占比</th>
                    <th className="py-2.5 px-3 text-right">浮盈 / 收益率</th>
                    <th className="py-2.5 px-3 text-right">
                      <span className="inline-flex items-center gap-1">
                        有效止损价
                        <HoverTip body="结合 ATR/固定硬止损与移动止盈线计算当前最高保护价，收盘跌破次日开盘卖出。">
                          <TipHintIcon />
                        </HoverTip>
                      </span>
                    </th>
                    <th className="py-2.5 px-3">建仓日 / 状态</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-700/60">
                  {positions.map(p => (
                    <tr key={p.symbol} className="hover:bg-slate-700/30">
                      <td className="py-2.5 px-3">
                        <div className="flex items-center gap-2">
                          <SymbolLink symbol={p.symbol} className="font-mono font-semibold text-blue-400 hover:underline" />
                          <span className="text-slate-200">{p.name}</span>
                        </div>
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono text-slate-200">{p.shares.toLocaleString()}</td>
                      <td className="py-2.5 px-3 text-right font-mono text-slate-300">¥{p.avg_cost.toFixed(2)}</td>
                      <td className="py-2.5 px-3 text-right font-mono text-white">¥{p.current_price.toFixed(2)}</td>
                      <td className="py-2.5 px-3 text-right font-mono">
                        <div className="text-white">{fmtCny(p.market_value, false, 0)}</div>
                        <div className="text-[11px] text-slate-400">{(p.weight * 100).toFixed(1)}%</div>
                      </td>
                      <td className={`py-2.5 px-3 text-right font-mono ${p.unrealized_pnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                        <div>{fmtCny(p.unrealized_pnl, true, 2)}</div>
                        <div className="text-[11px]">{fmtPct(p.return_pct)}</div>
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono">
                        <div className="text-amber-400">¥{p.stop_price.toFixed(2)}</div>
                        <div className="text-[11px] text-slate-400">
                          {p.stop_label} · 距 {(p.dist_to_stop * 100).toFixed(1)}%
                        </div>
                      </td>
                      <td className="py-2.5 px-3">
                        <div className="font-mono text-slate-300">
                          {p.entry_date} ({p.days_held}天)
                        </div>
                        <div className="flex flex-wrap gap-1 mt-1">
                          {p.pending_exit_reason ? (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-red-900/30 border border-red-700/50 text-red-400">
                              待卖顺延：{p.pending_exit_reason}
                            </span>
                          ) : p.t1_sellable ? (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-900/30 border border-green-800/60 text-green-400">
                              T+1 可卖
                            </span>
                          ) : (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-900/30 border border-amber-700/50 text-amber-400">
                              T+1 锁仓
                            </span>
                          )}
                          {p.suspended && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-700 text-slate-300">
                              停牌估值
                            </span>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}

        {/* 2. 下日信号预览 */}
        {subTab === 'signals' && preview && (
          <div className="p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="text-slate-300">
                基于 <span className="font-mono text-white">{preview.signal_date}</span> 收盘数据生成次日开盘计划 · 可用新仓槽位：
                <span className="font-mono font-semibold text-white ml-1">{preview.slots_available}</span>
                （当前有效上限 {preview.eff_max_pos} 只）
              </div>
              {preview.block_reason && (
                <span className="px-2 py-0.5 rounded bg-amber-900/30 border border-amber-700/50 text-amber-400">
                  {preview.block_reason}
                </span>
              )}
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {/* 拟卖出 */}
              <div className="rounded-lg border border-slate-700 bg-slate-900/30 p-3 space-y-2">
                <div className="text-xs font-semibold text-red-400">
                  次日拟卖出预警 ({preview.sells.length})
                </div>
                {preview.sells.length === 0 ? (
                  <div className="text-xs text-slate-400 py-4 text-center">无触发止损或调出持仓</div>
                ) : (
                  <div className="space-y-1.5">
                    {preview.sells.map(s => (
                      <div key={s.symbol} className="flex items-center justify-between text-xs bg-slate-800/80 rounded px-2.5 py-1.5">
                        <div className="flex items-center gap-2">
                          <SymbolLink symbol={s.symbol} className="font-mono font-semibold text-blue-400 hover:underline" />
                          <span className="text-slate-200">{s.name}</span>
                          <span className="text-slate-400 font-mono">{s.shares}股</span>
                        </div>
                        <div className="flex items-center gap-2">
                          <span className={`font-mono ${s.return_pct >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                            {fmtPct(s.return_pct)}
                          </span>
                          <span className="px-1.5 py-0.5 rounded bg-red-900/30 border border-red-700/50 text-red-400 text-[11px]">
                            {s.reason}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* 拟买入 */}
              <div className="rounded-lg border border-slate-700 bg-slate-900/30 p-3 space-y-2">
                <div className="text-xs font-semibold text-green-400">
                  次日拟买入候选 Top {preview.buys.length}
                </div>
                {preview.buys.length === 0 ? (
                  <div className="text-xs text-slate-400 py-4 text-center">
                    {preview.allow_new ? '当前无满足策略条件的买入候选' : '大盘温度风控暂停新开仓'}
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {preview.buys.map(b => (
                      <div key={b.symbol} className="flex items-center justify-between text-xs bg-slate-800/80 rounded px-2.5 py-1.5">
                        <div className="flex items-center gap-2">
                          <SymbolLink symbol={b.symbol} className="font-mono font-semibold text-blue-400 hover:underline" />
                          <span className="text-slate-200">{b.name}</span>
                          <span className="font-mono text-slate-400">¥{b.close.toFixed(2)}</span>
                        </div>
                        <div className="flex items-center gap-2 font-mono">
                          <span className="text-slate-300">
                            {b.score_label} {b.score_label === 'RS评分' ? fmtPct(b.score, 1) : b.score}
                          </span>
                          {b.affordable ? (
                            <span className="text-green-400">拟 {b.est_shares} 股</span>
                          ) : (
                            <span className="text-amber-400" title={`1手需 ${fmtCny(b.min_lot_cost)}`}>
                              超单仓预算
                            </span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* 3. 历史成交表 */}
        {subTab === 'trades' && (
          <div className="overflow-x-auto">
            {trades.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-400">暂无模拟成交记录</div>
            ) : (
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-slate-700 text-slate-400 text-left">
                    <th className="py-2.5 px-3">成交日期</th>
                    <th className="py-2.5 px-3">代码 / 名称</th>
                    <th className="py-2.5 px-3">方向</th>
                    <th className="py-2.5 px-3 text-right">股数</th>
                    <th className="py-2.5 px-3 text-right">成交价</th>
                    <th className="py-2.5 px-3 text-right">佣金+印花税</th>
                    <th className="py-2.5 px-3 text-right">盈亏 / 收益率</th>
                    <th className="py-2.5 px-3">原因</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-700/60">
                  {trades.map(t => (
                    <tr key={t.id} className="hover:bg-slate-700/30">
                      <td className="py-2 px-3 font-mono text-slate-300">{t.trade_date}</td>
                      <td className="py-2 px-3">
                        <div className="flex items-center gap-2">
                          <SymbolLink symbol={t.symbol} className="font-mono font-semibold text-blue-400 hover:underline" />
                          <span className="text-slate-200">{t.name}</span>
                        </div>
                      </td>
                      <td className="py-2 px-3">
                        <span
                          className={`px-1.5 py-0.5 rounded text-[11px] font-medium ${
                            t.action === 'BUY'
                              ? 'bg-green-900/30 border border-green-800/60 text-green-400'
                              : 'bg-red-900/30 border border-red-800/60 text-red-400'
                          }`}
                        >
                          {t.action === 'BUY' ? '买入' : '卖出'}
                        </span>
                      </td>
                      <td className="py-2 px-3 text-right font-mono text-slate-200">{t.shares.toLocaleString()}</td>
                      <td className="py-2 px-3 text-right font-mono text-white">¥{t.price.toFixed(2)}</td>
                      <td className="py-2 px-3 text-right font-mono text-slate-400">¥{t.commission.toFixed(2)}</td>
                      <td className="py-2 px-3 text-right font-mono">
                        {t.pnl == null ? (
                          <span className="text-slate-500">—</span>
                        ) : (
                          <span className={t.pnl >= 0 ? 'text-green-400' : 'text-red-400'}>
                            {fmtCny(t.pnl, true, 2)} ({fmtPct(t.ret)})
                          </span>
                        )}
                      </td>
                      <td className="py-2 px-3 text-slate-300">{t.reason || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
      </div>

      {showReset && (
        <ResetCNPortfolioModal
          account={account}
          onClose={() => setShowReset(false)}
          onDone={invalidateAll}
        />
      )}
    </div>
  )
}
