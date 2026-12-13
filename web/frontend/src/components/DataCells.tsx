/**
 * 跨页面共享的数据表格微组件（统一视觉风格，原生适配 dark / day / night 三主题）。
 */

export function BoolIcon({ v }: { v: boolean }) {
  return v ? <span className="text-green-400">✓</span> : <span className="text-slate-500">✗</span>
}

export function RsBar({ v }: { v: number }) {
  const safe = typeof v === 'number' && Number.isFinite(v) ? v : 0
  const pct = Math.min(Math.max(((safe + 0.5) / 1) * 100, 0), 100)
  const textCls = safe > 0.1
    ? 'text-green-400'
    : safe > 0
      ? 'text-emerald-400'
      : safe > -0.1
        ? 'text-orange-400'
        : 'text-red-400'
  const barCls = safe > 0.1
    ? 'bg-green-500'
    : safe > 0
      ? 'bg-emerald-500'
      : safe > -0.1
        ? 'bg-orange-400'
        : 'bg-red-500'
  return (
    <div className="flex items-center gap-1.5">
      <div className="w-16 h-1.5 bg-slate-700 rounded-full overflow-hidden">
        <div className={`h-full rounded-full ${barCls}`} style={{ width: `${pct}%` }} />
      </div>
      <span className={`text-xs font-mono font-medium ${textCls}`}>
        {Number.isFinite(v) ? `${(v * 100).toFixed(1)}%` : '—'}
      </span>
    </div>
  )
}

export function FmtPct({ v, decimals = 1 }: { v: number | null | undefined; decimals?: number }) {
  const n = typeof v === 'number' ? v : (v != null ? Number(v) : NaN)
  if (!Number.isFinite(n)) return <span className="text-slate-600">-</span>
  const color = n > 0 ? 'text-green-400' : n < 0 ? 'text-red-400' : 'text-slate-400'
  return <span className={`font-mono text-xs ${color}`}>{(n * 100).toFixed(decimals)}%</span>
}

export function FmtNum({
  v,
  decimals = 1,
  suffix = '',
}: {
  v: number | null | undefined
  decimals?: number
  suffix?: string
}) {
  const n = typeof v === 'number' ? v : (v != null ? Number(v) : NaN)
  if (!Number.isFinite(n)) return <span className="text-slate-600">-</span>
  return <span className="font-mono text-xs text-slate-300">{n.toFixed(decimals)}{suffix}</span>
}
