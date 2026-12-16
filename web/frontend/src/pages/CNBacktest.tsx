import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import ReactECharts from 'echarts-for-react'
import {
  getCnBoards,
  getCnBacktestHistory,
  getCnBacktestResult,
  getCnBacktestStatus,
  getCnFreshness,
  runCnBacktest,
  type CNBearMode,
  type CNBoardInfo,
  type CNBoardKey,
  type CNNEntryMode,
  type CNStrategyKey,
} from '../api/client'
import { queryKeys } from '../api/queryKeys'
import { useChartTheme } from '../hooks/useChartTheme'
import DatePicker, { dateToStr } from '../components/DatePicker'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'

const PERIODS = [
  { key: '3mo', label: '近3月' },
  { key: '6mo', label: '近6月' },
  { key: '1y',  label: '近1年' },
  { key: '2y',  label: '近2年' },
]

function pct(v: number | null | undefined) {
  if (v == null || !Number.isFinite(v)) return '-'
  return (v >= 0 ? '+' : '') + (v * 100).toFixed(1) + '%'
}

function fmtCny(v: number | null | undefined) {
  if (v == null || !Number.isFinite(v)) return '-'
  return '¥' + Math.round(v).toLocaleString('zh-CN')
}

const CN_TOOLTIPS = {
  cn_rs_momentum: {
    title: 'RS 趋势动量',
    body: '计算个股相对本板块基准（沪深300 / 创业板指 / 科创50）的区间超额收益，T 日收盘同时满足 RS > 0、均线多头（收盘 > EMA21/MA60 且 EMA7 > EMA21）、距 60 日高点 ≤ 5%、放量 ≥ 1.2 倍、回撤未超 25% 且未逼近涨停时，T+1 开盘买入；持仓期配合硬止损、ATR 与移动止盈风控。',
  },
  cn_rotation: {
    title: '周期动能轮动',
    body: '每隔「调仓周期」个交易日对本板块全部可交易股票做横截面打分排名（20日超额 30% + 60日超额 25% + 5日超额 15% + 20日趋势平滑度 R² 15% + 量能比 15%，映射 0–10 分），T+1 开盘调仓持有得分前 TopN 标的；跌出候选池或触及硬止损时卖出换仓。',
  },
  cn_n_wave: {
    title: '首板回踩 N 字突破',
    body: '识别放量真换手首板/起爆大阳（剔除一字闷板与高位末棒），随后在 2~N 日回踩期内严守首板开盘价成本底线并缩量洗清浮筹，待 T 日右侧转阳点火（主板/科创默认放量反包突破颈线，创业板默认缩量回踩站回 EMA7）时 T+1 开盘介入二波，配合 12 日紧凑时间止损与移动止盈。',
  },
  regime_enabled: {
    title: '三级大盘温度自适应风控',
    body: '以「基准指数 MA20/MA60 趋势分（±0.5）+ 板块内站上 MA60 宽度分（±0.5）」合成大盘温度 [-1, +1]，叠加 20 日急跌熔断（主板 -8% / 双创 -10%）：强市（≥ +0.25）满额开仓；震荡（-0.15 ~ +0.25）最大持仓减半且移动止盈收紧 ×0.75；弱市（< -0.15）或熔断禁止新建仓。取消勾选则进入裸策略对照模式。',
  },
  force_flat_in_bear: {
    title: '弱市 / 熔断强制清仓',
    body: '默认弱市仅禁止新开仓并收紧既有持仓移动止盈（×0.65）。勾选后，一旦大盘温度进入弱市避险或触发基准 20 日急跌熔断，T+1 开盘将全部已有持仓强制清仓（受 T+1 锁仓、一字跌停或停牌限制的仓位顺延至次日卖出）。',
  },
  breadth_override: {
    title: '放宽结构性行情（宽度覆盖）',
    body: '用于应对「权重股压制指数、但中小盘普遍走强」的分化行情。当大盘温度因指数偏弱跌破 -0.15 且未触发急跌熔断时，若板块内站上 MA60 的股票占比 ≥ 设定阈值，则自动从「弱市禁止开仓」放宽为「震荡轻仓防守」；已触发急跌熔断时不放宽。',
  },
  pos_sizing: {
    title: '最大持仓 / 单仓%',
    body: '最多同时持有的股票数量，以及单只股票建仓时占当前总资产的目标上限比例（按板块最小整手数向下取整：主板/创业板 100 股起，科创板 200 股起）。',
  },
  rs_period: {
    title: 'RS 周期',
    body: '计算个股相对板块基准超额收益的回看交易日数（主板默认 63 日约一季，创业板/科创板波动更快默认 40 日）。',
  },
  stop_loss: {
    title: '硬止损%',
    body: '单笔持仓相对买入成本的最大允许亏损幅度（负数，如 -8%），收盘触及后 T+1 开盘止损卖出；双创因 ±20% 涨跌停默认预设更宽。',
  },
  trail_activate: {
    title: '止盈触发%',
    body: '持仓浮盈达到该比例后激活移动止盈跟踪；当收盘价相对持仓最高价回撤超过阈值（主板 -6%、双创 -8%/-9%，震荡/弱市会自动收紧）时触发止盈保护。',
  },
  rebalance_days: {
    title: '调仓周期（交易日）',
    body: '周期动能轮动策略每隔多少个交易日重新打分并调仓一次（主板默认 10 日，创业板/科创板默认 5 日）。',
  },
  rotation_top_n: {
    title: '轮动 TopN',
    body: '每次调仓时选取综合动能评分排名前 N 位的股票作为目标持仓池（实际持仓数同时受「最大持仓」和大盘温度仓位上限约束）。',
  },
  n_entry_mode: {
    title: 'N 字二波买点模式',
    body: '自适应：主板/科创采用「放量反包突破」，创业板采用「缩量回踩转阳」；也可手动固定为放量反包、回踩转阳或双买点融合。',
  },
  max_pullback_days: {
    title: '最大回踩天数',
    body: '从放量首板/起爆日算起，允许缩量消化整理的最大交易日窗口（默认 10 日，区间 2 ~ N 日且期间收盘不破首板开盘价）。',
  },
  shrink_vol_ratio: {
    title: '缩量阈值%',
    body: '回踩洗盘期最低单日成交量相对于首板当日成交量的上限比例（默认 60%，越低代表浮筹洗盘越彻底）。',
  },
} as const

