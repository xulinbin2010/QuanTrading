import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import CNBacktest from './CNBacktest'
import CNPortfolio from './CNPortfolio'
import CNScanner from './CNScanner'

type TabKey = 'portfolio' | 'backtest' | 'scanner'

const TABS: { key: TabKey; label: string; icon: string }[] = [
  { key: 'portfolio', label: '当前持仓', icon: '💼' },
  { key: 'backtest',  label: '策略回测', icon: '📈' },
  { key: 'scanner',   label: '选股扫描', icon: '🔭' },
]

const VALID: TabKey[] = ['portfolio', 'backtest', 'scanner']

export default function CNQuantHub() {
  const [params, setParams] = useSearchParams()
  const raw = params.get('tab') as TabKey | null
  const tab: TabKey = raw && VALID.includes(raw) ? raw : 'portfolio'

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
    <div className="space-y-3">
      <div className="flex gap-0 border-b border-slate-700">
        {TABS.map(t => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={`px-4 py-2 text-sm border-b-2 transition-colors ${
              tab === t.key
                ? 'border-blue-500 text-white font-medium'
                : 'border-transparent text-slate-400 hover:text-slate-200'
            }`}
          >
            <span className="mr-1.5">{t.icon}</span>{t.label}
          </button>
        ))}
      </div>

      {mounted.has('portfolio') && <div hidden={tab !== 'portfolio'}><CNPortfolio /></div>}
      {mounted.has('backtest')  && <div hidden={tab !== 'backtest'}><CNBacktest /></div>}
      {mounted.has('scanner')   && <div hidden={tab !== 'scanner'}><CNScanner /></div>}
    </div>
  )
}
