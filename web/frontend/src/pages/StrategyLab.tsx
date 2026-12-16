import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  type LabEquityPoint,
  type LabMarket,
  type LabPortfolioDetail,
  type LabStatus,
  deleteLabPortfolio,
  getLabPortfolioDetail,
  getLabPortfolioEquity,
  getLabPortfolioTrades,
  listLabPortfolios,
  setLabPrimaryPortfolio,
  stepAllLabPortfolios,
  stepLabPortfolio,
  updateLabPortfolioStatus,
} from '../api/client'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'
import { invalidateLabDomain, queryKeys } from '../api/queryKeys'
import { fmtMoney, fmtPct, fmtRawPct, fmtSignedMoney } from '../utils/format'
import { LabEquityChart, MultiPortfolioCompareChart } from './lab/LabCharts'
import { CreateOrCloneModal, ParamsSnapshotModal } from './lab/LabModals'
import { exportTradesCsv, getLabRules, pluginBadges, statusMeta } from './lab/labHelpers'

// ── 主页面 ──────────────────────────────────────────────────

export default function StrategyLab({ market: activeMarket = 'us' }: { market?: LabMarket }) {
  const qc = useQueryClient()
  const [statusFilter, setStatusFilter] = useState<'active' | 'all' | LabStatus>('active')
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [compareIds, setCompareIds] = useState<number[]>([])
  const compareInitRef = useRef<boolean>(false)
  const [modalState, setModalState] = useState<{ mode: 'create' | 'clone'; cloneFrom: LabPortfolioDetail['portfolio'] | null } | null>(null)
  const [showParamsModal, setShowParamsModal] = useState(false)
  const [tradeSleeveFilter, setTradeSleeveFilter] = useState<'all' | 'main' | 'bullet'>('all')
  const [tradeWarmupFilter, setTradeWarmupFilter] = useState<'all' | 'forward' | 'warmup'>('all')
  const [actionMsg, setActionMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)

  const portfoliosQ = useQuery({
    queryKey: queryKeys.lab.portfolios(activeMarket, true),
    queryFn: () => listLabPortfolios(activeMarket, true),
    refetchInterval: 30_000,
  })

  const filteredCards = useMemo(() => {
    const all = portfoliosQ.data || []
    return all.filter(c => {
      if (c.market !== activeMarket) return false
      if (statusFilter === 'active') return c.status !== 'archived'
      if (statusFilter !== 'all' && c.status !== statusFilter) return false
      return true
    })
  }, [portfoliosQ.data, activeMarket, statusFilter])

  // 默认选中当前市场的第一个（优先主组合 / 当前过滤结果第一条；空结果时清空选中态）
  useEffect(() => {
    if (!portfoliosQ.data) return
    if (!filteredCards.length) {
      if (selectedId != null) setSelectedId(null)
      return
    }
    if (selectedId == null || !filteredCards.some(c => c.id === selectedId)) {
      const prim = filteredCards.find(c => c.is_primary) ?? filteredCards[0]
      setSelectedId(prim.id)
    }
  }, [filteredCards, selectedId, portfoliosQ.data])

  // 首次进入且存在 >= 2 个组合时，默认勾选前 4 个用于同市场对比图
  useEffect(() => {
    if (compareInitRef.current) return
    if (filteredCards.length >= 2) {
      compareInitRef.current = true
      setCompareIds(filteredCards.slice(0, 4).map(c => c.id))
    }
  }, [filteredCards])

  const selectedCompareCards = useMemo(
    () => filteredCards.filter(c => compareIds.includes(c.id)),
    [filteredCards, compareIds],
  )

  const compareCurvesMap = useQueries({
    queries: selectedCompareCards.map(c => ({
      queryKey: queryKeys.lab.equity(c.id),
      queryFn: () => getLabPortfolioEquity(c.id, 1000),
      staleTime: 30_000,
    })),
    combine: results => {
      const out: Record<number, LabEquityPoint[]> = {}
      selectedCompareCards.forEach((c, idx) => {
        out[c.id] = results[idx]?.data || []
      })
      return out
    },
  })

  const detailQ = useQuery({
    queryKey: queryKeys.lab.detail(selectedId),
    queryFn: () => getLabPortfolioDetail(selectedId!, true),
    enabled: selectedId != null,
  })

  const equityQ = useQuery({
    queryKey: queryKeys.lab.equity(selectedId),
    queryFn: () => getLabPortfolioEquity(selectedId!, 1000),
    enabled: selectedId != null,
  })

  const tradesQ = useQuery({
    queryKey: queryKeys.lab.trades(selectedId, tradeSleeveFilter, tradeWarmupFilter),
    queryFn: () =>
      getLabPortfolioTrades(selectedId!, {
        sleeve: tradeSleeveFilter === 'all' ? undefined : tradeSleeveFilter,
        is_warmup: tradeWarmupFilter === 'all' ? undefined : tradeWarmupFilter === 'warmup' ? 1 : 0,
        limit: 500,
      }),
    enabled: selectedId != null,
  })

  const invalidateAll = (id?: number | null) => {
    invalidateLabDomain(qc, id)
  }

  const stepOneMut = useMutation({
    mutationFn: (id: number) => stepLabPortfolio(id),
    onSuccess: (res, id) => {
      const processed = res?.step?.advanced_days ?? res?.step?.processed_days ?? 0
      const msg = processed > 0 ? `已推进 ${processed} 个交易日` : '已是最新闭市日，无需重复推进'
      setActionMsg({ type: 'ok', text: msg })
      invalidateAll(id)
    },
    onError: (err: any) => {
      setActionMsg({ type: 'err', text: err?.response?.data?.detail || err?.message || '推进失败' })
    },
  })

  const stepAllMut = useMutation({
    mutationFn: () => stepAllLabPortfolios(activeMarket),
    onSuccess: (res: any) => {
      const okCnt = res?.succeeded ?? 0
      const failCnt = res?.failed ?? 0
      setActionMsg({
        type: failCnt > 0 ? 'err' : 'ok',
        text: `${activeMarket === 'us' ? '美股' : 'A 股'}批量推进完成：成功 ${okCnt} 个${failCnt > 0 ? `，失败 ${failCnt} 个` : ''}`,
      })
      qc.invalidateQueries({ queryKey: ['lab-portfolios'] })
      if (selectedId != null) invalidateAll(selectedId)
    },
    onError: (err: any) => {
      setActionMsg({ type: 'err', text: err?.response?.data?.detail || err?.message || '批量推进失败' })
    },
  })

  const statusMut = useMutation({
    mutationFn: ({ id, status }: { id: number; status: LabStatus }) => updateLabPortfolioStatus(id, status),
    onSuccess: (_res, vars) => {
      setActionMsg({ type: 'ok', text: `组合状态已更新为 ${statusMeta(vars.status).label}` })
      invalidateAll(vars.id)
    },
    onError: (err: any) => {
      setActionMsg({ type: 'err', text: err?.response?.data?.detail || err?.message || '状态更新失败' })
    },
  })

  const primaryMut = useMutation({
    mutationFn: (id: number) => setLabPrimaryPortfolio(id),
    onSuccess: (_res, id) => {
      setActionMsg({
        type: 'ok',
        text: activeMarket === 'us'
          ? '已设为美股主组合（风险监控与杠杆压力将关联此组合）'
          : '已设为 A 股主组合',
      })
      invalidateAll(id)
    },
    onError: (err: any) => {
      setActionMsg({ type: 'err', text: err?.response?.data?.detail || err?.message || '设为主组合失败' })
    },
  })

  const deleteMut = useMutation({
    mutationFn: (id: number) => deleteLabPortfolio(id),
    onSuccess: () => {
      setActionMsg({ type: 'ok', text: '已删除归档组合' })
      setSelectedId(null)
      qc.invalidateQueries({ queryKey: ['lab-portfolios', activeMarket] })
    },
    onError: (err: any) => {
      setActionMsg({ type: 'err', text: err?.response?.data?.detail || err?.message || '删除失败' })
    },
  })

  const toggleCompare = (id: number) => {
    compareInitRef.current = true
    setCompareIds(prev => (prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]))
  }

  const d = detailQ.data
  const p = d?.portfolio
  const m = d?.metrics
  const market: LabMarket = p?.market ?? activeMarket
  const marketLabel = activeMarket === 'us' ? '美股' : 'A 股'
  const schedulerPath = activeMarket === 'cn' ? '/cn/scheduler' : '/us/scheduler'

  return (
    <div className="space-y-5">
      {/* 顶部标题与全局操作栏 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl font-bold text-white">{marketLabel}模拟盘</h1>
            <PageRuleTip title={`${marketLabel}模拟盘运行规则`} items={getLabRules(activeMarket)} />
          </div>
          <p className="text-xs text-slate-400 mt-0.5">
            {activeMarket === 'us'
              ? '美元计价 · RS 动量 / 恐慌子弹 10% · 基准 SPY'
              : '人民币计价 · 主板 / 创业板 / 科创板分板块策略'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            to={schedulerPath}
            className="px-3 py-1.5 rounded-lg text-xs border border-slate-600 text-slate-300 hover:bg-slate-700 transition-colors"
          >
            任务调度补数 →
          </Link>
          <button
            type="button"
            disabled={stepAllMut.isPending}
            onClick={() => stepAllMut.mutate()}
            className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-700 hover:bg-slate-600 text-slate-100 border border-slate-600 disabled:opacity-50"
          >
            {stepAllMut.isPending ? '批量推进中...' : `推进${marketLabel}运行中组合`}
          </button>
          <button
            type="button"
            onClick={() => setModalState({ mode: 'create', cloneFrom: null })}
            className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white"
          >
            + 新建{marketLabel}组合
          </button>
        </div>
      </div>

      {actionMsg && (
        <div
          className={`flex items-center justify-between px-4 py-2.5 rounded-lg border text-xs ${
            actionMsg.type === 'ok'
              ? 'bg-emerald-900/30 border-emerald-800 text-emerald-300'
              : 'bg-red-900/30 border-red-800 text-red-300'
          }`}
        >
          <span>{actionMsg.text}</span>
          <button onClick={() => setActionMsg(null)} className="opacity-70 hover:opacity-100 ml-3">
            ✕
          </button>
        </div>
      )}

      {/* 状态筛选 + 同市场多组合对比列表 */}
      <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-slate-400">状态:</span>
            {(
              [
                { k: 'active', label: '活跃(含暂停)' },
                { k: 'running', label: '仅运行中' },
                { k: 'paused', label: '已暂停' },
                { k: 'archived', label: '已归档' },
                { k: 'all', label: '全部' },
              ] as const
            ).map(item => (
              <button
                key={item.k}
                onClick={() => setStatusFilter(item.k)}
                className={`px-2.5 py-1 rounded text-xs font-medium transition-colors ${
                  statusFilter === item.k
                    ? 'bg-blue-600 text-white'
                    : 'bg-slate-700/60 text-slate-300 hover:bg-slate-700'
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>

          <div className="text-xs text-slate-400">
            {filteredCards.length >= 2
              ? `共 ${filteredCards.length} 个${marketLabel}组合 · 勾选 2 个以上可在下方同市场对比收益`
              : `共 ${filteredCards.length} 个${marketLabel}组合 · 新建或克隆实验组后可同市场对照`}
          </div>
        </div>

        {/* 同市场模拟组合列表 */}
        {portfoliosQ.isLoading ? (
          <div className="py-6 text-center text-sm text-slate-400">加载模拟组合列表...</div>
        ) : filteredCards.length === 0 ? (
          <div className="py-8 text-center text-sm text-slate-500">
            当前筛选条件下暂无{marketLabel}模拟组合，点击右上角「+ 新建{marketLabel}组合」开始实验
          </div>
        ) : (
          <>
            {/* 移动端免横滑组合概览卡片 */}
            <div className="md:hidden space-y-2.5">
              {filteredCards.map(card => {
                const isSelected = card.id === selectedId
                const st = statusMeta(card.status)
                const badges = pluginBadges(card)
                const fwdRet = card.metrics.forward_return
                const displayRet = fwdRet ?? card.metrics.total_return
                return (
                  <div
                    key={`mc-${card.id}`}
                    onClick={() => setSelectedId(card.id)}
                    className={`rounded-xl border p-3 space-y-2.5 cursor-pointer transition-colors ${
                      isSelected
                        ? 'border-blue-500 bg-blue-900/15'
                        : 'border-slate-700/80 bg-slate-900/40'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-start gap-2 min-w-0">
                        <input
                          type="checkbox"
                          checked={compareIds.includes(card.id)}
                          onClick={e => e.stopPropagation()}
                          onChange={() => toggleCompare(card.id)}
                          className="mt-1 rounded border-slate-600 accent-blue-500 shrink-0"
                          aria-label={`对比 ${card.name}`}
                        />
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {card.is_primary && (
                              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-900/40 text-amber-300 border border-amber-800/70">
                                ★ 主
                              </span>
                            )}
                            <span className="text-sm font-semibold text-white truncate">{card.name}</span>
                          </div>
                          <div className="text-[11px] text-slate-400 mt-0.5">
                            {card.strategy_name} · {card.universe_label}
                          </div>
                        </div>
                      </div>
                      <span className={`shrink-0 px-1.5 py-0.5 rounded text-[10px] border ${st.cls}`}>
                        {st.label}
                      </span>
                    </div>

                    {badges.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1">
                        {badges.map(b => (
                          <span key={b.label} className={`px-1.5 py-0.5 rounded text-[10px] border ${b.cls}`}>
                            {b.label}
                          </span>
                        ))}
                      </div>
                    )}

                    <div className="grid grid-cols-3 gap-2 pt-2 border-t border-slate-700/60 text-xs font-mono">
                      <div>
                        <div className="text-[10px] text-slate-400 font-sans">总净值</div>
                        <div className="text-white font-semibold">
                          {fmtMoney(card.metrics.net_liquidation, card.market)}
                        </div>
                      </div>
                      <div>
                        <div className="text-[10px] text-slate-400 font-sans">实盘收益</div>
                        <div className={`font-semibold ${displayRet >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                          {fmtPct(displayRet)}
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="text-[10px] text-slate-400 font-sans">回撤 / 持仓</div>
                        <div className="text-slate-200">
                          <span className="text-red-400">{fmtPct(card.metrics.max_drawdown)}</span>
                          <span className="text-slate-500 mx-1">·</span>
                          <span>{card.main_positions_count}只</span>
                        </div>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>

            {/* 桌面端完整对照表 */}
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full min-w-[780px] text-xs text-left border-collapse">
              <thead>
                <tr className="border-b border-slate-700 text-slate-400">
                  <th className="py-2 px-2 w-8">对比</th>
                  <th className="py-2 px-2">组合名称</th>
                  <th className="py-2 px-2">策略</th>
                  <th className="py-2 px-2">{activeMarket === 'us' ? '股票池' : '板块'}</th>
                  <th className="py-2 px-2">{activeMarket === 'us' ? '状态 & 插件' : '状态 & 风控'}</th>
                  <th className="py-2 px-2 text-right">{activeMarket === 'us' ? '总净值 ($)' : '总净值 (¥)'}</th>
                  <th className="py-2 px-2 text-right">
                    <span className="inline-flex items-center gap-1 justify-end">
                      实盘收益
                      <HoverTip title="实盘收益率 vs 总收益" body="若组合从历史日期启动，前段历史预热期计入 warmup_return；实盘起点之后仅统计 forward_return，二者严格分开。">
                        <TipHintIcon />
                      </HoverTip>
                    </span>
                  </th>
                  <th className="py-2 px-2 text-right">{activeMarket === 'us' ? '超额 vs SPY' : '超额 vs 基准'}</th>
                  <th className="py-2 px-2 text-right">最大回撤</th>
                  <th className="py-2 px-2 text-right">夏普</th>
                  <th className="py-2 px-2 text-right">持仓</th>
                  <th className="py-2 px-2 text-right">更新日</th>
                </tr>
              </thead>
              <tbody>
                {filteredCards.map(card => {
                  const isSelected = card.id === selectedId
                  const st = statusMeta(card.status)
                  const badges = pluginBadges(card)
                  const fwdRet = card.metrics.forward_return
                  const displayRet = fwdRet ?? card.metrics.total_return
                  return (
                    <tr
                      key={card.id}
                      onClick={() => setSelectedId(card.id)}
                      className={`border-b border-slate-700/60 cursor-pointer transition-colors ${
                        isSelected ? 'bg-blue-900/20' : 'hover:bg-slate-700/40'
                      }`}
                    >
                      <td className="py-2.5 px-2" onClick={e => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          checked={compareIds.includes(card.id)}
                          onChange={() => toggleCompare(card.id)}
                          className="rounded border-slate-600 accent-blue-500"
                          aria-label={`对比 ${card.name}`}
                        />
                      </td>
                      <td className="py-2.5 px-2 font-medium text-white">
                        <div className="flex items-center gap-1.5">
                          {card.is_primary && (
                            <span
                              className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-900/40 text-amber-300 border border-amber-800/70"
                              title="当前市场主组合"
                            >
                              ★ 主
                            </span>
                          )}
                          <span>{card.name}</span>
                        </div>
                      </td>
                      <td className="py-2.5 px-2 text-slate-300">{card.strategy_name}</td>
                      <td className="py-2.5 px-2 text-slate-300">{card.universe_label}</td>
                      <td className="py-2.5 px-2">
                        <div className="flex flex-wrap items-center gap-1">
                          <span className={`px-1.5 py-0.5 rounded text-[10px] border ${st.cls}`}>
                            {st.label}
                          </span>
                          {badges.map(b => (
                            <HoverTip key={b.label} title={b.label} body={b.tip}>
                              <span className={`px-1.5 py-0.5 rounded text-[10px] border ${b.cls}`}>
                                {b.label}
                              </span>
                            </HoverTip>
                          ))}
                        </div>
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono text-slate-100">
                        {fmtMoney(card.metrics.net_liquidation, card.market)}
                      </td>
                      <td
                        className={`py-2.5 px-2 text-right font-mono font-medium ${
                          displayRet >= 0 ? 'text-emerald-400' : 'text-red-400'
                        }`}
                      >
                        <div>{fmtPct(displayRet)}</div>
                        {card.metrics.has_warmup && (
                          <div className="text-[10px] text-slate-400">
                            总 {fmtPct(card.metrics.total_return)}
                          </div>
                        )}
                      </td>
                      <td
                        className={`py-2.5 px-2 text-right font-mono ${
                          card.metrics.excess_return >= 0 ? 'text-emerald-400' : 'text-red-400'
                        }`}
                      >
                        {fmtPct(card.metrics.excess_return)}
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono text-red-400">
                        {fmtPct(card.metrics.max_drawdown)}
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono text-slate-200">
                        {card.metrics.sharpe.toFixed(2)}
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono text-slate-300">
                        {card.main_positions_count}
                        {card.bullet_positions_count > 0 ? `+${card.bullet_positions_count}` : ''}
                      </td>
                      <td className="py-2.5 px-2 text-right text-slate-400 font-mono">
                        {card.last_run_date || '待推进'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            </div>
          </>
        )}

        {/* 同市场多组合对比图 */}
        {selectedCompareCards.length >= 2 && (
          <div className="pt-3 border-t border-slate-700/80">
            <div className="flex items-center justify-between mb-2">
              <div className="text-xs font-semibold text-slate-200">
                {marketLabel}多组合归一化收益率对比（已选 {selectedCompareCards.length} 个组合，起点 = 0%）
              </div>
              <button
                type="button"
                onClick={() => {
                  compareInitRef.current = true
                  setCompareIds([])
                }}
                className="text-[11px] text-slate-400 hover:text-slate-200"
              >
                收起对比
              </button>
            </div>
            <MultiPortfolioCompareChart cards={selectedCompareCards} curvesMap={compareCurvesMap} />
          </div>
        )}
      </div>

      {/* 选中组合详情区 */}
      {selectedId != null && (
        <div className="space-y-5">
          {detailQ.isLoading || !d || !p || !m ? (
            <div className="bg-slate-800 border border-slate-700 rounded-xl p-8 text-center text-sm text-slate-400">
              加载组合详情中...
            </div>
          ) : (
            <>
              {/* 详情操作头 */}
              <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`px-2 py-0.5 rounded text-xs font-semibold border ${
                        market === 'us'
                          ? 'bg-sky-900/40 text-sky-300 border-sky-800/70'
                          : 'bg-red-900/40 text-red-300 border-red-800/70'
                      }`}
                    >
                      {market === 'us' ? '美股 US' : 'A股 CN'}
                    </span>
                    <h2 className="text-lg font-bold text-white">{p.name}</h2>
                    {p.is_primary && (
                      <span className="px-2 py-0.5 rounded text-xs font-medium bg-amber-900/40 text-amber-300 border border-amber-800/70">
                        ★ 主组合
                      </span>
                    )}
                    <span className={`px-2 py-0.5 rounded text-xs border ${statusMeta(p.status).cls}`}>
                      {statusMeta(p.status).label}
                    </span>
                    {pluginBadges({ market, plugins: p.plugins }).map(b => (
                      <HoverTip key={b.label} title={b.label} body={b.tip}>
                        <span className={`px-2 py-0.5 rounded text-xs border ${b.cls}`}>{b.label}</span>
                      </HoverTip>
                    ))}
                  </div>
                  <div className="text-xs text-slate-400 mt-1 flex flex-wrap gap-x-4 gap-y-1">
                    <span>策略: {p.strategy_name}</span>
                    <span>池/板块: {p.universe_label}</span>
                    <span>基准: {p.bench_name}</span>
                    <span>启动日: {p.start_date}</span>
                    <span>实盘起点: {p.forward_start_date}</span>
                    <span>最新进度: {p.last_run_date || '尚未运行'}</span>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={p.status !== 'running' || stepOneMut.isPending}
                    onClick={() => stepOneMut.mutate(p.id)}
                    className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50"
                  >
                    {stepOneMut.isPending ? '推进中...' : '立即推进'}
                  </button>
                  <button
                    type="button"
                    onClick={() => setModalState({ mode: 'clone', cloneFrom: p })}
                    className="px-3 py-1.5 rounded-lg text-xs bg-slate-700 hover:bg-slate-600 text-slate-200"
                  >
                    克隆调参
                  </button>
                  <button
                    type="button"
                    onClick={() => setShowParamsModal(true)}
                    className="px-3 py-1.5 rounded-lg text-xs bg-slate-700 hover:bg-slate-600 text-slate-200"
                  >
                    参数快照
                  </button>
                  {p.status === 'running' && (
                    <button
                      type="button"
                      onClick={() => statusMut.mutate({ id: p.id, status: 'paused' })}
                      className="px-3 py-1.5 rounded-lg text-xs bg-amber-900/40 text-amber-300 border border-amber-800/70 hover:bg-amber-900/60"
                    >
                      暂停
                    </button>
                  )}
                  {p.status !== 'running' && (
                    <button
                      type="button"
                      onClick={() => statusMut.mutate({ id: p.id, status: 'running' })}
                      className="px-3 py-1.5 rounded-lg text-xs bg-emerald-900/40 text-emerald-300 border border-emerald-800/70 hover:bg-emerald-900/60"
                    >
                      恢复运行
                    </button>
                  )}
                  {p.status !== 'archived' && !p.is_primary && (
                    <button
                      type="button"
                      onClick={() => primaryMut.mutate(p.id)}
                      className="px-3 py-1.5 rounded-lg text-xs bg-slate-700 hover:bg-slate-600 text-amber-300"
                    >
                      设为主组合
                    </button>
                  )}
                  {p.status !== 'archived' && !p.is_primary && (
                    <button
                      type="button"
                      onClick={() => statusMut.mutate({ id: p.id, status: 'archived' })}
                      className="px-3 py-1.5 rounded-lg text-xs bg-slate-700 hover:bg-slate-600 text-slate-300"
                    >
                      归档
                    </button>
                  )}
                  {p.status === 'archived' && !p.is_primary && (
                    <button
                      type="button"
                      onClick={() => {
                        if (window.confirm(`确认永久删除已归档组合「${p.name}」及其所有快照和成交记录吗？`)) {
                          deleteMut.mutate(p.id)
                        }
                      }}
                      className="px-3 py-1.5 rounded-lg text-xs bg-red-900/40 text-red-300 border border-red-800 hover:bg-red-900/60"
                    >
                      删除
                    </button>
                  )}
                </div>
              </div>

              {/* KPI 指标卡 */}
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
                <div className="bg-slate-800 border border-slate-700 rounded-xl p-3.5">
                  <div className="text-xs text-slate-400">总净值</div>
                  <div className="text-lg font-bold font-mono text-white mt-1">
                    {fmtMoney(m.net_liquidation, market)}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    初始 {fmtMoney(m.initial_cash, market)}
                  </div>
                </div>

                <div className="bg-slate-800 border border-slate-700 rounded-xl p-3.5">
                  <div className="text-xs text-slate-400 flex items-center gap-1">
                    {m.has_warmup ? '实盘收益率' : '累计收益率'}
                    {m.has_warmup && (
                      <HoverTip title="预热期隔离统计" body={`预热阶段收益 ${fmtPct(m.warmup_return)}，总净值含预热累计 ${fmtPct(m.total_return)}。`}>
                        <TipHintIcon />
                      </HoverTip>
                    )}
                  </div>
                  <div
                    className={`text-lg font-bold font-mono mt-1 ${
                      (m.forward_return ?? m.total_return) >= 0 ? 'text-emerald-400' : 'text-red-400'
                    }`}
                  >
                    {fmtPct(m.forward_return ?? m.total_return)}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    {m.has_warmup ? `含预热总 ${fmtPct(m.total_return)}` : `年化 ${fmtPct(m.annual_return)}`}
                  </div>
                </div>

                <div className="bg-slate-800 border border-slate-700 rounded-xl p-3.5">
                  <div className="text-xs text-slate-400">超额收益 vs {p.bench_name}</div>
                  <div
                    className={`text-lg font-bold font-mono mt-1 ${
                      m.excess_return >= 0 ? 'text-emerald-400' : 'text-red-400'
                    }`}
                  >
                    {fmtPct(m.excess_return)}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    基准 {fmtPct(m.bench_return)}
                  </div>
                </div>

                <div className="bg-slate-800 border border-slate-700 rounded-xl p-3.5">
                  <div className="text-xs text-slate-400">最大回撤 / 夏普</div>
                  <div className="text-lg font-bold font-mono text-red-400 mt-1">
                    {fmtPct(m.max_drawdown)}
                  </div>
                  <div className="text-[11px] text-slate-300 mt-0.5 font-mono">
                    Sharpe {m.sharpe.toFixed(2)}
                  </div>
                </div>

                <div className="bg-slate-800 border border-slate-700 rounded-xl p-3.5">
                  <div className="text-xs text-slate-400">已平仓胜率</div>
                  <div className="text-lg font-bold font-mono text-white mt-1">
                    {m.total_closed > 0 ? fmtRawPct(m.win_rate, 1) : '—'}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    平仓 {m.total_closed} 笔 · 盈亏 {fmtSignedMoney(m.realized_pnl, market)}
                  </div>
                </div>

                <div className="bg-slate-800 border border-slate-700 rounded-xl p-3.5">
                  <div className="text-xs text-slate-400">可用现金 / 持仓市值</div>
                  <div className="text-lg font-bold font-mono text-slate-100 mt-1">
                    {fmtMoney(m.cash + (m.bullet_enabled ? m.bullet_cash : 0), market)}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    市值 {fmtMoney(m.market_value + (m.bullet_enabled ? m.bullet_market_value : 0), market)}
                  </div>
                </div>
              </div>

              {/* 大盘风控温度 & 恐慌子弹独立面板 */}
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-semibold text-white">大盘环境与风控温度</span>
                    {d.regime?.available && (
                      <span
                        className={`px-2 py-0.5 rounded text-xs font-medium border ${
                          d.regime.state === 'bull'
                            ? 'bg-emerald-900/40 text-emerald-300 border-emerald-800/70'
                            : d.regime.state === 'bear'
                              ? 'bg-red-900/40 text-red-300 border-red-800/70'
                              : 'bg-amber-900/40 text-amber-300 border-amber-800/70'
                        }`}
                      >
                        {d.regime.label || d.regime.state?.toUpperCase()}
                      </span>
                    )}
                  </div>
                  {d.regime?.available ? (
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
                      <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                        <div className="text-slate-400">基准点位</div>
                        <div className="font-mono text-slate-100 mt-0.5">
                          {d.regime.bench_close?.toFixed(2) ?? '—'}
                        </div>
                      </div>
                      <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                        <div className="text-slate-400">温度分 / 槽位</div>
                        <div className="font-mono text-slate-100 mt-0.5">
                          {d.regime.score ?? '—'} · 最多 {d.regime.eff_max_pos ?? '—'} 只
                        </div>
                      </div>
                      {market === 'us' ? (
                        <>
                          <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                            <div className="text-slate-400">^VIX 恐慌指数</div>
                            <div
                              className={`font-mono mt-0.5 ${
                                (d.regime.vix ?? 0) >= 35 ? 'text-red-400 font-semibold' : 'text-slate-100'
                              }`}
                            >
                              {d.regime.vix != null ? d.regime.vix.toFixed(2) : '—'}
                            </div>
                          </div>
                          <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                            <div className="text-slate-400">SPY 252日回撤</div>
                            <div
                              className={`font-mono mt-0.5 ${
                                (d.regime.spy_252d_dd ?? 0) <= -0.15 ? 'text-red-400 font-semibold' : 'text-slate-100'
                              }`}
                            >
                              {fmtPct(d.regime.spy_252d_dd)}
                            </div>
                          </div>
                        </>
                      ) : (
                        <>
                          <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                            <div className="text-slate-400">市场宽度</div>
                            <div className="font-mono text-slate-100 mt-0.5">
                              {d.regime.breadth_pct != null ? `${d.regime.breadth_pct.toFixed(1)}%` : '—'}
                            </div>
                          </div>
                          <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                            <div className="text-slate-400">20日动量 / 熔断</div>
                            <div className="font-mono text-slate-100 mt-0.5">
                              {fmtPct(d.regime.bench_ret_20d)} {d.regime.brake ? '· 熔断' : ''}
                            </div>
                          </div>
                        </>
                      )}
                    </div>
                  ) : (
                    <div className="text-xs text-slate-500">基准行情尚未就绪</div>
                  )}
                </div>

                {/* 恐慌子弹 10% 子账户面板（开启时显示具体状态，否则提示已关闭/未启用） */}
                <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-semibold text-white flex items-center gap-1.5">
                      {market === 'us' ? '恐慌子弹备用账户（10% SPY）' : '熊市插件模式'}
                      <HoverTip
                        title="可插拔增强模块"
                        body={
                          market === 'us'
                            ? '主策略使用 90% 净值分配仓位，10% 子弹现金在 VIX≥35 且 SPY 252日回撤≤-15% 时分3批抄底 SPY。'
                            : '控制 A 股板块进入 BEAR 状态时的防御姿态（严格0仓 / 弱市轻仓 / 关闭）。'
                        }
                      >
                        <TipHintIcon />
                      </HoverTip>
                    </span>
                    {market === 'us' && (
                      <span
                        className={`px-2 py-0.5 rounded text-xs border ${
                          m.bullet_enabled
                            ? 'bg-purple-900/40 text-purple-300 border-purple-800/70'
                            : 'bg-slate-700/60 text-slate-400 border-slate-600'
                        }`}
                      >
                        {m.bullet_enabled ? '已启用' : '未启用'}
                      </span>
                    )}
                  </div>

                  {market === 'us' ? (
                    m.bullet_enabled ? (
                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
                        <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                          <div className="text-slate-400">子弹现金 / 持仓</div>
                          <div className="font-mono text-purple-300 mt-0.5">
                            {fmtMoney(m.bullet_cash, 'us')} / {fmtMoney(m.bullet_market_value, 'us')}
                          </div>
                        </div>
                        <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                          <div className="text-slate-400">已发射批次</div>
                          <div className="font-mono text-slate-100 mt-0.5">
                            {p.bullet_state?.tranches_used ?? 0} / 3 批
                          </div>
                        </div>
                        <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                          <div className="text-slate-400">已实现子弹盈亏</div>
                          <div
                            className={`font-mono mt-0.5 ${
                              m.bullet_realized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'
                            }`}
                          >
                            {fmtSignedMoney(m.bullet_realized_pnl, 'us')}
                          </div>
                        </div>
                        <div className="p-2 rounded bg-slate-900/60 border border-slate-700/60">
                          <div className="text-slate-400">触发条件</div>
                          <div className="font-mono text-slate-300 mt-0.5">VIX≥35 & DD≤-15%</div>
                        </div>
                      </div>
                    ) : (
                      <div className="text-xs text-slate-400 py-2">
                        当前组合未开启恐慌子弹储备（100% 资金供主策略调度）。如需对比有/无子弹效应，可点击上方「克隆调参」创建对照实验组。
                      </div>
                    )
                  ) : (
                    <div className="text-xs text-slate-300 py-2">
                      当前大盘风控策略：
                      <span className="font-semibold text-white ml-1">
                        {p.plugins?.cn_regime?.bear_mode === 'guarded_bear'
                          ? '受控轻仓（非熔断 BEAR 期留 1 槽限 Top 10% RS，20日急跌熔断强制 0 新仓）'
                          : p.plugins?.cn_regime?.bear_mode === 'light_bear'
                            ? '弱市轻仓（BEAR 期留 1 个槽位，限 Top 5% RS）'
                            : p.plugins?.cn_regime?.bear_mode === 'off'
                              ? '关闭大盘风控'
                              : '严格避险（BEAR 期 0 仓防守）'}
                      </span>
                      。A 股恐慌子弹暂未启用（引擎子账户接口已预留）。
                    </div>
                  )}
                </div>
              </div>

              {/* 净值曲线 */}
              <div className="bg-slate-800 border border-slate-700 rounded-xl p-4">
                <div className="flex items-center justify-between mb-2">
                  <h3 className="text-sm font-semibold text-white">净值走势与基准对比</h3>
                  <span className="text-xs text-slate-400">
                    {m.has_warmup ? '阴影区为历史预热回放，虚线右侧为实盘运行阶段' : '纯前瞻实盘曲线'}
                  </span>
                </div>
                <LabEquityChart
                  points={equityQ.data || []}
                  market={market}
                  benchName={p.bench_name}
                  forwardStartDate={p.forward_start_date}
                  hasWarmup={m.has_warmup}
                />
              </div>

              {/* 当前持仓 + 下一交易日候选预览 */}
              <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
                {/* 持仓明细（占 2/3） */}
                <div className="xl:col-span-2 bg-slate-800 border border-slate-700 rounded-xl p-4">
                  <div className="flex items-center justify-between mb-3">
                    <h3 className="text-sm font-semibold text-white">
                      当前持仓（{d.positions.length} 只）
                    </h3>
                    <span className="text-xs text-slate-400">点击代码可查看 K 线与技术因子</span>
                  </div>

                  {d.positions.length === 0 ? (
                    <div className="py-8 text-center text-xs text-slate-500">当前空仓观望</div>
                  ) : (
                    <>
                      {/* 移动端免横滑持仓卡片 */}
                      <div className="md:hidden space-y-2.5">
                        {d.positions.map(pos => (
                          <div
                            key={`m-${pos.sleeve}-${pos.symbol}`}
                            className="rounded-lg border border-slate-700/80 bg-slate-900/40 p-3 space-y-2"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <SymbolLink symbol={pos.symbol} className="text-sm font-mono font-bold" />
                                  {pos.name && pos.name !== pos.symbol && (
                                    <span className="text-xs text-slate-300 truncate max-w-[110px]">{pos.name}</span>
                                  )}
                                  {pos.pending_exit_reason && (
                                    <span className="px-1.5 py-0.5 rounded text-[10px] bg-red-900/40 text-red-300 border border-red-800/70">
                                      待卖出
                                    </span>
                                  )}
                                </div>
                                <div className="text-[11px] text-slate-400 mt-0.5">
                                  {pos.shares.toLocaleString()} 股 · 仓位 {fmtRawPct(pos.weight, 1)} · 建仓 {pos.entry_date}
                                </div>
                              </div>
                              <span
                                className={`shrink-0 px-1.5 py-0.5 rounded text-[10px] border ${
                                  pos.sleeve === 'bullet'
                                    ? 'bg-purple-900/40 text-purple-300 border-purple-800/70'
                                    : 'bg-slate-700/60 text-slate-300 border-slate-600'
                                }`}
                              >
                                {pos.sleeve === 'bullet' ? '恐慌子弹' : '主策略'}
                              </span>
                            </div>

                            <div className="grid grid-cols-3 gap-2 pt-2 border-t border-slate-700/60 text-xs font-mono">
                              <div>
                                <div className="text-[10px] text-slate-400 font-sans">现价 / 成本</div>
                                <div className="text-white font-semibold">{pos.current_price.toFixed(2)}</div>
                                <div className="text-[11px] text-slate-400">{pos.avg_cost.toFixed(2)}</div>
                              </div>
                              <div>
                                <div className="text-[10px] text-slate-400 font-sans">浮盈</div>
                                <div className={pos.unrealized_pnl >= 0 ? 'text-emerald-400 font-semibold' : 'text-red-400 font-semibold'}>
                                  {fmtPct(pos.return)}
                                </div>
                                <div className={`text-[11px] ${pos.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                                  {fmtSignedMoney(pos.unrealized_pnl, market)}
                                </div>
                              </div>
                              <div className="text-right">
                                <div className="text-[10px] text-slate-400 font-sans">止损参考</div>
                                <div className="text-amber-300 font-semibold">
                                  {pos.stop_price != null ? pos.stop_price.toFixed(2) : '—'}
                                </div>
                                <div className="text-[10px] text-slate-400 truncate">{pos.stop_label}</div>
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>

                      {/* 桌面端完整表格 */}
                      <div className="hidden md:block overflow-x-auto">
                      <table className="w-full text-xs text-left border-collapse">
                        <thead>
                          <tr className="border-b border-slate-700 text-slate-400">
                            <th className="py-2 px-2">代码 / 名称</th>
                            <th className="py-2 px-2">账户层</th>
                            <th className="py-2 px-2 text-right">股数</th>
                            <th className="py-2 px-2 text-right">成本 / 现价</th>
                            <th className="py-2 px-2 text-right">浮盈 / 收益率</th>
                            <th className="py-2 px-2 text-right">仓位</th>
                            <th className="py-2 px-2 text-right">止损参考</th>
                          </tr>
                        </thead>
                        <tbody>
                          {d.positions.map(pos => (
                            <tr key={`${pos.sleeve}-${pos.symbol}`} className="border-b border-slate-700/60">
                              <td className="py-2 px-2">
                                <div className="flex items-center gap-1.5">
                                  <SymbolLink symbol={pos.symbol} className="font-mono font-semibold" />
                                  {pos.name && pos.name !== pos.symbol && (
                                    <span className="text-slate-400 truncate max-w-[100px]">{pos.name}</span>
                                  )}
                                  {pos.pending_exit_reason && (
                                    <span className="px-1.5 py-0.5 rounded text-[10px] bg-red-900/40 text-red-300 border border-red-800/70">
                                      待卖出
                                    </span>
                                  )}
                                </div>
                                <div className="text-[10px] text-slate-500">建仓 {pos.entry_date}</div>
                              </td>
                              <td className="py-2 px-2">
                                <span
                                  className={`px-1.5 py-0.5 rounded text-[10px] border ${
                                    pos.sleeve === 'bullet'
                                      ? 'bg-purple-900/40 text-purple-300 border-purple-800/70'
                                      : 'bg-slate-700/60 text-slate-300 border-slate-600'
                                  }`}
                                >
                                  {pos.sleeve === 'bullet' ? '恐慌子弹' : '主策略'}
                                </span>
                              </td>
                              <td className="py-2 px-2 text-right font-mono text-slate-200">
                                {pos.shares.toLocaleString()}
                              </td>
                              <td className="py-2 px-2 text-right font-mono">
                                <div className="text-slate-300">{pos.avg_cost.toFixed(2)}</div>
                                <div className="text-white">{pos.current_price.toFixed(2)}</div>
                              </td>
                              <td
                                className={`py-2 px-2 text-right font-mono ${
                                  pos.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'
                                }`}
                              >
                                <div>{fmtSignedMoney(pos.unrealized_pnl, market)}</div>
                                <div>{fmtPct(pos.return)}</div>
                              </td>
                              <td className="py-2 px-2 text-right font-mono text-slate-300">
                                {fmtRawPct(pos.weight, 1)}
                              </td>
                              <td className="py-2 px-2 text-right font-mono">
                                <div className="text-amber-300">
                                  {pos.stop_price != null ? pos.stop_price.toFixed(2) : '—'}
                                </div>
                                <div className="text-[10px] text-slate-400">{pos.stop_label}</div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    </>
                  )}
                </div>

                {/* 下个交易日信号预览 */}
                <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-semibold text-white">下一交易日信号预览</h3>
                    {d.next_day_preview && (
                      <span className="text-[11px] font-mono text-slate-400">
                        信号日 {d.next_day_preview.signal_date}
                      </span>
                    )}
                  </div>

                  {!d.next_day_preview ? (
                    <div className="py-6 text-center text-xs text-slate-500">
                      当前暂无预览（可能尚未运行或处于非运行状态）
                    </div>
                  ) : (
                    <div className="space-y-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-lg bg-slate-900/60 border border-slate-700">
                        <span className="text-slate-300">
                          可用新开槽位：<b className="text-white">{d.next_day_preview.slots_available}</b> / {d.next_day_preview.eff_max_pos}
                        </span>
                        <span className="text-slate-400">
                          状态 {d.next_day_preview.regime_state.toUpperCase()} ({d.next_day_preview.regime_score})
                        </span>
                      </div>

                      {d.next_day_preview.block_reason && (
                        <div className="px-3 py-2 rounded-lg bg-amber-900/30 border border-amber-800/70 text-amber-300">
                          {d.next_day_preview.block_reason}
                        </div>
                      )}

                      {d.next_day_preview.sells.length > 0 && (
                        <div className="space-y-1.5">
                          <div className="text-red-400 font-medium">计划卖出 ({d.next_day_preview.sells.length})</div>
                          {d.next_day_preview.sells.map(s => (
                            <div
                              key={`${s.sleeve}-${s.symbol}`}
                              className="flex items-center justify-between p-2 rounded bg-red-950/30 border border-red-900/50"
                            >
                              <div className="flex items-center gap-1.5">
                                <SymbolLink symbol={s.symbol} className="font-mono font-semibold" />
                                <span className="text-slate-400">{s.name}</span>
                              </div>
                              <span className="text-red-300 truncate max-w-[140px]" title={s.reason}>
                                {s.reason}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}

                      <div className="space-y-1.5">
                        <div className="text-emerald-400 font-medium">
                          候选买入 ({d.next_day_preview.buys.length})
                        </div>
                        {d.next_day_preview.buys.length === 0 ? (
                          <div className="text-slate-500 py-2">暂无满足条件的买点候选</div>
                        ) : (
                          d.next_day_preview.buys.slice(0, 8).map(b => (
                            <div
                              key={`${b.sleeve}-${b.symbol}`}
                              className="flex items-center justify-between p-2 rounded bg-slate-900/50 border border-slate-700/70"
                            >
                              <div>
                                <div className="flex items-center gap-1.5">
                                  <SymbolLink symbol={b.symbol} className="font-mono font-semibold" />
                                  {b.name && b.name !== b.symbol && (
                                    <span className="text-slate-400 truncate max-w-[90px]">{b.name}</span>
                                  )}
                                  {b.sleeve === 'bullet' && (
                                    <span className="px-1 rounded text-[10px] bg-purple-900/40 text-purple-300 border border-purple-800/70">
                                      子弹
                                    </span>
                                  )}
                                </div>
                                <div className="text-[10px] text-slate-400 truncate max-w-[190px]">
                                  {b.reason}
                                </div>
                              </div>
                              <div className="text-right font-mono">
                                <div className="text-emerald-400">
                                  {b.score_label} {b.score != null ? b.score.toFixed(1) : ''}
                                </div>
                                <div className="text-[10px] text-slate-400">
                                  {b.close != null ? b.close.toFixed(2) : '—'}
                                </div>
                              </div>
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* 历史成交记录 */}
              <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold text-white">
                    模拟成交流水（{(tradesQ.data || []).length} 笔）
                  </h3>
                  <div className="flex flex-wrap items-center gap-2">
                    {market === 'us' && (
                      <div className="flex gap-1">
                        {(
                          [
                            { k: 'all', label: '全部账户' },
                            { k: 'main', label: '主策略' },
                            { k: 'bullet', label: '恐慌子弹' },
                          ] as const
                        ).map(item => (
                          <button
                            key={item.k}
                            onClick={() => setTradeSleeveFilter(item.k)}
                            className={`px-2 py-1 rounded text-xs ${
                              tradeSleeveFilter === item.k
                                ? 'bg-blue-600 text-white'
                                : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                            }`}
                          >
                            {item.label}
                          </button>
                        ))}
                      </div>
                    )}
                    <div className="flex gap-1">
                      {(
                        [
                          { k: 'all', label: '全部阶段' },
                          { k: 'forward', label: '仅实盘' },
                          { k: 'warmup', label: '仅预热' },
                        ] as const
                      ).map(item => (
                        <button
                          key={item.k}
                          onClick={() => setTradeWarmupFilter(item.k)}
                          className={`px-2 py-1 rounded text-xs ${
                            tradeWarmupFilter === item.k
                              ? 'bg-blue-600 text-white'
                              : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                          }`}
                        >
                          {item.label}
                        </button>
                      ))}
                    </div>
                    <button
                      type="button"
                      disabled={!tradesQ.data?.length}
                      onClick={() => exportTradesCsv(p.name, tradesQ.data || [])}
                      className="px-2.5 py-1 rounded text-xs bg-slate-700 hover:bg-slate-600 text-slate-200 disabled:opacity-50"
                    >
                      导出 CSV
                    </button>
                  </div>
                </div>

                {!tradesQ.data || tradesQ.data.length === 0 ? (
                  <div className="py-6 text-center text-xs text-slate-500">暂无符合筛选条件的成交记录</div>
                ) : (
                  <>
                    {/* 移动端免横滑成交卡片 */}
                    <div className="md:hidden space-y-2 max-h-96 overflow-y-auto pr-0.5">
                      {tradesQ.data.map(t => (
                        <div
                          key={`mt-${t.id}`}
                          className="rounded-lg border border-slate-700/70 bg-slate-900/40 p-2.5 space-y-1.5 text-xs"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                              <span
                                className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                  t.action === 'BUY'
                                    ? 'bg-emerald-900/40 text-emerald-300'
                                    : 'bg-red-900/40 text-red-300'
                                }`}
                              >
                                {t.action}
                              </span>
                              <SymbolLink symbol={t.symbol} className="font-mono font-semibold" />
                              {t.name && t.name !== t.symbol && (
                                <span className="text-slate-400 truncate max-w-[100px]">{t.name}</span>
                              )}
                              {t.is_warmup ? (
                                <span className="px-1 py-0.5 rounded text-[10px] bg-slate-700 text-slate-400">
                                  预热
                                </span>
                              ) : null}
                            </div>
                            <span className="font-mono text-[11px] text-slate-400 shrink-0">{t.trade_date}</span>
                          </div>
                          <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                            <span className="text-slate-300">
                              {t.shares.toLocaleString()} 股 @ {t.price.toFixed(2)}
                            </span>
                            <span
                              className={
                                t.pnl == null ? 'text-slate-500' : t.pnl >= 0 ? 'text-emerald-400 font-medium' : 'text-red-400 font-medium'
                              }
                            >
                              {t.pnl == null ? '开仓' : `${fmtSignedMoney(t.pnl, market)} (${fmtPct(t.ret)})`}
                            </span>
                          </div>
                          {t.reason && <div className="text-[11px] text-slate-400 truncate">{t.reason}</div>}
                        </div>
                      ))}
                    </div>

                    {/* 桌面端完整成交表 */}
                    <div className="hidden md:block overflow-x-auto max-h-96 overflow-y-auto">
                    <table className="w-full text-xs text-left border-collapse">
                      <thead className="sticky top-0 bg-slate-800 border-b border-slate-700 text-slate-400">
                        <tr>
                          <th className="py-2 px-2">日期</th>
                          <th className="py-2 px-2">代码</th>
                          <th className="py-2 px-2">账户层</th>
                          <th className="py-2 px-2">方向</th>
                          <th className="py-2 px-2 text-right">股数</th>
                          <th className="py-2 px-2 text-right">成交价</th>
                          <th className="py-2 px-2 text-right">佣金</th>
                          <th className="py-2 px-2 text-right">盈亏 / 收益率</th>
                          <th className="py-2 px-2">触发原因</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tradesQ.data.map(t => (
                          <tr key={t.id} className="border-b border-slate-700/50 hover:bg-slate-700/30">
                            <td className="py-2 px-2 font-mono text-slate-300">
                              {t.trade_date}
                              {t.is_warmup ? (
                                <span className="ml-1.5 px-1 py-0.5 rounded text-[10px] bg-slate-700 text-slate-400">
                                  预热
                                </span>
                              ) : null}
                            </td>
                            <td className="py-2 px-2">
                              <SymbolLink symbol={t.symbol} className="font-mono font-semibold" />
                              {t.name && t.name !== t.symbol && (
                                <span className="text-slate-400 ml-1">{t.name}</span>
                              )}
                            </td>
                            <td className="py-2 px-2">
                              <span
                                className={`px-1.5 py-0.5 rounded text-[10px] border ${
                                  t.sleeve === 'bullet'
                                    ? 'bg-purple-900/40 text-purple-300 border-purple-800/70'
                                    : 'bg-slate-700/60 text-slate-300 border-slate-600'
                                }`}
                              >
                                {t.sleeve === 'bullet' ? '恐慌子弹' : '主策略'}
                              </span>
                            </td>
                            <td className="py-2 px-2">
                              <span
                                className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                  t.action === 'BUY'
                                    ? 'bg-emerald-900/40 text-emerald-300'
                                    : 'bg-red-900/40 text-red-300'
                                }`}
                              >
                                {t.action}
                              </span>
                            </td>
                            <td className="py-2 px-2 text-right font-mono text-slate-200">
                              {t.shares.toLocaleString()}
                            </td>
                            <td className="py-2 px-2 text-right font-mono text-slate-200">
                              {t.price.toFixed(2)}
                            </td>
                            <td className="py-2 px-2 text-right font-mono text-slate-400">
                              {t.commission.toFixed(2)}
                            </td>
                            <td
                              className={`py-2 px-2 text-right font-mono ${
                                t.pnl == null ? 'text-slate-500' : t.pnl >= 0 ? 'text-emerald-400' : 'text-red-400'
                              }`}
                            >
                              {t.pnl == null ? '—' : `${fmtSignedMoney(t.pnl, market)} (${fmtPct(t.ret)})`}
                            </td>
                            <td className="py-2 px-2 text-slate-400">{t.reason || '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  </>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {modalState && (
        <CreateOrCloneModal
          mode={modalState.mode}
          defaultMarket={activeMarket}
          cloneFrom={modalState.cloneFrom}
          onClose={() => setModalState(null)}
          onSuccess={(createdId) => {
            setModalState(null)
            setActionMsg({ type: 'ok', text: '模拟组合创建成功，已切换至新组合视图' })
            qc.invalidateQueries({ queryKey: ['lab-portfolios', activeMarket] })
            setSelectedId(createdId)
            compareInitRef.current = true
            setCompareIds(prev => (prev.includes(createdId) ? prev : [...prev, createdId]))
          }}
        />
      )}

      {showParamsModal && p && (
        <ParamsSnapshotModal portfolio={p} onClose={() => setShowParamsModal(false)} />
      )}
    </div>
  )
}
