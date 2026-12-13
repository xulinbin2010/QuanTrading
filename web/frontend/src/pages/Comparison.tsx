import { useState, useCallback, useRef, useEffect } from 'react'
import ReactECharts from 'echarts-for-react'
import { getComparison } from '../api/client'
import { useChartTheme as useSharedChartTheme } from '../hooks/useChartTheme'
import DatePicker, { dateToStr } from '../components/DatePicker'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'

const COMPARE_RULES = [
  '收益曲线以所选起始日前最近交易日收盘价为基准（归一化为 0%），直观对比多只正股或宽基指数的累计涨跌幅。',
  '业绩表同步输出年化收益、最大回撤、Sharpe 比率、年化波动率及日收益率相关系数矩阵；点击代码可弹 K 线详情。',
  '数据来源：本地 Parquet / yfinance 复权日线（不涉及杠杆 ETF 与期权）。',
]

// ── 预设对比组合（内置，不可删除，均为纯正股或宽基指数）────────
const BUILTIN_PRESETS = [
  { label: '科技龙头', symbols: 'NVDA,AAPL,MSFT,SPY' },
  { label: '半导体对比', symbols: 'NVDA,AVGO,AMD,TSM,SPY' },
  { label: '云与互联网', symbols: 'MSFT,AMZN,GOOGL,META,SPY' },
  { label: '三大宽基指数', symbols: 'SPY,QQQ,IWM' },
  { label: '高弹性成长', symbols: 'NVDA,TSLA,MU,SPY' },
]

// ── 自定义组合持久化（localStorage）───────────────────────
const STORAGE_KEY = 'comparison_custom_presets'
type CustomPreset = { label: string; symbols: string }

function loadCustomPresets(): CustomPreset[] {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]') } catch { return [] }
}
function persistCustomPresets(list: CustomPreset[]) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(list))
}

// ── 日期预设 ───────────────────────────────────────────────
const DATE_PRESETS: { label: string; days?: number; ytd?: boolean }[] = [
  { label: 'YTD', ytd: true },
  { label: '6M', days: 180 },
  { label: '1Y', days: 365 },
  { label: '2Y', days: 730 },
  { label: '3Y', days: 1095 },
  { label: '5Y', days: 1825 },
]

function daysAgo(n: number) {
  const d = new Date()
  d.setDate(d.getDate() - n)
  return dateToStr(d)
}

/** 今年 1 月 1 日（YTD 起点） */
function startOfYear() {
  return dateToStr(new Date(new Date().getFullYear(), 0, 1))
}

function pct(v: number, digits = 1) {
  return (v >= 0 ? '+' : '') + (v * 100).toFixed(digits) + '%'
}

function pctColor(v: number) {
  return v >= 0 ? 'text-emerald-400' : 'text-red-400'
}

// ── 收益曲线图 ─────────────────────────────────────────────
type Series = { symbol: string; color: string; data: { date: string; value: number }[] }

function useComparisonChartTheme() {
  const ct = useSharedChartTheme()
  return ct.isDark
    ? { tooltipBg: '#1e293b', tooltipBorder: '#334155', tooltipText: '#e2e8f0', legend: '#94a3b8', axis: '#94a3b8', line: '#334155', grid: '#1e293b' }
    : { tooltipBg: '#ffffff', tooltipBorder: '#cbd5e1', tooltipText: '#1a2636', legend: '#475569', axis: '#475569', line: '#cbd5e1', grid: '#e2e8f0' }
}