const CN_BACKTEST_RULES = [
  '三板块严格独立回测：主板（±10%，沪深300）、创业板（±20%，创业板指）、科创板（±20%，科创50），默认剔除 ST/*ST 与北交所。',
  '真实 A 股撮合：T+1 锁仓（当日买次日方可卖）、全板块 100 股整手（科创板 200 股起步）、一字涨停跳过、一字跌停/停牌卖出顺延，并计入双向佣金与卖出印花税。',
  '所有信号严格遵循 T 日收盘判定、T+1 开盘撮合，杜绝前瞻偏差；点击成交记录中的股票代码可查看 K 线详情。',
]

function SummaryCard({ label, value, color }: { label: string; value: string; color?: string }) {
  return (
    <div className="bg-slate-700/50 rounded-lg p-3 border border-slate-600/50">
      <div className="text-xs text-slate-400 mb-1">{label}</div>
      <div className={`text-base font-semibold ${color ?? 'text-white'}`}>{value}</div>
    </div>
  )
}

function CNEquityChart({
  data,
  benchmarkName,
}: {
  data: { date: string; equity: number; bench_equity: number }[]
  benchmarkName: string
}) {
  const ct = useChartTheme()
  const chartColors = useMemo(() => {
    const cs = getComputedStyle(document.documentElement)
    return {
      axis: ct.axis,
      grid: cs.getPropertyValue('--color-slate-700').trim() || ct.grid,
      border: ct.border,
    }
  }, [ct])

  if (!data.length) return null
  const option = {
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    legend: { data: ['策略净值', benchmarkName], textStyle: { color: chartColors.axis }, top: 0 },
    grid: { left: 68, right: 20, top: 32, bottom: 40 },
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
        formatter: (v: number) => '¥' + (v / 10000).toFixed(0) + '万',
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
        lineStyle: { color: '#3b82f6', width: 2 },
      },
      {
        name: benchmarkName,
        type: 'line',
        smooth: true,
        symbol: 'none',
        data: data.map(d => d.bench_equity),
        lineStyle: { color: '#94a3b8', width: 1.5, type: 'dashed' },
      },
    ],
  }
  return <ReactECharts option={option} notMerge style={{ height: 290 }} />
}

