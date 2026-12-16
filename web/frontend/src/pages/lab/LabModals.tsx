import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  type CNBearMode,
  type LabCreatePayload,
  type LabMarket,
  type LabPortfolioDetail,
  cloneLabPortfolio,
  createLabPortfolio,
  getLabStrategies,
} from '../../api/client'
import { queryKeys } from '../../api/queryKeys'
import DatePicker from '../../components/DatePicker'
import { HoverTip, TipHintIcon } from '../../components/HoverTip'

export function CreateOrCloneModal({
  mode,
  defaultMarket = 'us',
  cloneFrom,
  onClose,
  onSuccess,
}: {
  mode: 'create' | 'clone'
  defaultMarket?: LabMarket
  cloneFrom: LabPortfolioDetail['portfolio'] | null
  onClose: () => void
  onSuccess: (createdId: number, createdMarket: LabMarket) => void
}) {
  const initMarket: LabMarket = cloneFrom?.market ?? defaultMarket
  const { data: meta, isLoading } = useQuery({
    queryKey: queryKeys.lab.strategies(initMarket),
    queryFn: () => getLabStrategies(initMarket),
  })

  const market: LabMarket = initMarket
  const [name, setName] = useState(cloneFrom ? `${cloneFrom.name} (实验)` : '')
  const [strategyId, setStrategyId] = useState(
    cloneFrom?.strategy_id ?? (initMarket === 'cn' ? 'cn_rs_momentum' : 'rs_momentum'),
  )
  const [universe, setUniverse] = useState(
    cloneFrom?.universe ?? (initMarket === 'cn' ? 'main' : 'sp500+ndx'),
  )
  const [initialCash, setInitialCash] = useState<number>(
    Number(cloneFrom?.params?.initial_cash ?? (initMarket === 'cn' ? 500000 : 60000)),
  )
  const [startDate, setStartDate] = useState('')
  const [paramValues, setParamValues] = useState<Record<string, any>>(
    cloneFrom?.params ? { ...cloneFrom.params } : {},
  )
  const [panicBulletEnabled, setPanicBulletEnabled] = useState<boolean>(
    Boolean(cloneFrom?.plugins?.panic_bullet?.enabled),
  )
  const [cnBearMode, setCnBearMode] = useState<CNBearMode>(
    (cloneFrom?.plugins?.cn_regime?.bear_mode as CNBearMode) || 'strict_zero',
  )
  const [isPrimary, setIsPrimary] = useState(false)
  const [errMsg, setErrMsg] = useState<string | null>(null)

  const marketStrategies = useMemo(
    () => (meta?.strategies || []).filter(s => s.market === market),
    [meta, market],
  )

  const selectedStrategy = useMemo(
    () => marketStrategies.find(s => s.id === strategyId) ?? marketStrategies[0],
    [marketStrategies, strategyId],
  )

  useEffect(() => {
    if (!selectedStrategy) return
    if (mode === 'create') {
      setParamValues(prev => ({ ...selectedStrategy.default_params, ...prev }))
    }
  }, [selectedStrategy, mode])

  const handleStrategySelect = (nextId: string) => {
    setStrategyId(nextId)
    const found = marketStrategies.find(s => s.id === nextId)
    if (found) {
      setParamValues({ ...found.default_params })
    }
  }

  const todayStr = new Date().toISOString().slice(0, 10)
  const isHistoricalStart = Boolean(startDate && startDate < todayStr)

  const submitMut = useMutation({
    mutationFn: async () => {
      setErrMsg(null)
      const paramOverrides: Record<string, any> = {}
      if (selectedStrategy) {
        for (const field of selectedStrategy.param_schema) {
          const val = paramValues[field.key]
          if (field.type === 'select') {
            if (val !== undefined && val !== '') {
              paramOverrides[field.key] = String(val)
            }
          } else if (val !== undefined && !Number.isNaN(Number(val))) {
            paramOverrides[field.key] = field.type === 'int' ? Math.round(Number(val)) : Number(val)
          }
        }
      }
      const pluginsPayload: Record<string, any> =
        market === 'us'
          ? { panic_bullet: { enabled: panicBulletEnabled, reserve_pct: 0.1 } }
          : { cn_regime: { bear_mode: cnBearMode } }

      if (mode === 'clone' && cloneFrom) {
        return cloneLabPortfolio(cloneFrom.id, {
          name: name.trim() || `${cloneFrom.name} (实验)`,
          start_date: startDate || undefined,
          initial_cash: initialCash,
          params_override: paramOverrides,
          plugins_override: pluginsPayload,
        })
      }

      const body: LabCreatePayload = {
        name: name.trim(),
        market,
        strategy_id: selectedStrategy?.id || strategyId,
        universe,
        initial_cash: initialCash,
        start_date: startDate || undefined,
        params_override: paramOverrides,
        plugins: pluginsPayload,
        is_primary: isPrimary,
      }
      return createLabPortfolio(body)
    },
    onSuccess: data => {
      const createdMarket = (data?.portfolio?.market as LabMarket) || market
      onSuccess(Number(data.portfolio.id), createdMarket)
    },
    onError: (err: any) => {
      setErrMsg(err?.response?.data?.detail || err?.message || '提交失败')
    },
  })

  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/60 backdrop-blur-xs sm:p-4">
      <div className="bg-slate-800 sm:border border-slate-700 sm:rounded-xl w-full sm:max-w-2xl h-[92dvh] sm:h-auto sm:max-h-[90vh] overflow-y-auto shadow-2xl safe-bottom">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-700">
          <div>
            <h2 className="text-base font-semibold text-white">
              {mode === 'clone' ? '克隆组合并调参实验' : '新建模拟组合'}
            </h2>
            <p className="text-xs text-slate-400 mt-0.5">
              创建后策略参数与插件配置即冻结快照；不影响其他正在运行的组合
            </p>
          </div>
          <button
            onClick={onClose}
            className="text-slate-400 hover:text-white px-2 py-1 text-lg leading-none"
            aria-label="关闭"
          >
            ✕
          </button>
        </div>

        {isLoading ? (
          <div className="p-8 text-center text-sm text-slate-400">加载策略元数据中...</div>
        ) : (
          <div className="p-5 space-y-4">
            {errMsg && (
              <div className="px-3 py-2 rounded-lg bg-red-900/40 border border-red-800 text-red-300 text-xs">
                {errMsg}
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className="block text-xs text-slate-400 mb-1">组合名称 *</label>
                <input
                  type="text"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  placeholder={market === 'us' ? '例：美股 RS + 恐慌子弹 10%' : '例：科创板弱市轻仓实验'}
                  className="w-full px-3 py-2 rounded-lg bg-slate-900 border border-slate-600 text-sm text-white focus:outline-none focus:border-blue-500"
                />
              </div>

              <div>
                <label className="block text-xs text-slate-400 mb-1">所属市场</label>
                <div className="px-3 py-2 rounded-lg bg-slate-900/70 border border-slate-700 text-sm text-slate-200 flex items-center gap-2">
                  <span>{market === 'us' ? '🇺🇸' : '🇨🇳'}</span>
                  <span className="font-medium">{market === 'us' ? '美股 (US · 美元计价)' : 'A 股 (CN · 人民币计价)'}</span>
                </div>
              </div>
            </div>

            <div className={`grid grid-cols-1 ${market === 'cn' ? 'sm:grid-cols-2' : ''} gap-4`}>
              <div>
                <label className="block text-xs text-slate-400 mb-1">策略引擎</label>
                <select
                  value={selectedStrategy?.id || strategyId}
                  disabled={mode === 'clone'}
                  onChange={e => handleStrategySelect(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-slate-900 border border-slate-600 text-sm text-white focus:outline-none focus:border-blue-500 disabled:opacity-60"
                >
                  {marketStrategies.map(s => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </select>
                {selectedStrategy && (
                  <p className="text-[11px] text-slate-400 mt-1">{selectedStrategy.description}</p>
                )}
              </div>

              {market === 'cn' && (
                <div>
                  <label className="block text-xs text-slate-400 mb-1">A 股隔离板块</label>
                  <select
                    value={universe}
                    disabled={mode === 'clone'}
                    onChange={e => setUniverse(e.target.value)}
                    className="w-full px-3 py-2 rounded-lg bg-slate-900 border border-slate-600 text-sm text-white focus:outline-none focus:border-blue-500 disabled:opacity-60"
                  >
                    {(meta?.cn_boards || []).map(b => (
                      <option key={b.key} value={b.key}>
                        {b.label} — {b.description}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  初始资金（{market === 'cn' ? '人民币 ¥' : '美元 $'}）
                </label>
                <input
                  type="number"
                  min={1000}
                  step={market === 'cn' ? 10000 : 1000}
                  value={initialCash}
                  onChange={e => setInitialCash(Number(e.target.value))}
                  className="w-full px-3 py-2 rounded-lg bg-slate-900 border border-slate-600 text-sm text-white focus:outline-none focus:border-blue-500"
                />
              </div>

              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="text-xs text-slate-400 flex items-center gap-1">
                    起始日期（留空 = 下个交易日纯实盘）
                    <HoverTip
                      title="起始日期与历史预热规则"
                      items={[
                        '留空：从今日/下一交易日起算，零预热，纯前瞻模拟。',
                        '选择过去日期：立即用本地历史行情回放到最新收盘日，预热期记录会标注为灰色区块并单独统计 warmup_return，与实盘收益隔离。',
                      ]}
                    >
                      <TipHintIcon />
                    </HoverTip>
                  </label>
                  {startDate && (
                    <button
                      type="button"
                      onClick={() => setStartDate('')}
                      className="text-[11px] text-blue-400 hover:underline"
                    >
                      清空（纯实盘）
                    </button>
                  )}
                </div>
                <DatePicker value={startDate} onChange={setStartDate} />
              </div>
            </div>

            {isHistoricalStart && (
              <div className="px-3 py-2 rounded-lg bg-amber-900/30 border border-amber-800/70 text-amber-300 text-xs">
                起始日期早于今日：创建时将同步执行历史行情预热回放，首次建库可能需要数秒。预热区间将在收益曲线中标为灰色，不计入实盘收益率。
              </div>
            )}

            <div className="p-3.5 rounded-lg bg-slate-900/70 border border-slate-700 space-y-3">
              <div className="text-xs font-semibold text-slate-200 flex items-center gap-1.5">
                风控与储备插件配置
                <HoverTip
                  title="可插拔子账户与状态机插件"
                  body="美股支持 10% 恐慌子弹独立储备仓；A 股支持三种熊市风控模式。A 股恐慌子弹暂不开启（接口已预留）。"
                >
                  <TipHintIcon />
                </HoverTip>
              </div>

              {market === 'us' ? (
                <label className="flex items-start gap-2.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={panicBulletEnabled}
                    onChange={e => setPanicBulletEnabled(e.target.checked)}
                    className="mt-0.5 rounded border-slate-600 accent-orange-500"
                  />
                  <div>
                    <div className="text-sm text-slate-200 font-medium">
                      启用 10% 恐慌子弹储备仓（SPY 抄底子账户）
                    </div>
                    <div className="text-xs text-slate-400 mt-0.5">
                      常规仓位按 90% 净值分配；闲置保留 10% 子弹现金，当 ^VIX ≥ 35 且 SPY 252日回撤 ≤ -15% 时分 3 批（间隔 ≥5 交易日）买入 SPY，VIX &lt; 20 或持有满 120 天止盈回归。
                    </div>
                  </div>
                </label>
              ) : (
                <div className="space-y-1.5">
                  <div className="text-xs text-slate-400">A 股大盘 BEAR 期应对模式</div>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                    {(
                      [
                        { v: 'strict_zero', label: '严格避险 (0仓)' },
                        { v: 'guarded_bear', label: '受控轻仓 (熔断0仓)' },
                        { v: 'light_bear', label: '弱市轻仓 (1槽Top5%)' },
                        { v: 'off', label: '关闭大盘风控' },
                      ] as const
                    ).map(opt => (
                      <button
                        key={opt.v}
                        type="button"
                        onClick={() => setCnBearMode(opt.v)}
                        className={`px-2.5 py-2 rounded-lg text-xs font-medium border transition-colors ${
                          cnBearMode === opt.v
                            ? 'bg-blue-600 text-white border-blue-500'
                            : 'bg-slate-800 text-slate-300 border-slate-700 hover:border-slate-500'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {selectedStrategy && selectedStrategy.param_schema.length > 0 && (
              <div className="space-y-2">
                <div className="text-xs font-semibold text-slate-300">策略冻结参数（创建后不可直接修改，可随时克隆调参）</div>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                  {selectedStrategy.param_schema.map(field => (
                    <div key={field.key}>
                      <label className="block text-[11px] text-slate-400 mb-1 truncate" title={field.label}>
                        {field.label}
                      </label>
                      {field.type === 'select' ? (
                        <select
                          value={String(paramValues[field.key] ?? field.default)}
                          onChange={e =>
                            setParamValues(prev => ({
                              ...prev,
                              [field.key]: e.target.value,
                            }))
                          }
                          className="w-full px-2.5 py-1.5 rounded bg-slate-900 border border-slate-600 text-xs text-white focus:outline-none focus:border-blue-500"
                        >
                          {(field.options || []).map(opt => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          type="number"
                          step={field.type === 'int' ? 1 : 0.01}
                          min={field.min}
                          max={field.max}
                          value={paramValues[field.key] ?? field.default}
                          onChange={e =>
                            setParamValues(prev => ({
                              ...prev,
                              [field.key]: e.target.value === '' ? field.default : Number(e.target.value),
                            }))
                          }
                          className="w-full px-2.5 py-1.5 rounded bg-slate-900 border border-slate-600 text-xs text-white focus:outline-none focus:border-blue-500"
                        />
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {mode === 'create' && (
              <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={isPrimary}
                  onChange={e => setIsPrimary(e.target.checked)}
                  className="rounded border-slate-600 accent-orange-500"
                />
                设为该市场（{market.toUpperCase()}）主组合（供风险监控 / 杠杆压力页面关联）
              </label>
            )}
          </div>
        )}

        <div className="flex items-center justify-end gap-2 px-5 py-3.5 border-t border-slate-700 bg-slate-800/80">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-1.5 rounded-lg text-sm bg-slate-700 text-slate-200 hover:bg-slate-600"
          >
            取消
          </button>
          <button
            type="button"
            disabled={submitMut.isPending || !name.trim()}
            onClick={() => submitMut.mutate()}
            className="px-4 py-1.5 rounded-lg text-sm font-medium bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50"
          >
            {submitMut.isPending
              ? isHistoricalStart
                ? '预热回放并创建中...'
                : '提交中...'
              : mode === 'clone'
                ? '克隆并创建实验'
                : '创建模拟组合'}
          </button>
        </div>
      </div>
    </div>
  )
}

export function ParamsSnapshotModal({
  portfolio,
  onClose,
}: {
  portfolio: LabPortfolioDetail['portfolio']
  onClose: () => void
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/60 backdrop-blur-xs sm:p-4">
      <div className="bg-slate-800 sm:border border-slate-700 sm:rounded-xl w-full sm:max-w-xl h-[85dvh] sm:h-auto sm:max-h-[85vh] overflow-y-auto shadow-2xl safe-bottom">
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-slate-700">
          <div>
            <h3 className="text-sm font-semibold text-white">冻结参数与插件快照 · {portfolio.name}</h3>
            <p className="text-xs text-slate-400 mt-0.5">
              {portfolio.strategy_name} · 起点 {portfolio.start_date} · 实盘起点 {portfolio.forward_start_date}
            </p>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-white px-2 py-1">
            ✕
          </button>
        </div>
        <div className="p-5 space-y-4">
          <div>
            <div className="text-xs text-slate-400 mb-1">策略参数（params JSON）</div>
            <pre className="p-3 rounded-lg bg-slate-900 border border-slate-700 text-xs text-slate-200 overflow-x-auto">
              {JSON.stringify(portfolio.params, null, 2)}
            </pre>
          </div>
          <div>
            <div className="text-xs text-slate-400 mb-1">插件配置（plugins JSON）</div>
            <pre className="p-3 rounded-lg bg-slate-900 border border-slate-700 text-xs text-slate-200 overflow-x-auto">
              {JSON.stringify(portfolio.plugins, null, 2)}
            </pre>
          </div>
          {portfolio.plugins?.panic_bullet?.enabled && (
            <div>
              <div className="text-xs text-slate-400 mb-1">恐慌子弹状态机（bullet_state）</div>
              <pre className="p-3 rounded-lg bg-slate-900 border border-slate-700 text-xs text-slate-200 overflow-x-auto">
                {JSON.stringify(portfolio.bullet_state, null, 2)}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