function ReturnChart({ series }: { series: Series[] }) {
  const ct = useComparisonChartTheme()
  if (!series.length) return null

  const allDates = series[0].data.map(d => d.date)

  const echartSeries = series.map(s => ({
    name: s.symbol,
    type: 'line',
    smooth: false,
    symbol: 'none',
    data: s.data.map(d => parseFloat((d.value - 100).toFixed(2))),
    lineStyle: { color: s.color, width: 2 },
    itemStyle: { color: s.color },
  }))

  const option = {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: ct.tooltipBg,
      borderColor: ct.tooltipBorder,
      textStyle: { color: ct.tooltipText, fontSize: 12 },
      formatter: (params: any[]) => {
        const date = params[0]?.axisValue ?? ''
        const lines = params.map((p: any) =>
          `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${p.color};margin-right:5px"></span>${p.seriesName}: <b>${p.value >= 0 ? '+' : ''}${p.value}%</b>`
        )
        return `<div style="font-size:11px">${date}</div>` + lines.join('<br/>')
      },
    },
    legend: {
      data: series.map(s => s.symbol),
      textStyle: { color: ct.legend, fontSize: 12 },
      top: 4,
    },
    grid: { left: 60, right: 24, top: 36, bottom: 40 },
    xAxis: {
      type: 'category',
      data: allDates,
      axisLabel: {
        color: ct.axis,
        fontSize: 10,
        interval: Math.floor(allDates.length / 8),
        formatter: (v: string) => v.slice(0, 7),
      },
      axisLine: { lineStyle: { color: ct.line } },
      axisTick: { lineStyle: { color: ct.line } },
    },
    yAxis: {
      axisLabel: {
        color: ct.axis,
        fontSize: 10,
        formatter: (v: number) => (v >= 0 ? '+' : '') + v + '%',
      },
      splitLine: { lineStyle: { color: ct.grid } },
      axisLine: { show: false },
    },
    series: echartSeries,
  }

  return <ReactECharts option={option} style={{ height: 340 }} notMerge />
}