function formatRegimeTag(p: {
  regime_enabled?: boolean
  bear_mode?: CNBearMode
  force_flat_in_bear?: boolean
  breadth_override_pct?: number | null
}) {
  if (p.bear_mode === 'off' || p.regime_enabled === false) return '关闭风控'
  const parts: string[] = []
  if (p.bear_mode === 'guarded_bear') {
    parts.push('受控轻仓(熔断0仓)')
  } else if (p.bear_mode === 'light_bear') {
    parts.push('弱市轻仓(1槽)')
  } else if (p.bear_mode === 'strict_zero' || p.force_flat_in_bear) {
    parts.push('严格0仓')
  } else {
    parts.push('标准风控')
  }
  if (p.breadth_override_pct != null) {
    parts.push(`宽度≥${Math.round(p.breadth_override_pct * 100)}%`)
  }
  return parts.join(' · ')
}

function CNBacktestResult({ taskId }: { taskId: string }) {
  const qc = useQueryClient()
  const { data: status } = useQuery({
    queryKey: queryKeys.cn.btStatus(taskId),
    queryFn: () => getCnBacktestStatus(taskId),
    refetchInterval: q => (q.state.data?.status === 'running' || q.state.data?.status === 'pending' ? 1500 : false),
  })
  const { data: result } = useQuery({
    queryKey: queryKeys.cn.btResult(taskId),
    queryFn: () => getCnBacktestResult(taskId),
    enabled: status?.status === 'completed',
  })

  useEffect(() => {
    if (status?.status === 'completed' || status?.status === 'failed') {
      qc.invalidateQueries({ queryKey: queryKeys.cn.btHistory })
    }
  }, [status?.status, taskId, qc])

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
        <div className="text-slate-400 text-sm mb-2">A 股回测执行中...</div>
        <div className="w-48 h-1.5 bg-slate-700 rounded-full mx-auto overflow-hidden">
          <div className="h-full bg-amber-500 rounded-full animate-pulse w-3/4" />
        </div>
      </div>
    )
  }

  const s = result.summary
  const p = result.params
  const trades = result.trades ?? []
  const wins = trades.filter((t: any) => t.pnl > 0)

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <SummaryCard label="总收益率" value={pct(s.total_return)} color={s.total_return >= 0 ? 'text-green-400' : 'text-red-400'} />
        <SummaryCard label="年化收益" value={pct(s.annual_return)} color={s.annual_return >= 0 ? 'text-green-400' : 'text-red-400'} />
        <SummaryCard label={`超额收益 vs ${s.benchmark_name}`} value={pct(s.excess_return)} color={s.excess_return >= 0 ? 'text-green-400' : 'text-red-400'} />
        <SummaryCard label={`${s.benchmark_name} 同期`} value={pct(s.bench_return)} />
        <SummaryCard label="Sharpe" value={Number(s.sharpe ?? 0).toFixed(2)} />
        <SummaryCard label="最大回撤" value={pct(s.max_drawdown)} color="text-red-400" />
        <SummaryCard label="胜率" value={pct(s.win_rate)} />
        <SummaryCard label="交易笔数" value={`${s.total_trades}（均持 ${s.avg_hold_days} 天）`} />
        <SummaryCard label="涨停跳过 / 跌停顺延" value={`${s.limit_up_skipped} / ${s.limit_down_deferred}`} />
        <SummaryCard label="温度(强 / 震荡 / 弱)" value={`${s.bull_days} / ${s.neutral_days} / ${s.bear_days} 天`} />
      </div>

      <div className="bg-slate-800 rounded-lg border border-slate-700 p-4">
        <div className="flex items-center justify-between mb-3">
          <div className="text-sm text-slate-300 font-medium">
            {p.board_name}（{p.universe_count} 只）· 净值曲线 vs {s.benchmark_name}
            <span className="ml-2 px-2 py-0.5 text-xs rounded bg-slate-700 text-slate-300 border border-slate-600">
              {formatRegimeTag(p)}
            </span>
          </div>
          <div className="text-xs text-slate-400">
            {p.start} ~ {p.end}
          </div>
        </div>
        <CNEquityChart data={result.equity_curve ?? []} benchmarkName={s.benchmark_name || '基准'} />
        <div className="mt-2 text-xs text-slate-400 text-right">
          初始资金：{fmtCny(s.initial_cash)} → 最终净值：{fmtCny(s.final_equity)} ｜ 佣金+印花税：{fmtCny(s.total_commission)}
          {s.suspended_deferred > 0 && ` ｜ 停牌顺延 ${s.suspended_deferred} 次`}
        </div>
      </div>

      <div className="bg-slate-800 rounded-lg border border-slate-700">
        <div className="px-4 py-3 border-b border-slate-700 text-sm font-medium text-slate-300">
          已平仓交易（{trades.length} 笔，胜 {wins.length} 笔）
        </div>
        <div className="overflow-x-auto max-h-72">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-slate-800">
              <tr className="text-slate-400 border-b border-slate-700">
                {['代码', '名称', '买入日', '卖出日', '股数', '持仓天', '买入价', '卖出价', '收益率', '盈亏', '原因'].map(h => (
                  <th key={h} className="text-left px-3 py-2 font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-700/50">
              {trades.map((t: any, i: number) => (
                <tr key={i} className="hover:bg-slate-700/30">
                  <td className="px-3 py-1.5 font-mono font-semibold text-white">
                    <SymbolLink symbol={t.symbol} />
                  </td>
                  <td className="px-3 py-1.5 text-slate-300">{t.name}</td>
                  <td className="px-3 py-1.5 text-slate-400">{t.entry_date}</td>
                  <td className="px-3 py-1.5 text-slate-400">{t.exit_date}</td>
                  <td className="px-3 py-1.5 font-mono text-slate-300">{t.qty}</td>
                  <td className="px-3 py-1.5 font-mono text-slate-300">{t.days_held}</td>
                  <td className="px-3 py-1.5 font-mono text-slate-300">¥{Number(t.entry_price).toFixed(2)}</td>
                  <td className="px-3 py-1.5 font-mono text-slate-300">¥{Number(t.exit_price).toFixed(2)}</td>
                  <td className={`px-3 py-1.5 font-mono ${t.return >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    {pct(t.return)}
                  </td>
                  <td className={`px-3 py-1.5 font-mono ${t.pnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    {t.pnl >= 0 ? '+' : ''}¥{Number(t.pnl).toFixed(0)}
                  </td>
                  <td className="px-3 py-1.5 text-slate-400">{t.exit_reason}</td>
                </tr>
              ))}
              {!trades.length && (
                <tr>
                  <td colSpan={11} className="px-4 py-6 text-center text-slate-400">该区间无已平仓交易</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

export default function CNBacktest() {
  const { data: boards = [] } = useQuery({ queryKey: ['cn-boards'], queryFn: getCnBoards })
  const [board, setBoard] = useState<CNBoardKey>('main')
  const [strategy, setStrategy] = useState<CNStrategyKey>('cn_rs_momentum')
  const [useCustomDate, setUseCustomDate] = useState(false)
  const [period, setPeriod] = useState('1y')
  const [startDate, setStartDate] = useState(() => {
    const d = new Date()
    d.setFullYear(d.getFullYear() - 1)
    return dateToStr(d)
  })
  const [endDate, setEndDate] = useState(() => dateToStr(new Date()))
  const [initialCash, setInitialCash] = useState(500_000)
  const [maxPos, setMaxPos] = useState(6)
  const [posPct, setPosPct] = useState(15)
  const [rsPeriod, setRsPeriod] = useState(63)
  const [stopLossPct, setStopLossPct] = useState(-8)
  const [trailActivatePct, setTrailActivatePct] = useState(12)
  const [trailStopPct, setTrailStopPct] = useState(-6)
  const [rebalanceDays, setRebalanceDays] = useState(10)
  const [rotationTopN, setRotationTopN] = useState(5)
  const [nEntryMode, setNEntryMode] = useState<CNNEntryMode>('auto')
  const [maxPullbackDays, setMaxPullbackDays] = useState(10)
  const [shrinkVolPct, setShrinkVolPct] = useState(60)
  const [bearMode, setBearMode] = useState<CNBearMode>('strict_zero')
  const [enableBreadthOverride, setEnableBreadthOverride] = useState(false)
  const [breadthOverridePct, setBreadthOverridePct] = useState(55)
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null)

  const currentBoard: CNBoardInfo | undefined = boards.find(b => b.key === board)

  // 切换板块时同步该板块默认参数预设
  useEffect(() => {
    if (!currentBoard) return
    const d = currentBoard.defaults
    setMaxPos(d.max_positions)
    setPosPct(Math.round(d.position_pct * 100))
    setRsPeriod(d.rs_period)
    setStopLossPct(Math.round(d.stop_loss_pct * 100))
    setTrailActivatePct(Math.round(d.trail_activate_pct * 100))
    setTrailStopPct(Math.round(d.trail_stop_pct * 100))
    setRebalanceDays(d.rebalance_days)
    setRotationTopN(d.rotation_top_n)
  }, [board, currentBoard?.key])

  const { data: freshness } = useQuery({
    queryKey: ['cn-freshness', board],
    queryFn: () => getCnFreshness(board),
  })
  const { data: historyData } = useQuery({
    queryKey: ['cn-bt-history'],
    queryFn: () => getCnBacktestHistory(20),
  })

  const mut = useMutation({
    mutationFn: runCnBacktest,
    onSuccess: d => {
      setActiveTaskId(d.task_id)
    },
  })

  const handleRun = () => {
    mut.mutate({
      board,
      strategy,
      period,
      start: useCustomDate ? startDate : undefined,
      end: useCustomDate ? endDate : undefined,
      initial_cash: initialCash,
      max_positions: maxPos,
      position_pct: posPct / 100,
      stop_loss_pct: stopLossPct / 100,
      trail_activate_pct: trailActivatePct / 100,
      trail_stop_pct: trailStopPct / 100,
      rs_period: rsPeriod,
      rebalance_days: rebalanceDays,
      rotation_top_n: rotationTopN,
      n_entry_mode: nEntryMode,
      max_pullback_days: maxPullbackDays,
      shrink_vol_ratio: shrinkVolPct / 100,
      regime_enabled: bearMode !== 'off',
      bear_mode: bearMode,
      breadth_override_pct: bearMode !== 'off' && enableBreadthOverride ? breadthOverridePct / 100 : null,
      force_flat_in_bear: bearMode === 'strict_zero',
    })
  }

  return (
    <div className="space-y-4">
      <div className="bg-slate-800 rounded-lg border border-slate-700 p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-semibold text-slate-100">A 股分板块策略回测</h1>
              <PageRuleTip title="A 股回测规则与边界" items={CN_BACKTEST_RULES} />
            </div>
            <p className="text-xs text-slate-400 mt-0.5">
              {currentBoard?.description ?? '主板 / 创业板 / 科创板严格拆池独立运行'}
              {freshness && ` · 当前池本地可用 ${freshness.up_to_date_count + freshness.behind_recent_count + freshness.long_stale_count}/${freshness.total_symbols} 只`}
            </p>
          </div>
          <div className="flex items-center gap-1.5 bg-slate-900/60 p-1 rounded-lg border border-slate-700">
            {(['main', 'chinext', 'star'] as CNBoardKey[]).map(b => {
              const info = boards.find(x => x.key === b)
              const label = info ? `${info.name}（±${Math.round(info.limit_pct * 100)}%）` : b
              return (
                <button
                  key={b}
                  onClick={() => setBoard(b)}
                  className={`px-3 py-1.5 text-xs rounded-md font-medium transition-colors ${
                    board === b
                      ? 'bg-blue-600 text-white'
                      : 'text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  {label}
                </button>
              )
            })}
          </div>
        </div>

        {/* 策略与参数行 */}
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3 pt-2 border-t border-slate-700/70">
          <div>
            <label className="block text-xs text-slate-400 mb-1">策略模式</label>
            <div className="flex gap-1">
              {[
                { key: 'cn_rs_momentum' as CNStrategyKey, label: 'RS动量', tip: CN_TOOLTIPS.cn_rs_momentum },
                { key: 'cn_n_wave' as CNStrategyKey, label: '首板N字', tip: CN_TOOLTIPS.cn_n_wave },
                { key: 'cn_rotation' as CNStrategyKey, label: '周期轮动', tip: CN_TOOLTIPS.cn_rotation },
              ].map((st, idx) => (
                <HoverTip
                  key={st.key}
                  title={st.tip.title}
                  body={st.tip.body}
                  placement="bottom"
                  align={idx === 0 ? 'left' : 'center'}
                  className="flex-1 min-w-0"
                >
                  <button
                    type="button"
                    onClick={() => setStrategy(st.key)}
                    className={`w-full px-1.5 py-1.5 text-xs whitespace-nowrap rounded border transition-colors ${
                      strategy === st.key
                        ? 'bg-blue-600 border-blue-500 text-white font-medium'
                        : 'bg-slate-700/60 border-slate-600 text-slate-300 hover:bg-slate-700'
                    }`}
                  >
                    {st.label}
                  </button>
                </HoverTip>
              ))}
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="text-xs text-slate-400">回测区间</label>
              <button
                type="button"
                onClick={() => setUseCustomDate(v => !v)}
                className="text-xs text-blue-400 hover:underline"
              >
                {useCustomDate ? '切换快捷周期' : '自定义日期'}
              </button>
            </div>
            {!useCustomDate ? (
              <div className="flex gap-1">
                {PERIODS.map(p => (
                  <button
                    key={p.key}
                    onClick={() => setPeriod(p.key)}
                    className={`flex-1 py-1.5 text-xs rounded border ${
                      period === p.key
                        ? 'bg-blue-600 border-blue-500 text-white'
                        : 'bg-slate-700/60 border-slate-600 text-slate-300'
                    }`}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            ) : (
              <div className="flex items-center gap-2">
                <DatePicker value={startDate} onChange={setStartDate} />
                <span className="text-slate-500 text-xs">~</span>
                <DatePicker value={endDate} onChange={setEndDate} />
              </div>
            )}
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs text-slate-400 mb-1">初始资金 (¥)</label>
              <input
                type="number"
                value={initialCash}
                onChange={e => setInitialCash(Number(e.target.value) || 500000)}
                className="w-full px-2.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
              />
            </div>
            <div>
              <HoverTip title={CN_TOOLTIPS.pos_sizing.title} body={CN_TOOLTIPS.pos_sizing.body} align="center" className="mb-1">
                <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                  最大持仓 / 单仓%
                  <TipHintIcon />
                </label>
              </HoverTip>
              <div className="flex gap-1">
                <input
                  type="number"
                  min={1}
                  max={15}
                  value={maxPos}
                  onChange={e => setMaxPos(Number(e.target.value) || 5)}
                  className="w-1/2 px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
                <input
                  type="number"
                  min={5}
                  max={50}
                  value={posPct}
                  onChange={e => setPosPct(Number(e.target.value) || 15)}
                  className="w-1/2 px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
            </div>
          </div>

          {strategy === 'cn_rs_momentum' ? (
            <div className="grid grid-cols-3 gap-2">
              <div>
                <HoverTip title={CN_TOOLTIPS.rs_period.title} body={CN_TOOLTIPS.rs_period.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    RS周期
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  value={rsPeriod}
                  onChange={e => setRsPeriod(Number(e.target.value) || 63)}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
              <div>
                <HoverTip title={CN_TOOLTIPS.stop_loss.title} body={CN_TOOLTIPS.stop_loss.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    硬止损%
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  value={stopLossPct}
                  onChange={e => setStopLossPct(Number(e.target.value) || -8)}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
              <div>
                <HoverTip title={CN_TOOLTIPS.trail_activate.title} body={CN_TOOLTIPS.trail_activate.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    止盈触发%
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  value={trailActivatePct}
                  onChange={e => setTrailActivatePct(Number(e.target.value) || 12)}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
            </div>
          ) : strategy === 'cn_n_wave' ? (
            <div className="grid grid-cols-3 gap-2">
              <div>
                <HoverTip title={CN_TOOLTIPS.n_entry_mode.title} body={CN_TOOLTIPS.n_entry_mode.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    买点模式
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <select
                  value={nEntryMode}
                  onChange={e => setNEntryMode(e.target.value as CNNEntryMode)}
                  className="w-full px-1.5 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                >
                  <option value="auto">自适应</option>
                  <option value="breakout">放量反包</option>
                  <option value="pullback">回踩转阳</option>
                  <option value="combo">双买点</option>
                </select>
              </div>
              <div>
                <HoverTip title={CN_TOOLTIPS.max_pullback_days.title} body={CN_TOOLTIPS.max_pullback_days.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    回踩窗(日)
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  min={3}
                  max={20}
                  value={maxPullbackDays}
                  onChange={e => setMaxPullbackDays(Math.max(3, Math.min(20, Number(e.target.value) || 10)))}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
              <div>
                <HoverTip title={CN_TOOLTIPS.shrink_vol_ratio.title} body={CN_TOOLTIPS.shrink_vol_ratio.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    缩量%
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  min={30}
                  max={90}
                  value={shrinkVolPct}
                  onChange={e => setShrinkVolPct(Math.max(30, Math.min(90, Number(e.target.value) || 60)))}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-3 gap-2">
              <div>
                <HoverTip title={CN_TOOLTIPS.rebalance_days.title} body={CN_TOOLTIPS.rebalance_days.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    调仓周期(日)
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  min={1}
                  max={30}
                  value={rebalanceDays}
                  onChange={e => setRebalanceDays(Number(e.target.value) || 5)}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
              <div>
                <HoverTip title={CN_TOOLTIPS.rotation_top_n.title} body={CN_TOOLTIPS.rotation_top_n.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    轮动TopN
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  min={1}
                  max={15}
                  value={rotationTopN}
                  onChange={e => setRotationTopN(Number(e.target.value) || 5)}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
              <div>
                <HoverTip title={CN_TOOLTIPS.stop_loss.title} body={CN_TOOLTIPS.stop_loss.body} align="right" className="mb-1">
                  <label className="inline-flex items-center text-xs text-slate-400 cursor-help">
                    硬止损%
                    <TipHintIcon />
                  </label>
                </HoverTip>
                <input
                  type="number"
                  value={stopLossPct}
                  onChange={e => setStopLossPct(Number(e.target.value) || -8)}
                  className="w-full px-2 py-1.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100"
                />
              </div>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-700/70">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-slate-300">
            <HoverTip
              title={CN_TOOLTIPS.regime_enabled.title}
              body="严格避险(0仓)：BEAR 期禁开新仓并清仓；受控轻仓(熔断0仓)：非急跌熔断的慢跌 BEAR 期允许 1 槽 Top 10% 龙头，触发 20 日急跌熔断时强制 0 新仓；弱市轻仓(1槽 Top 5%)：全程 BEAR 允许 1 槽；关闭：裸策略对照。"
              placement="top"
              align="left"
            >
              <span className="inline-flex items-center font-medium text-slate-200">
                大盘熊市风控模式
                <TipHintIcon />
              </span>
            </HoverTip>

            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  { v: 'strict_zero', label: '严格避险(0仓)' },
                  { v: 'guarded_bear', label: '受控轻仓(熔断0仓)' },
                  { v: 'light_bear', label: '弱市轻仓(1槽 Top5%)' },
                  { v: 'off', label: '关闭' },
                ] as const
              ).map(opt => (
                <button
                  key={opt.v}
                  type="button"
                  onClick={() => setBearMode(opt.v)}
                  className={`px-2.5 py-1 rounded text-xs font-medium border transition-colors ${
                    bearMode === opt.v
                      ? 'bg-blue-600 text-white border-blue-500'
                      : 'bg-slate-900 text-slate-300 border-slate-700 hover:border-slate-500'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            {bearMode !== 'off' ? (
              <HoverTip
                title={CN_TOOLTIPS.breadth_override.title}
                body={CN_TOOLTIPS.breadth_override.body}
                placement="top"
                align="left"
              >
                <div className="flex items-center gap-1.5">
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={enableBreadthOverride}
                      onChange={e => setEnableBreadthOverride(e.target.checked)}
                      className="rounded border-slate-600"
                    />
                    <span>放宽结构性行情（MA60宽度 ≥</span>
                  </label>
                  <input
                    type="number"
                    min={30}
                    max={85}
                    disabled={!enableBreadthOverride}
                    value={breadthOverridePct}
                    onChange={e => setBreadthOverridePct(Math.max(30, Math.min(85, Number(e.target.value) || 55)))}
                    className="w-14 px-1.5 py-0.5 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 disabled:opacity-50"
                  />
                  <span className="inline-flex items-center">
                    % 转震荡轻仓）
                    <TipHintIcon />
                  </span>
                </div>
              </HoverTip>
            ) : (
              <span className="text-amber-400">
                裸策略对照模式：不限制弱市开仓，仅保留个股止损与 T+1/涨跌停规则
              </span>
            )}
          </div>
          <button
            onClick={handleRun}
            disabled={mut.isPending}
            className="px-4 py-1.5 text-sm font-medium bg-blue-600 hover:bg-blue-500 text-white rounded-md disabled:opacity-50"
          >
            {mut.isPending ? '提交中...' : '运行 A 股回测'}
          </button>
        </div>

        {mut.isError && (
          <div className="bg-red-900/30 border border-red-800 rounded p-3 text-xs text-red-300">
            {(mut.error as any)?.response?.data?.detail || (mut.error as Error)?.message || '提交失败'}
          </div>
        )}
      </div>

      {activeTaskId && <CNBacktestResult taskId={activeTaskId} />}

      {/* 历史记录 */}
      {historyData?.items && historyData.items.length > 0 && (
        <div className="bg-slate-800 rounded-lg border border-slate-700 p-4">
          <div className="text-sm font-medium text-slate-300 mb-2">最近回测记录</div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-slate-400 border-b border-slate-700">
                  {['时间', '板块', '策略', '风控模式', '区间', '总收益', '超额收益', 'Sharpe', '最大回撤', '操作'].map(h => (
                    <th key={h} className="text-left px-2.5 py-1.5 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-700/50">
                {historyData.items.map((item: any) => (
                  <tr key={item.task_id} className="hover:bg-slate-700/30">
                    <td className="px-2.5 py-1.5 text-slate-400">{item.created_at}</td>
                    <td className="px-2.5 py-1.5 text-slate-200">{item.board_name ?? item.board}</td>
                    <td className="px-2.5 py-1.5 text-slate-300">
                      {item.strategy === 'cn_rotation'
                        ? '周期动能轮动'
                        : item.strategy === 'cn_n_wave'
                          ? '首板回踩N字'
                          : 'RS 趋势动量'}
                    </td>
                    <td className="px-2.5 py-1.5 text-slate-300">
                      {formatRegimeTag(item)}
                    </td>
                    <td className="px-2.5 py-1.5 text-slate-400">{item.start} ~ {item.end}</td>
                    <td className={`px-2.5 py-1.5 font-mono ${(item.total_return ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {pct(item.total_return)}
                    </td>
                    <td className={`px-2.5 py-1.5 font-mono ${(item.excess_return ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {pct(item.excess_return)}
                    </td>
                    <td className="px-2.5 py-1.5 font-mono text-slate-300">{item.sharpe ?? '-'}</td>
                    <td className="px-2.5 py-1.5 font-mono text-red-400">{pct(item.max_drawdown)}</td>
                    <td className="px-2.5 py-1.5">
                      <button
                        onClick={() => setActiveTaskId(item.task_id)}
                        className="text-blue-400 hover:underline"
                      >
                        查看
                      </button>
                    </td>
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
