import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getSchedulerDataStatus } from '../api/client'

const NAV = [
  { to: '/',          label: '持仓总览',   icon: '📊' },
  { to: '/backtest',  label: '回测',       icon: '📈' },
  { to: '/scanner',   label: '市场扫描',   icon: '🔭' },
  { to: '/cn',        label: 'A股量化',    icon: '🇨🇳' },
  { to: '/risk',      label: '风险监控',   icon: '🛡️' },
  { to: '/scheduler', label: '任务调度',   icon: '⏰' },
  { to: '/config',    label: '系统配置',   icon: '⚙️' },
]

type Theme = 'light' | 'dark' | 'system'

/** 8:00–20:00 本地时间视为白天 */
function isDayTime() {
  const h = new Date().getHours()
  return h >= 8 && h < 20
}

function useTheme(): [Theme, (t: Theme) => void] {
  const VALID: Theme[] = ['light', 'dark', 'system']
  const [theme, setThemeState] = useState<Theme>(() => {
    const saved = localStorage.getItem('theme') as Theme
    return VALID.includes(saved) ? saved : 'dark'
  })

  const applyTheme = (t: Theme) => {
    const html = document.documentElement
    html.classList.remove('day', 'night', 'dark')
    if (t === 'dark') {
      html.classList.add('dark')
    } else if (t === 'light') {
      // 浅色：按时间段切换白天灰调/夜晚白调
      html.classList.add(isDayTime() ? 'day' : 'night')
    } else {
      // 跟随系统
      const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
      html.classList.add(prefersDark ? 'dark' : (isDayTime() ? 'day' : 'night'))
    }
  }

  useEffect(() => {
    applyTheme(theme)
    if (theme === 'dark') return
    // 浅色/跟随系统：每分钟检查时间段
    const id = setInterval(() => applyTheme(theme), 60_000)
    if (theme !== 'system') return () => clearInterval(id)
    // 跟随系统：同时监听系统主题变化
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onMqChange = () => applyTheme('system')
    mq.addEventListener('change', onMqChange)
    return () => { clearInterval(id); mq.removeEventListener('change', onMqChange) }
  }, [theme])

  const setTheme = (t: Theme) => {
    localStorage.setItem('theme', t)
    setThemeState(t)
  }

  return [theme, setTheme]
}

function IconSun() {
  return (
    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.8}>
      <circle cx="12" cy="12" r="4" />
      <path strokeLinecap="round" d="M12 2v2M12 20v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M2 12h2M20 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42" />
    </svg>
  )
}
function IconMoon() {
  return (
    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.8}>
      <path strokeLinecap="round" strokeLinejoin="round" d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" />
    </svg>
  )
}
function IconMonitor() {
  return (
    <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.8}>
      <rect x="2" y="3" width="20" height="14" rx="2" />
      <path strokeLinecap="round" d="M8 21h8M12 17v4" />
    </svg>
  )
}

const THEMES: { key: Theme; icon: React.ReactNode; label: string }[] = [
  { key: 'light',  icon: <IconSun />,     label: '浅色' },
  { key: 'dark',   icon: <IconMoon />,    label: '深色' },
  { key: 'system', icon: <IconMonitor />, label: '跟随系统' },
]

