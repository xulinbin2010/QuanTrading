import { useState, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { getConfig, updateConfig, reloadConfig } from '../api/client'
import { PageRuleTip } from '../components/HoverTip'

const CONFIG_RULES = [
  '以上参数直接作用于美股策略回测、市场扫描过滤与美股模拟盘；保存后写入 SQLite config_store 表并立即调用 config.reload() 刷新内存，无需重启服务。',
]

// 分组顺序（覆盖全部 Web 生效配置）
const CATEGORY_ORDER = ['风控', '止损', '熔断', '过滤', '策略', 'MSS']

const CATEGORY_LABELS: Record<string, { label: string; desc: string; color: string }> = {
  风控: { label: '风控与仓位', desc: '持仓上限、单仓占比与初始资金', color: 'text-blue-400 border-blue-800' },
  止损: { label: '止损与止盈', desc: '硬止损、ATR 自适应、分级移动止损、RS 衰退与时间止损', color: 'text-purple-400 border-purple-800' },
  熔断: { label: '大盘熔断', desc: 'SPY 急跌、VIX 飙升与市场宽度保护阈值', color: 'text-orange-400 border-orange-800' },
  过滤: { label: '股票过滤', desc: '市值范围、行业黑名单、基本面门槛与财报回避窗口', color: 'text-green-400 border-green-800' },
  策略: { label: '策略与撮合', desc: 'RS 动量信号与开盘滑点保护参数', color: 'text-cyan-400 border-cyan-800' },
  MSS:  { label: 'MSS 市场强度自适应', desc: '根据市场强度评分动态收紧弱市仓位与移动止损', color: 'text-amber-400 border-amber-800' },
}

type Param = {
  key: string
  value: string
  default: number | string
  type: string
  category: string
  description: string
}

type ConnParam = {
  group: string
  key: string
  value: string
  readonly: boolean
}

const CONN_LABELS: Record<string, string> = {
  DB_PATH: '数据库文件路径',
}

function SQLiteCard({ params }: { params: ConnParam[] }) {
  return (
    <div className="bg-slate-800 rounded-lg border border-slate-700 p-4">
      <div className="text-sm font-semibold text-slate-200 mb-3">🗄 SQLite 数据库</div>
      <div className="space-y-2">
        {params.map(p => (
          <div key={p.key} className="flex flex-wrap items-center justify-between gap-3 py-1">
            <div className="flex flex-wrap items-baseline gap-2 min-w-0">
              <span className="text-sm font-medium text-slate-100">{CONN_LABELS[p.key] ?? p.key}</span>
              <code className="text-[11px] font-mono text-slate-400 bg-slate-900/50 border border-slate-700/70 px-1.5 py-0.5 rounded">
                {p.key}
              </code>
            </div>
            <span className="text-slate-300 font-mono text-xs bg-slate-700/50 px-2 py-0.5 rounded truncate">{p.value}</span>
          </div>
        ))}
      </div>
      <div className="mt-2 text-xs text-slate-400">修改路径请编辑项目根目录的 <code className="bg-slate-700 px-1 rounded">.env</code> 文件</div>
    </div>
  )
}

export default function Config() {
  const queryClient = useQueryClient()
  const { data, isLoading } = useQuery({
    queryKey: ['config'],
    queryFn: getConfig,
  })

  const [edits, setEdits] = useState<Record<string, string>>({})
  const [dirty, setDirty] = useState(false)
  const [feedback, setFeedback] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null)

  useEffect(() => {
    if (data?.strategy) {
      const init: Record<string, string> = {}
      data.strategy.forEach((p: Param) => { init[p.key] = String(p.value) })
      setEdits(init)
      setDirty(false)
    }
  }, [data])

  const { mutate: save, isPending: saving } = useMutation({
    mutationFn: () => {
      // 仅提交实际发生改动的参数，避免误刷未修改项
      const orig: Record<string, string> = {}
      ;(data?.strategy ?? []).forEach((p: Param) => { orig[p.key] = String(p.value) })
      const changed = Object.entries(edits)
        .filter(([k, v]) => orig[k] !== v)
        .map(([key, value]) => ({ key, value }))
      return updateConfig(changed.length > 0 ? changed : Object.entries(edits).map(([key, value]) => ({ key, value })))
    },
    onSuccess: (res: any) => {
      setDirty(false)
      setFeedback({ kind: 'ok', text: `已保存 ${res?.updated ?? 0} 项参数并实时生效` })
      queryClient.invalidateQueries({ queryKey: ['config'] })
    },
    onError: (err: any) => {
      setFeedback({ kind: 'err', text: err?.response?.data?.detail || err?.message || '保存失败' })
    },
  })

  const { mutate: doReload, isPending: reloading } = useMutation({
    mutationFn: reloadConfig,
    onSuccess: () => {
      setFeedback({ kind: 'ok', text: '已从数据库重新加载配置' })
      queryClient.invalidateQueries({ queryKey: ['config'] })
    },
    onError: (err: any) => {
      setFeedback({ kind: 'err', text: err?.response?.data?.detail || err?.message || '重载失败' })
    },
  })

  const handleChange = (key: string, value: string) => {
    setEdits(e => ({ ...e, [key]: value }))
    setDirty(true)
    setFeedback(null)
  }

  if (isLoading) {
    return <div className="text-slate-400 text-sm py-12 text-center">加载配置中...</div>
  }

  const grouped: Record<string, Param[]> = {}
  ;(data?.strategy ?? []).forEach((p: Param) => {
    if (!grouped[p.category]) grouped[p.category] = []
    grouped[p.category].push(p)
  })

  const connByGroup: Record<string, ConnParam[]> = {}
  ;(data?.connection ?? []).forEach((p: ConnParam) => {
    if (!connByGroup[p.group]) connByGroup[p.group] = []
    connByGroup[p.group].push(p)
  })

  return (
    <div className="space-y-6 max-w-4xl">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-semibold text-white">系统配置</h1>
            <PageRuleTip title="配置生效范围" items={CONFIG_RULES} />
          </div>
          <p className="text-xs text-slate-400 mt-0.5">
            美股策略与模拟盘参数存储于 SQLite，修改后实时生效
          </p>
        </div>
        <div className="flex gap-2">
          <button
            onClick={() => doReload()}
            disabled={reloading}
            className="px-3 py-1.5 text-xs border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 rounded transition-colors disabled:opacity-50"
          >
            {reloading ? '重载中...' : '↺ 从 DB 重载'}
          </button>
          {dirty && (
            <button
              onClick={() => save()}
              disabled={saving}
              className="px-4 py-1.5 text-sm bg-blue-600 hover:bg-blue-500 text-white rounded font-medium transition-colors disabled:opacity-50"
            >
              {saving ? '保存中...' : '保存修改'}
            </button>
          )}
        </div>
      </div>

      {dirty && (
        <div className="bg-blue-900/30 border border-blue-800 rounded-lg px-4 py-2 text-sm text-blue-300">
          有未保存的修改，点击「保存修改」后立即生效（无需重启）。
        </div>
      )}

      {feedback && (
        <div className={`rounded-lg px-4 py-2 text-sm border ${
          feedback.kind === 'ok'
            ? 'bg-emerald-900/30 border-emerald-700 text-emerald-300'
            : 'bg-red-900/30 border-red-700 text-red-300'
        }`}>
          {feedback.text}
        </div>
      )}

      {/* 策略参数（分组） */}
      <div className="max-w-3xl space-y-4">
        {CATEGORY_ORDER.filter(cat => grouped[cat]?.length).map(cat => {
          const meta = CATEGORY_LABELS[cat] ?? { label: cat, desc: '', color: 'text-slate-400 border-slate-700' }
          const [titleColor, borderColor] = meta.color.split(' ')
          return (
            <div key={cat} className={`bg-slate-800 rounded-lg border ${borderColor} p-4`}>
              <div className={`text-sm font-semibold mb-0.5 ${titleColor}`}>
                {meta.label}
              </div>
              <div className="text-xs text-slate-400 mb-3">{meta.desc}</div>
              <div className="divide-y divide-slate-700/40">
                {grouped[cat].map((p: Param) => {
                  const curVal = edits[p.key] ?? String(p.value)
                  const isChanged = curVal !== String(p.value)
                  return (
                    <div key={p.key} className="grid grid-cols-[1fr_auto] items-center gap-3 py-2 first:pt-0 last:pb-0">
                      <div className="min-w-0 flex flex-wrap items-baseline gap-x-2 gap-y-1">
                        <span className="text-sm font-medium text-slate-100 leading-snug">
                          {p.description || p.key}
                        </span>
                        <code className="text-[11px] font-mono text-slate-400 bg-slate-900/50 border border-slate-700/70 px-1.5 py-0.5 rounded">
                          {p.key}
                        </code>
                        <span className="text-xs text-slate-400">
                          默认 {String(p.default)}
                        </span>
                      </div>
                      {p.type === 'bool' ? (
                        <label className="relative inline-flex items-center cursor-pointer justify-end">
                          <input
                            type="checkbox"
                            className="sr-only peer"
                            checked={curVal.toLowerCase() === 'true'}
                            onChange={e => handleChange(p.key, e.target.checked ? 'true' : 'false')}
                          />
                          <div className="w-9 h-5 bg-slate-600 peer-checked:bg-blue-600 rounded-full peer transition-colors after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-4" />
                        </label>
                      ) : (
                        <input
                          className={`${p.type === 'list' ? 'w-52 text-left' : 'w-24 text-right'} bg-slate-700 border rounded px-2 py-1 text-sm font-mono text-white focus:outline-none focus:border-blue-500 transition-colors ${
                            isChanged ? 'border-blue-500' : 'border-slate-600'
                          }`}
                          value={curVal}
                          onChange={e => handleChange(p.key, e.target.value)}
                          title={`默认值: ${p.default}`}
                        />
                      )}
                    </div>
                  )
                })}
                {/* 风控组：显示派生的保留现金比例 */}
                {cat === '风控' && (() => {
                  const n = parseFloat(edits['MAX_POSITIONS'] ?? '6')
                  const p = parseFloat(edits['POSITION_PCT'] ?? '0.15')
                  const rawReserve = 1 - n * p
                  const warn = rawReserve < -1e-9
                  return (
                    <div className="grid grid-cols-[1fr_auto] items-center gap-3 pt-2.5">
                      <div className="min-w-0 flex flex-wrap items-baseline gap-x-2 gap-y-1">
                        <span className="text-sm font-medium text-slate-100 leading-snug">保留现金比例</span>
                        <code className="text-[11px] font-mono text-slate-400 bg-slate-900/50 border border-slate-700/70 px-1.5 py-0.5 rounded">
                          CASH_RESERVE_PCT
                        </code>
                        <span className="text-xs text-slate-400">= 1 − MAX_POSITIONS × POSITION_PCT（自动派生）</span>
                      </div>
                      <span className={`w-24 text-right text-sm font-mono ${warn ? 'text-red-400 font-semibold' : 'text-slate-300'}`}>
                        {warn ? '超出100%!' : (Math.max(0, rawReserve) * 100).toFixed(1) + '%'}
                      </span>
                    </div>
                  )
                })()}
              </div>
            </div>
          )
        })}
      </div>

      {/* 数据存储 */}
      <div className="max-w-3xl">
        <div className="text-sm font-medium text-slate-300 mb-3">数据存储</div>
        {connByGroup['SQLite'] && <SQLiteCard params={connByGroup['SQLite']} />}
      </div>
    </div>
  )
}