// ── 相关系数矩阵 ───────────────────────────────────────────
function CorrMatrix({ matrix }: { matrix: { symbols: string[]; values: number[][] } }) {
  const { symbols, values } = matrix
  return (
    <div>
      <div className="text-xs text-slate-400 mb-2">相关系数矩阵（日收益率）</div>
      <table className="text-xs border-collapse">
        <thead>
          <tr>
            <th className="px-3 py-1.5 text-slate-500 text-left"></th>
            {symbols.map(s => (
              <th key={s} className="px-3 py-1.5 text-slate-400 font-medium text-center">
                <SymbolLink symbol={s} />
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {symbols.map((row, i) => (
            <tr key={row}>
              <td className="px-3 py-1.5 text-slate-400 font-medium">
                <SymbolLink symbol={row} />
              </td>
              {values[i].map((v, j) => (
                <td key={j} className={`px-3 py-1.5 text-center font-mono ${
                  i === j ? 'text-slate-500' : v >= 0.8 ? 'text-emerald-400' : v <= 0.3 ? 'text-red-400' : 'text-slate-300'
                }`}>
                  {Number.isFinite(v) ? v.toFixed(3) : '—'}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ── 主页面 ─────────────────────────────────────────────────
export default function Comparison() {
  const [symbols, setSymbols] = useState('NVDA,AAPL,MSFT,SPY')
  const [startDate, setStartDate] = useState(startOfYear())
  const [activeDatePreset, setActiveDatePreset] = useState('YTD')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState('')

  // ── 自定义快捷组合 ───────────────────────────────────────
  const [customPresets, setCustomPresets] = useState<CustomPreset[]>(() => loadCustomPresets())
  const [saveMode, setSaveMode] = useState(false)
  const [saveName, setSaveName] = useState('')
  const saveInputRef = useRef<HTMLInputElement>(null)
  const reqIdRef = useRef(0)

  useEffect(() => { if (saveMode) saveInputRef.current?.focus() }, [saveMode])

  const commitSave = () => {
    const name = saveName.trim()
    if (!name) return
    const sym = symbols.trim()
    if (!sym) return
    // 同名覆盖
    const updated = [...customPresets.filter(p => p.label !== name), { label: name, symbols: sym }]
    setCustomPresets(updated)
    persistCustomPresets(updated)
    setSaveMode(false)
    setSaveName('')
  }

  const deleteCustomPreset = (label: string) => {
    const updated = customPresets.filter(p => p.label !== label)
    setCustomPresets(updated)
    persistCustomPresets(updated)
  }

  const run = useCallback(async (syms?: string, start?: string) => {
    const s = (syms ?? symbols).trim()
    const st = start ?? startDate
    if (!s) { setError('请输入至少一个股票代码'); return }

    const reqId = ++reqIdRef.current
    setLoading(true)
    setError('')
    setResult(null)

    try {
      const data = await getComparison(
        s.split(',').map(x => x.trim().toUpperCase()).filter(Boolean),
        st,
      )
      if (reqId !== reqIdRef.current) return
      if (data.error) { setError(data.error); return }
      setResult(data)
    } catch (e: any) {
      if (reqId !== reqIdRef.current) return
      setError(e?.response?.data?.detail ?? e?.message ?? '请求失败')
    } finally {
      if (reqId === reqIdRef.current) setLoading(false)
    }
  }, [symbols, startDate])

  const handlePreset = (preset: { label: string; symbols: string }) => {
    setSymbols(preset.symbols)
    run(preset.symbols, startDate)
  }

  const handleDatePreset = (p: { label: string; days?: number; ytd?: boolean }) => {
    const d = p.ytd ? startOfYear() : daysAgo(p.days!)
    setStartDate(d)
    setActiveDatePreset(p.label)
    run(symbols, d)
  }

  return (
    <div className="space-y-4">
      {/* 标题 */}
      <div>
        <div className="flex items-center gap-2">
          <h1 className="text-lg font-semibold text-slate-100">股票对比</h1>
          <PageRuleTip title="股票对比规则" items={COMPARE_RULES} />
        </div>
        <p className="text-xs text-slate-400 mt-0.5">对比多只美股或宽基指数的累计收益率、最大回撤与日收益相关性</p>
      </div>

      {/* 控制区 */}
      <div className="bg-slate-800 rounded-xl p-4 space-y-3 border border-slate-700">
        {/* 快捷组合 */}
        <div className="space-y-1.5">
          {/* 内置组合 */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] text-slate-400 shrink-0">内置</span>
            {BUILTIN_PRESETS.map(p => (
              <button
                key={p.label}
                onClick={() => handlePreset(p)}
                className="px-2.5 py-1 text-xs rounded-md border bg-slate-900/50 border-slate-700 text-slate-300 hover:border-blue-500 hover:text-blue-400 transition-colors"
              >
                {p.label}
              </button>
            ))}
          </div>

          {/* 自定义组合 */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] text-slate-400 shrink-0">自定义</span>
            {customPresets.map(p => (
              <span key={p.label} className="inline-flex items-center gap-0 rounded-md border border-slate-700 bg-slate-900/50 overflow-hidden">
                <button
                  onClick={() => handlePreset(p)}
                  className="px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-700 hover:text-blue-400 transition-colors"
                >
                  {p.label}
                </button>
                <button
                  onClick={() => deleteCustomPreset(p.label)}
                  title="删除"
                  className="px-1.5 py-1 text-slate-400 hover:bg-red-900/40 hover:text-red-400 transition-colors text-[10px] border-l border-slate-700"
                >
                  ✕
                </button>
              </span>
            ))}

            {/* 保存按钮 / 保存表单 */}
            {saveMode ? (
              <span className="inline-flex items-center gap-1">
                <input
                  ref={saveInputRef}
                  value={saveName}
                  onChange={e => setSaveName(e.target.value)}
                  onKeyDown={e => { if (e.key === 'Enter') commitSave(); if (e.key === 'Escape') { setSaveMode(false); setSaveName('') } }}
                  placeholder="组合名称"
                  className="bg-slate-900 border border-blue-500 rounded-md px-2 py-0.5 text-xs text-slate-100 placeholder-slate-500 focus:outline-none w-28"
                />
                <button onClick={commitSave} className="text-xs px-2 py-0.5 bg-blue-600 hover:bg-blue-500 text-white rounded-md transition-colors">保存</button>
                <button onClick={() => { setSaveMode(false); setSaveName('') }} className="text-xs px-1.5 py-0.5 text-slate-400 hover:text-slate-200 transition-colors">取消</button>
              </span>
            ) : (
              <button
                onClick={() => setSaveMode(true)}
                className="px-2 py-1 text-xs rounded-md border border-dashed border-slate-600 text-slate-400 hover:border-blue-500 hover:text-blue-400 transition-colors"
              >
                + 保存当前
              </button>
            )}
          </div>
        </div>

        {/* 股票代码 + 时间范围 + 对比按钮 */}
        <div className="space-y-2.5">
          {/* 股票代码 */}
          <div>
            <div className="text-xs text-slate-400 mb-1">股票代码（逗号分隔，最多 8 个）</div>
            <input
              value={symbols}
              onChange={e => setSymbols(e.target.value.toUpperCase())}
              onKeyDown={e => e.key === 'Enter' && run()}
              placeholder="NVDA,AAPL,MSFT,SPY"
              className="w-full bg-slate-900 border border-slate-600 rounded-md px-3 py-1.5 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:border-blue-500"
            />
          </div>

          {/* 时间范围 + 对比按钮 同行 */}
          <div className="flex items-center gap-3 flex-wrap">
            <div className="text-xs text-slate-400 shrink-0">区间</div>

            {/* 预设 + 自定义 连排按钮组 */}
            <div className="flex items-center rounded-md overflow-hidden border border-slate-700 bg-slate-900/50">
              {DATE_PRESETS.map((p, i) => (
                <button
                  key={p.label}
                  onClick={() => handleDatePreset(p)}
                  className={`px-3 py-1.5 text-xs transition-colors
                    ${i > 0 ? 'border-l border-slate-700' : ''}
                    ${activeDatePreset === p.label
                      ? 'bg-blue-600 text-white font-medium'
                      : 'text-slate-300 hover:bg-slate-700'
                    }`}
                >
                  {p.label}
                </button>
              ))}
              {/* 自定义 按钮 */}
              <button
                onClick={() => setActiveDatePreset('')}
                className={`px-3 py-1.5 text-xs border-l border-slate-700 transition-colors
                  ${activeDatePreset === ''
                    ? 'bg-blue-600 text-white font-medium'
                    : 'text-slate-400 hover:bg-slate-700 hover:text-slate-200'
                  }`}
              >
                自定义
              </button>
            </div>

            {/* 自定义日期选择器：仅当选择「自定义」时展开 */}
            {activeDatePreset === '' && (
              <div className="flex items-center gap-1.5">
                <span className="text-xs text-slate-400">从</span>
                <DatePicker
                  value={startDate}
                  onChange={v => { if (v) setStartDate(v) }}
                />
              </div>
            )}

            {/* 当前生效日期提示 */}
            {activeDatePreset !== '' && (
              <span className="text-xs text-slate-400">
                从 {startDate}
              </span>
            )}

            <button
              onClick={() => run()}
              disabled={loading}
              className="ml-auto px-5 py-1.5 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-sm rounded-lg transition-colors font-medium"
            >
              {loading ? '加载中…' : '对比'}
            </button>
          </div>
        </div>
      </div>

      {/* 错误提示 */}
      {error && (
        <div className="bg-red-900/30 border border-red-700 rounded-lg px-4 py-3 text-red-300 text-sm">{error}</div>
      )}

      {/* 无数据提示 */}
      {result?.missing?.length > 0 && (
        <div className="bg-amber-900/30 border border-amber-700/60 rounded-lg px-4 py-2 text-amber-300 text-xs">
          以下代码无数据：{result.missing.join('、')}（所选区间尚未上市或代码有误）
        </div>
      )}

      {/* 图表 */}
      {result?.series?.length > 0 && (
        <>
          <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
            <div className="flex items-baseline justify-between mb-3">
              <div className="text-sm font-medium text-slate-300">累计收益对比</div>
              <div className="text-xs text-slate-400">
                {result.start_date} — {result.end_date}
                <span className="ml-2 text-slate-400">（基准价取所选起始日前最近交易日收盘）</span>
              </div>
            </div>
            {/* 若某标的数据起点晚于所选起始，说明该标的数据不足以追溯 */}
            {(() => {
              const limited = result.series
                .filter((s: any) => s.data_start > startDate)
                .map((s: any) => `${s.symbol}（最早 ${s.data_start}）`)
              if (!limited.length) return null
              return (
                <div className="mb-3 text-xs text-amber-300 bg-amber-900/30 border border-amber-800/70 rounded-lg px-3 py-1.5">
                  ⚠ 对比区间受以下标的数据起点限制，无法追溯至所选起始日：{limited.join('、')}
                </div>
              )
            })()}
            <ReturnChart series={result.series} />
          </div>

          {/* 指标表 */}
          <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
            <div className="text-sm font-medium text-slate-300 mb-3">业绩指标对比</div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-xs text-slate-400 border-b border-slate-700">
                    <th className="text-left py-2 pr-6 font-medium">标的</th>
                    <th className="text-right py-2 px-4 font-medium">基准日 / 价格</th>
                    <th className="text-right py-2 px-4 font-medium">总收益</th>
                    <th className="text-right py-2 px-4 font-medium">年化收益</th>
                    <th className="text-right py-2 px-4 font-medium">
                      <HoverTip title="最大回撤" body="对比区间内从阶段最高收盘价跌至后续最低点的最大幅度，衡量极端下行风险。" align="right">
                        <span className="inline-flex items-center cursor-help">最大回撤<TipHintIcon /></span>
                      </HoverTip>
                    </th>
                    <th className="text-right py-2 px-4 font-medium">
                      <HoverTip title="Sharpe 比率" body="年化超额收益除以年化波动率，数值越高代表单位波动换取的收益效率越好（通常 > 1.0 较优）。" align="right">
                        <span className="inline-flex items-center cursor-help">Sharpe<TipHintIcon /></span>
                      </HoverTip>
                    </th>
                    <th className="text-right py-2 px-4 font-medium">
                      <HoverTip title="年化波动率" body="日收益率标准差 × √252，反映标的在区间内的价格震荡剧烈程度。" align="right">
                        <span className="inline-flex items-center cursor-help">年化波动率<TipHintIcon /></span>
                      </HoverTip>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {result.metrics.map((m: any, i: number) => {
                    const color = result.series[i]?.color ?? '#94a3b8'
                    return (
                      <tr key={m.symbol} className="border-b border-slate-700/50">
                        <td className="py-2 pr-6">
                          <span className="inline-block w-2.5 h-2.5 rounded-full mr-2" style={{ background: color }} />
                          <SymbolLink symbol={m.symbol} className="font-medium text-white" />
                        </td>
                        <td className="text-right py-2 px-4 text-slate-500 text-xs font-mono">
                          {m.base_date}<br />${m.base_price}
                        </td>
                        <td className={`text-right py-2 px-4 font-mono ${pctColor(m.total_return)}`}>
                          {pct(m.total_return)}
                        </td>
                        <td className={`text-right py-2 px-4 font-mono ${pctColor(m.annual_return)}`}>
                          {pct(m.annual_return)}
                        </td>
                        <td className="text-right py-2 px-4 font-mono text-red-400">
                          {pct(m.max_drawdown)}
                        </td>
                        <td className={`text-right py-2 px-4 font-mono ${Number(m.sharpe) >= 1 ? 'text-emerald-400' : Number(m.sharpe) >= 0 ? 'text-slate-300' : 'text-red-400'}`}>
                          {Number.isFinite(m.sharpe) ? m.sharpe.toFixed(2) : '—'}
                        </td>
                        <td className="text-right py-2 px-4 font-mono text-slate-300">
                          {pct(m.volatility)}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* 相关系数矩阵 */}
          {result.corr_matrix && (
            <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
              <CorrMatrix matrix={result.corr_matrix} />
            </div>
          )}
        </>
      )}
    </div>
  )
}
