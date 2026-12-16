import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  getCnBoards,
  getCnFreshness,
  scanCnBoard,
  type CNBoardKey,
} from '../api/client'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'
import { BoolIcon } from '../components/DataCells'
import { queryKeys } from '../api/queryKeys'

type ViewMode = 'rs' | 'n_wave' | 'rotation'
type QuickFilter = 'all' | 'buy' | 'n_wave' | 'uptrend'

const CN_SCAN_RULES = [
  '三板块严格独立计算 RS 与轮动排名：主板（±10%，沪深300）、创业板（±20%，创业板指）、科创板（±20%，科创50），默认剔除 ST/*ST 与北交所。',
  '本页仅读取本地 Parquet 缓存秒级扫描；如需补齐行情请前往「任务调度」。',
  '点击任意股票代码可弹出共享 K 线详情（含 EMA7 / EMA21 均线、成交量与 RS 强度曲线）。',
]

const CN_SCAN_TIPS = {
  regime: {
    title: '板块大盘温度 [-1, +1]',
    body: '由「板块基准 MA20/MA60 趋势分（±0.5）+ 板块内站上 MA60 宽度分（±0.5）」合成，并监测基准 20 日急跌熔断（主板 -8% / 双创 -10%）：≥ +0.25 强市进攻，-0.15 ~ +0.25 震荡防守，< -0.15 或熔断为弱市避险。',
  },
  rsMode: {
    title: 'RS 趋势动量视角',
    body: '衡量个股相对本板块基准（主板 63 日，创业板/科创板 40 日）的区间超额收益，默认优先展示「买入信号」并按 RS 得分降序排列。',
  },
  rotMode: {
    title: '周期动能轮动视角',
    body: '在当前板块内对 5 项因子做横截面 z-score 标准化并映射至 0–10 分综合排名：20日超额收益（30%）+ 60日超额收益（25%）+ 5日超额收益（15%）+ 20日对数趋势平滑度 R²（15%）+ 近3日/20日量能比（15%）。',
  },
  nWaveMode: {
    title: '首板回踩 N 字视角',
    body: '筛选过去 2~10 日内出现放量真换手首板/起爆阳线、洗盘期缩量至首板量 60% 以下且收盘不破首板开盘价，并于最新交易日右侧转阳点火（主板/科创放量反包突破，创业板缩量回踩站回 EMA7）的二波候选股。',
  },
  buyFilter: {
    title: 'RS 买入信号生成规则',
    body: 'T 日收盘同时满足 6 项条件触发「买入」：① RS 得分 > 0；② 趋势多头（收盘 > EMA21、EMA7 > EMA21 且收盘 > MA60）；③ 突破蓄势（收盘 ≥ 60 日高点 × 95%）；④ 放量确认（量比 ≥ 1.2x）；⑤ 距 60 日高点回撤未超 25%；⑥ 未逼近涨停（主板 < 9.5%，双创 < 19%）。',
  },
  nWaveFilter: {
    title: '首板 N 字二波信号规则',
    body: '同时满足：① 近 2~10 日有放量首板/起爆基因（非一字板、前 20 日未透支、站上 MA60）；② 洗盘期收盘严守首板开盘价且出现 ≤60% 缩量；③ T 日收阳未涨停、RS > 0，且触发板块对应右侧点火（放量反包 / 回踩转阳）。',
  },
  uptrendFilter: {
    title: '趋势多头筛选',
    body: '筛选收盘价站上 EMA21 与 MA60，且短期均线 EMA7 > EMA21 的多头排列标的。',
  },
  colRs: {
    title: 'RS 相对强度得分',
    body: '个股区间收益率减去同板块基准指数同期收益率（主板 63 日，创业板/科创板 40 日），> 0 表示跑赢板块基准。',
  },
  colRot: {
    title: '周期轮动综合分（0–10）',
    body: '由 20日/60日/5日相对强弱、20日趋势 R² 与量能比在当前板块内横截面 z-score 加权合成，括号内为板块内排名。',
  },
  colVolRatio: {
    title: '当日量比',
    body: '当日成交量 ÷ 近 20 日平均成交量；≥ 1.2x 视为放量确认，≤ 0.7x 视为显著缩量。',
  },
  colBreakout: {
    title: '突破蓄势',
    body: '收盘价 ≥ 近 60 日最高价的 95%（接近或创出 60 日新高）。',
  },
  colUptrend: {
    title: '趋势多头',
    body: '同时满足 收盘 > EMA21、EMA7 > EMA21 且 收盘 > MA60。',
  },
  colVolSurge: {
    title: '放量确认',
    body: '当日成交量 ≥ 近 20 日均量的 1.2 倍。',
  },
  colSignal: {
    title: 'RS 交易信号（买入 / 背离）',
    body: '「买入」需同时满足 RS > 0、多头、突破、放量、回撤 ≤ 25% 且未逼近涨停 6 项条件；不满足买入但出现「创新高缩量（量比 ≤ 0.7x）」或「连续 2 日低于 EMA21」时标记为「背离」预警。',
  },
  colNWave: {
    title: '首板回踩 N 字形态',
    body: '触发二波买点时显示紫色「T-k 放量反包 / 回踩转阳」（k 为距首板起爆日的交易日数）；若近期已出现合格首板且回踩未跌破首板开盘价、但尚未右侧点火，则显示琥珀色「蓄势 T-k」供盯盘跟踪。',
  },
} as const