function ThemeToggle() {
  const [theme, setTheme] = useTheme()
  const [open, setOpen] = useState(false)
  const current = THEMES.find(t => t.key === theme)!

  return (
    <div className="relative">
      <button
        onClick={() => setOpen(s => !s)}
        title={`当前主题：${current.label}`}
        className="flex items-center gap-1.5 px-2 py-1 rounded border border-slate-600 text-slate-400 hover:text-slate-200 hover:border-slate-400 text-xs transition-colors"
      >
        {current.icon}
        <span>{current.label}</span>
        <svg className="w-3 h-3 opacity-50" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
        </svg>
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-1 z-50 bg-slate-800 border border-slate-600 rounded-lg shadow-xl overflow-hidden min-w-[100px]">
            {THEMES.map(t => (
              <button
                key={t.key}
                onClick={() => { setTheme(t.key); setOpen(false) }}
                className={`w-full flex items-center gap-2 px-3 py-2 text-xs transition-colors
                  ${theme === t.key
                    ? 'bg-blue-600 text-white font-medium'
                    : 'text-slate-300 hover:bg-slate-700 hover:text-white'}`}
              >
                {t.icon}
                <span>{t.label}</span>
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  )
}

function ETClock() {
  const [time, setTime] = useState('')
  useEffect(() => {
    const tick = () => {
      const now = new Date().toLocaleString('zh-CN', {
        timeZone: 'America/New_York',
        month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit',
        hour12: false,
      })
      setTime('美东 ' + now)
    }
    tick()
    const id = setInterval(tick, 1000)
    return () => clearInterval(id)
  }, [])
  return <span className="text-xs text-slate-400 font-mono">{time}</span>
}

function DataFreshnessBadge() {
  const navigate = useNavigate()
  const { data: status } = useQuery({
    queryKey: ['scheduler-data-status'],
    queryFn: getSchedulerDataStatus,
    staleTime: 30_000,
    refetchInterval: query => {
      const running = query.state.data?.running_data_tasks
      return running && Object.keys(running).length > 0 ? 4_000 : 120_000
    },
    refetchOnWindowFocus: false,
  })

  if (!status?.us) return null

  const freshness = status.us
  const cn = status.cn
  const runningTasks = Object.keys(status.running_data_tasks ?? {})
  const isRunning = runningTasks.length > 0

  const shortDate = freshness.local_as_of ? freshness.local_as_of.slice(5) : '无数据'
  const lag = freshness.lag_trading_days
  const phaseLabel = freshness.market_status?.label ?? ''

  if (isRunning) {
    const labelMap: Record<string, string> = {
      data_update: '美股补齐中',
      cn_data_update: 'A股补齐中',
      data_health_check: '健康修复中',
      market_scan: '因子预热中',
    }
    const label = runningTasks.length === 1 ? (labelMap[runningTasks[0]] ?? '数据任务运行中') : `数据任务 (${runningTasks.length})`
    return (
      <button
        onClick={() => navigate('/scheduler')}
        title={`任务调度正在执行：${runningTasks.join(', ')} · 点击前往任务调度查看日志`}
        className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-blue-500/60 bg-blue-900/30 text-blue-300 text-xs transition-colors"
      >
        <svg className="animate-spin h-3 w-3" viewBox="0 0 24 24" fill="none">
          <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
          <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8z" />
        </svg>
        <span>{label}</span>
      </button>
    )
  }

  const unfillable = freshness.unfillable_symbols ?? []
  const unfillableNote = unfillable.length > 0
    ? `（另有 ${unfillable.length} 只上游异常保留旧档：${unfillable.slice(0, 5).join(', ')}${unfillable.length > 5 ? '...' : ''}）`
    : ''
  const cnActionablePending = (cn?.total_behind ?? 0) + (cn?.total_missing ?? 0)
  const cnSuspendedCount = (cn?.total_unfillable ?? 0) + (cn?.total_long_stale ?? 0)
  const cnSuspendedNote = cnSuspendedCount > 0 ? `（另有停牌/退市保留旧档 ${cnSuspendedCount} 只）` : ''
  const cnLagNote = cn?.needs_sync
    ? ` · A股有 ${cnActionablePending} 只待补（最大落后 ${cn.max_lag_trading_days} 日）`
    : ` · A股三板块已同步${cnSuspendedNote}`

  if (freshness.status === 'up_to_date' && !cn?.needs_sync) {
    return (
      <button
        onClick={() => navigate('/scheduler')}
        title={`美股已同步至 ${freshness.local_as_of ?? '-'}（${phaseLabel}）${unfillableNote}${cnLagNote} · 点击前往任务调度`}
        className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-slate-600 text-slate-300 hover:border-slate-400 text-xs transition-colors"
      >
        <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
        <span className="font-mono">行情 {shortDate}</span>
      </button>
    )
  }

  let label: string
  if (freshness.status !== 'up_to_date') {
    label = lag != null && lag > 0
      ? `美股 ${shortDate} · 落后${lag}日`
      : `美股 ${shortDate} · 待补齐`
  } else {
    label = cn.max_lag_trading_days > 0
      ? `美股 ${shortDate} · A股落后${cn.max_lag_trading_days}日`
      : `美股 ${shortDate} · A股待补`
  }

  return (
    <button
      onClick={() => navigate('/scheduler')}
      title={`美股目标收盘日 ${freshness.target_date}（${phaseLabel}）${cnLagNote} · 点击前往任务调度统一补齐`}
      className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-amber-700 bg-amber-900/40 text-amber-300 hover:border-amber-500 text-xs transition-colors"
    >
      <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
      <span className="font-mono">{label}</span>
    </button>
  )
}

export default function Layout() {
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('sidebarCollapsed') === '1')
  useEffect(() => { localStorage.setItem('sidebarCollapsed', collapsed ? '1' : '0') }, [collapsed])

  return (
    <div className="flex h-screen bg-slate-900 text-slate-200 overflow-hidden">
      {/* 侧边栏 */}
      <aside className={`${collapsed ? 'w-14' : 'w-48'} flex-shrink-0 bg-slate-800 flex flex-col transition-all duration-200`}>
        <div className={`py-4 ${collapsed ? 'px-0 flex justify-center' : 'px-4'}`}>
          <div className="flex items-center gap-2.5">
            <img src="/logo.png" alt="logo" className="w-8 h-8 rounded-lg object-contain flex-shrink-0" />
            {!collapsed && (
              <div>
                <div className="text-sm font-bold text-slate-200">QuanTrading</div>
                <div className="text-xs text-slate-400 mt-0.5">量化策略与回测平台</div>
              </div>
            )}
          </div>
        </div>
        <nav className="flex-1 py-3">
          {NAV.map(item => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === '/'}
              title={collapsed ? item.label : undefined}
              className={({ isActive }) =>
                `flex items-center gap-2 ${collapsed ? 'justify-center px-0' : 'px-4'} py-2.5 text-sm transition-colors border-l-[4px] ${
                  isActive
                    ? 'border-blue-500 text-white font-medium'
                    : 'border-transparent text-slate-400 hover:bg-slate-700 hover:text-slate-200'
                }`
              }
            >
              <span className="text-base">{item.icon}</span>
              {!collapsed && <span>{item.label}</span>}
            </NavLink>
          ))}
        </nav>
        {!collapsed && (
          <div className="px-4 py-3 text-xs text-slate-500">
            v1.0
          </div>
        )}
      </aside>

      {/* 主内容区 */}
      <div className="flex-1 flex flex-col overflow-hidden">
        {/* 顶栏 */}
        <header className="h-12 bg-slate-800 flex items-center justify-between px-5 flex-shrink-0">
          <div className="flex items-center gap-2">
            <button
              onClick={() => setCollapsed(c => !c)}
              title={collapsed ? '展开菜单' : '收起菜单'}
              className="p-1.5 -ml-2 rounded text-slate-400 hover:text-slate-200 hover:bg-slate-700 transition-colors"
            >
              <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.8}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </button>
          </div>
          <div className="flex items-center gap-4">
            <DataFreshnessBadge />
            <ETClock />
            <ThemeToggle />
          </div>
        </header>

        {/* 页面内容 */}
        <main className="flex-1 overflow-auto p-5">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
