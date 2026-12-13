import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import Backtest from './Backtest'
import SingleBacktest from './SingleBacktest'
import Comparison from './Comparison'

type TabKey = 'portfolio' | 'single' | 'compare'

const TABS: { key: TabKey; label: string; icon: string }[] = [
  { key: 'portfolio', label: '策略回测', icon: '📈' },
  { key: 'single',    label: '单股回测', icon: '🪙' },
  { key: 'compare',   label: '股票对比', icon: '⚖️' },
]

const VALID: TabKey[] = ['portfolio', 'single', 'compare']

export default function BacktestHub() {
  const [params, setParams] = useSearchParams()
  const raw = params.get('tab') as TabKey | null
  const tab: TabKey = raw && VALID.includes(raw) ? raw : 'portfolio'

  // lazy-mount：首次切到某 tab 才挂载，挂载后保留以保住其内部状态
  const [mounted, setMounted] = useState<Set<TabKey>>(() => new Set([tab]))
  useEffect(() => {
    if (!mounted.has(tab)) setMounted(prev => new Set([...prev, tab]))
  }, [tab, mounted])

  const setTab = (k: TabKey) => {
    const next = new URLSearchParams(params)
    if (k === 'portfolio') next.delete('tab')
    else next.set('tab', k)
    setParams(next, { replace: true })
  }

  return (
    <div className="space-y-4">
      {/* 顶层胶囊 Tab 栏（对齐 A 股量化页） */}
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-700 pb-3">
        {TABS.map(t => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={`px-4 py-2 rounded-lg text-sm font-medium transition-colors ${
              tab === t.key
                ? 'bg-blue-600 text-white'
                : 'bg-slate-800 text-slate-300 hover:bg-slate-700 border border-slate-700'
            }`}
          >
            <span className="mr-1.5">{t.icon}</span>{t.label}
          </button>
        ))}
      </div>

      {/* Tab 内容：lazy-mount + keep mounted（保留各自的本地状态） */}
      {mounted.has('portfolio') && <div hidden={tab !== 'portfolio'}><Backtest /></div>}
      {mounted.has('single')    && <div hidden={tab !== 'single'}>   <SingleBacktest /></div>}
      {mounted.has('compare')   && <div hidden={tab !== 'compare'}>  <Comparison /></div>}
    </div>
  )
}