export default function CNScanner() {
  const qc = useQueryClient()
  const [board, setBoard] = useState<CNBoardKey>('main')
  const [viewMode, setViewMode] = useState<ViewMode>('rs')
  const [quickFilter, setQuickFilter] = useState<QuickFilter>('all')
  const [search, setSearch] = useState('')
  const [refreshing, setRefreshing] = useState(false)

  const { data: boards = [] } = useQuery({ queryKey: queryKeys.cn.boards, queryFn: getCnBoards })
  const { data: freshness, refetch: refetchFreshness } = useQuery({
    queryKey: queryKeys.cn.freshness(board),
    queryFn: () => getCnFreshness(board),
  })

  const { data: scanData, isFetching, error: scanErr } = useQuery({
    queryKey: queryKeys.cn.scan(board),
    queryFn: () => scanCnBoard(board, 0, false),
  })

  const handleForceScan = async () => {
    setRefreshing(true)
    try {
      const d = await scanCnBoard(board, 0, true)
      qc.setQueryData(queryKeys.cn.scan(board), d)
      refetchFreshness()
    } finally {
      setRefreshing(false)
    }
  }

  const regime = scanData?.regime
  const regimeBadge =
    regime?.state === 'bull'
      ? 'bg-emerald-900/50 text-emerald-300 border-emerald-700/60'
      : regime?.state === 'bear'
        ? 'bg-red-900/50 text-red-300 border-red-700/60'
        : 'bg-amber-900/50 text-amber-300 border-amber-700/60'

  const rows = useMemo(() => {
    let list: any[] = [...(scanData?.rows ?? [])]
    if (quickFilter === 'buy') list = list.filter(r => r.signal === 1)
    else if (quickFilter === 'n_wave') list = list.filter(r => r.n_wave_signal === 1)
    else if (quickFilter === 'uptrend') list = list.filter(r => r.uptrend)

    const kw = search.trim().toLowerCase()
    if (kw) {
      list = list.filter(
        r =>
          String(r.symbol).toLowerCase().includes(kw) ||
          String(r.name ?? '').toLowerCase().includes(kw)
      )
    }

    if (viewMode === 'rotation') {
      list.sort((a, b) => (b.rotation_score ?? -1) - (a.rotation_score ?? -1))
    } else if (viewMode === 'n_wave') {
      list.sort(
        (a, b) =>
          Number(b.n_wave_signal === 1) - Number(a.n_wave_signal === 1) ||
          Number((b.n_wave_watch_lag ?? 0) > 0) - Number((a.n_wave_watch_lag ?? 0) > 0) ||
          (b.n_wave_score ?? -99) - (a.n_wave_score ?? -99) ||
          (b.rs_score ?? -99) - (a.rs_score ?? -99)
      )
    } else {
      list.sort((a, b) => Number(b.signal === 1) - Number(a.signal === 1) || (b.rs_score ?? -99) - (a.rs_score ?? -99))
    }
    return list
  }, [scanData?.rows, quickFilter, search, viewMode])

  const currentBoard = boards.find(b => b.key === board)

  return (
    <div className="space-y-4">
      {/* 顶部板块与数据状态 */}
      <div className="bg-slate-800 rounded-lg border border-slate-700 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-semibold text-slate-100">A 股分板块选股扫描</h1>
              <PageRuleTip title="A 股选股扫描规则" items={CN_SCAN_RULES} />
            </div>
            <p className="text-xs text-slate-400 mt-0.5">
              {currentBoard?.description ?? '主板 / 创业板 / 科创板独立扫描'}
              {scanData?.as_of && ` · 截面日 ${scanData.as_of}`}
              {freshness?.market_status?.label && ` · ${freshness.market_status.label}`}
            </p>
          </div>
          <div className="flex items-center gap-1.5 bg-slate-900/60 p-1 rounded-lg border border-slate-700">
            {(['main', 'chinext', 'star'] as CNBoardKey[]).map(b => {
              const info = boards.find(x => x.key === b)
              return (
                <button
                  key={b}
                  onClick={() => setBoard(b)}
                  className={`px-3 py-1.5 text-xs rounded-md font-medium transition-colors ${
                    board === b ? 'bg-blue-600 text-white' : 'text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  {info?.name ?? b}
                </button>
              )
            })}
          </div>
        </div>

        {/* 板块大盘温度 + 数据新鲜度 */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 pt-2 border-t border-slate-700/70">
          <div className="bg-slate-900/50 rounded-lg border border-slate-700/70 p-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <HoverTip title={CN_SCAN_TIPS.regime.title} body={CN_SCAN_TIPS.regime.body}>
                <div className="inline-flex items-center text-xs text-slate-400 cursor-help">
                  板块大盘温度（{regime?.bench_name ?? currentBoard?.benchmark_name ?? '基准'}）
                  <TipHintIcon />
                </div>
              </HoverTip>
              <div className="flex items-center gap-2 mt-1">
                <span className={`px-2 py-0.5 text-xs rounded border font-medium ${regimeBadge}`}>
                  {regime?.label ?? '待扫描'}
                </span>
                {regime?.available && (
                  <span className="text-xs font-mono text-slate-200">
                    温度 {regime.score >= 0 ? '+' : ''}{regime.score} · 指数 {regime.bench_close}
                    {regime.breadth_pct != null && ` · MA60宽度 ${(regime.breadth_pct * 100).toFixed(0)}%`}
                  </span>
                )}
              </div>
            </div>
            {regime?.brake && (
              <span className="px-2 py-0.5 text-xs rounded bg-red-900/50 text-red-300 border border-red-700/60">
                基准急跌熔断
              </span>
            )}
          </div>

          <div className="bg-slate-900/50 rounded-lg border border-slate-700/70 p-3 flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs text-slate-300 space-y-0.5">
              <div>
                本地覆盖：<span className="font-mono text-emerald-400">{freshness?.up_to_date_count ?? 0}</span>/{freshness?.total_symbols ?? 0} 最新
                {freshness && freshness.behind_recent_count > 0 && (
                  <span className="ml-2 text-amber-400">待补齐 {freshness.behind_recent_count}</span>
                )}
                {freshness && freshness.missing_count > 0 && (
                  <span className="ml-2 text-amber-400">缺失 {freshness.missing_count}</span>
                )}
                {freshness && ((freshness.unfillable_count ?? 0) + (freshness.long_stale_count ?? 0)) > 0 && (
                  <span
                    className="ml-2 text-slate-400 cursor-help"
                    title={`停牌或退市保留旧档：${[...(freshness.unfillable_symbols ?? []), ...(freshness.long_stale_symbols ?? [])].slice(0, 10).join(', ')}`}
                  >
                    停牌 {(freshness.unfillable_count ?? 0) + (freshness.long_stale_count ?? 0)}
                  </span>
                )}
              </div>
              <div className="text-slate-400">
                本地最新 {freshness?.local_as_of ?? '无'} · 目标收盘 {freshness?.target_date ?? '-'}
              </div>
            </div>
            <div className="flex items-center gap-2">
              <button
                onClick={handleForceScan}
                disabled={refreshing || isFetching}
                className="px-3 py-1.5 text-xs bg-slate-700 hover:bg-slate-600 text-slate-200 rounded disabled:opacity-50"
              >
                {refreshing ? '重算中...' : '重算本地因子'}
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* 筛选栏 + 列表 */}
      <div className="bg-slate-800 rounded-lg border border-slate-700">
        <div className="p-3 border-b border-slate-700 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex gap-1 bg-slate-900/60 p-1 rounded border border-slate-700">
              <HoverTip title={CN_SCAN_TIPS.rsMode.title} body={CN_SCAN_TIPS.rsMode.body}>
                <button
                  onClick={() => setViewMode('rs')}
                  className={`px-2.5 py-1 text-xs rounded ${viewMode === 'rs' ? 'bg-blue-600 text-white' : 'text-slate-300'}`}
                >
                  RS 趋势动量
                </button>
              </HoverTip>
              <HoverTip title={CN_SCAN_TIPS.nWaveMode.title} body={CN_SCAN_TIPS.nWaveMode.body}>
                <button
                  onClick={() => setViewMode('n_wave')}
                  className={`px-2.5 py-1 text-xs rounded ${viewMode === 'n_wave' ? 'bg-blue-600 text-white' : 'text-slate-300'}`}
                >
                  首板回踩N字
                </button>
              </HoverTip>
              <HoverTip title={CN_SCAN_TIPS.rotMode.title} body={CN_SCAN_TIPS.rotMode.body}>
                <button
                  onClick={() => setViewMode('rotation')}
                  className={`px-2.5 py-1 text-xs rounded ${viewMode === 'rotation' ? 'bg-blue-600 text-white' : 'text-slate-300'}`}
                >
                  周期动能轮动
                </button>
              </HoverTip>
            </div>

            {[
              { key: 'all' as QuickFilter, label: `全部 (${scanData?.total_scanned ?? 0})`, tip: null },
              { key: 'buy' as QuickFilter, label: `RS信号 (${scanData?.buy_count ?? 0})`, tip: CN_SCAN_TIPS.buyFilter },
              { key: 'n_wave' as QuickFilter, label: `N字信号 (${scanData?.n_wave_count ?? 0})`, tip: CN_SCAN_TIPS.nWaveFilter },
              { key: 'uptrend' as QuickFilter, label: '趋势多头', tip: CN_SCAN_TIPS.uptrendFilter },
            ].map(f => {
              const btn = (
                <button
                  key={f.key}
                  onClick={() => setQuickFilter(f.key)}
                  className={`px-2.5 py-1 text-xs rounded border ${
                    quickFilter === f.key
                      ? 'bg-slate-700 border-blue-500 text-white'
                      : 'border-slate-600 text-slate-300 hover:bg-slate-700/60'
                  }`}
                >
                  {f.label}
                </button>
              )
              return f.tip ? (
                <HoverTip key={f.key} title={f.tip.title} body={f.tip.body}>
                  {btn}
                </HoverTip>
              ) : btn
            })}
          </div>

          <input
            type="text"
            placeholder="搜索代码或名称..."
            value={search}
            onChange={e => setSearch(e.target.value)}
            className="px-3 py-1 text-xs bg-slate-900 border border-slate-600 rounded text-slate-100 w-48"
          />
        </div>

        {scanErr && (
          <div className="p-4 text-sm text-red-300">
            {(scanErr as any)?.response?.data?.detail || (scanErr as Error)?.message || '扫描失败'}
          </div>
        )}

        <div className="overflow-x-auto max-h-[540px]">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-slate-800 z-10">
              <tr className="text-slate-400 border-b border-slate-700">
                {[
                  { label: '代码', tip: null },
                  { label: '名称', tip: null },
                  { label: '收盘价', tip: null },
                  { label: '日涨跌', tip: null },
                  { label: 'RS得分', tip: CN_SCAN_TIPS.colRs },
                  { label: '轮动分', tip: CN_SCAN_TIPS.colRot },
                  { label: '量比', tip: CN_SCAN_TIPS.colVolRatio },
                  { label: '突破', tip: CN_SCAN_TIPS.colBreakout },
                  { label: '多头', tip: CN_SCAN_TIPS.colUptrend },
                  { label: '放量', tip: CN_SCAN_TIPS.colVolSurge },
                  { label: 'RS信号', tip: CN_SCAN_TIPS.colSignal },
                  { label: 'N字形态', tip: CN_SCAN_TIPS.colNWave },
                ].map(col => (
                  <th key={col.label} className="text-left px-3 py-2 font-medium">
                    {col.tip ? (
                      <HoverTip title={col.tip.title} body={col.tip.body} align="center">
                        <span className="inline-flex items-center cursor-help">
                          {col.label}
                          <TipHintIcon />
                        </span>
                      </HoverTip>
                    ) : (
                      col.label
                    )}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-700/50">
              {rows.map(r => (
                <tr key={r.symbol} className="hover:bg-slate-700/30">
                  <td className="px-3 py-2 font-mono font-semibold text-white">
                    <SymbolLink symbol={r.symbol} />
                  </td>
                  <td className="px-3 py-2 text-slate-200">{r.name}</td>
                  <td className="px-3 py-2 font-mono text-slate-200">¥{Number(r.close).toFixed(2)}</td>
                  <td className={`px-3 py-2 font-mono ${r.daily_ret >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    {r.daily_ret >= 0 ? '+' : ''}{(r.daily_ret * 100).toFixed(2)}%
                  </td>
                  <td className={`px-3 py-2 font-mono ${r.rs_score >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    {r.rs_score >= 0 ? '+' : ''}{(r.rs_score * 100).toFixed(1)}%
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-200">
                    {r.rotation_score != null ? `${r.rotation_score} (#${r.rotation_rank})` : '-'}
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-300">{Number(r.vol_ratio).toFixed(2)}x</td>
                  <td className="px-3 py-2"><BoolIcon v={r.breakout} /></td>
                  <td className="px-3 py-2"><BoolIcon v={r.uptrend} /></td>
                  <td className="px-3 py-2"><BoolIcon v={r.vol_surge} /></td>
                  <td className="px-3 py-2">
                    {r.signal === 1 ? (
                      <span className="px-2 py-0.5 rounded bg-green-900/50 text-green-300 border border-green-700/60">买入</span>
                    ) : r.signal === -1 ? (
                      <span className="px-2 py-0.5 rounded bg-red-900/50 text-red-300 border border-red-700/60">背离</span>
                    ) : (
                      <span className="text-slate-500">—</span>
                    )}
                  </td>
                  <td className="px-3 py-2">
                    {r.n_wave_signal === 1 ? (
                      <span className="px-2 py-0.5 rounded bg-purple-900/40 text-purple-300 border border-purple-800/70 font-medium whitespace-nowrap">
                        T-{r.n_wave_lag} {r.n_wave_tag || 'N字'}
                      </span>
                    ) : (r.n_wave_watch_lag ?? 0) > 0 ? (
                      <span className="px-2 py-0.5 rounded bg-amber-900/30 text-amber-300 border border-amber-800/60 whitespace-nowrap">
                        蓄势 T-{r.n_wave_watch_lag}
                      </span>
                    ) : (
                      <span className="text-slate-500">—</span>
                    )}
                  </td>
                </tr>
              ))}
              {!rows.length && !scanErr && (
                <tr>
                  <td colSpan={12} className="px-4 py-8 text-center text-slate-400">
                    {isFetching ? '扫描中...' : '暂无符合条件的股票'}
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
