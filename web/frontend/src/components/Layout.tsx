import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getSchedulerDataStatus, type LabMarket } from '../api/client'
import ErrorBoundary from './ErrorBoundary'

const WORKSPACE_STORAGE_KEY = 'activeWorkspace'

export function readSavedWorkspace(): LabMarket {
  try {
    return localStorage.getItem(WORKSPACE_STORAGE_KEY) === 'cn' ? 'cn' : 'us'
  } catch {
    return 'us'
  }
}

interface NavItem {
  to: string
  label: string
  icon: string
  end?: boolean
}

const NAV_BY_WORKSPACE: Record<LabMarket, NavItem[]> = {
  us: [
    { to: '/us',           label: '今日决策', icon: '📋', end: true },
    { to: '/us/paper',     label: '模拟盘',   icon: '💼' },
    { to: '/us/backtest',  label: '回测',     icon: '📈' },
    { to: '/us/scanner',   label: '市场扫描', icon: '🔭' },
    { to: '/us/risk',      label: '风险监控', icon: '🛡️' },
    { to: '/us/scheduler', label: '任务调度', icon: '⏰' },
    { to: '/us/config',    label: '系统配置', icon: '⚙️' },
  ],
  cn: [
    { to: '/cn',           label: '今日决策', icon: '📋', end: true },
    { to: '/cn/paper',     label: '模拟盘',   icon: '💼' },
    { to: '/cn/backtest',  label: '策略回测', icon: '📈' },
    { to: '/cn/scanner',   label: '选股扫描', icon: '🔭' },
    { to: '/cn/scheduler', label: '任务调度', icon: '⏰' },
  ],
}

const SHARED_SUBPATHS = new Set(['', '/paper', '/backtest', '/scanner', '/scheduler'])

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

function isUsEasternDst(d: Date): boolean {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    timeZoneName: 'short',
  }).formatToParts(d)
  const tzName = parts.find(p => p.type === 'timeZoneName')?.value ?? ''
  return tzName === 'EDT' || tzName === 'GMT-4'
}

function MarketClock({ market }: { market: LabMarket }) {
  const [clock, setClock] = useState<{ text: string; title: string }>({ text: '', title: '' })
  useEffect(() => {
    const timeZone = market === 'cn' ? 'Asia/Shanghai' : 'America/New_York'
    const tick = () => {
      const d = new Date()
      const formatted = d.toLocaleString('zh-CN', {
        timeZone,
        month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit',
        hour12: false,
      })
      if (market === 'cn') {
        setClock({
          text: `北京 ${formatted}`,
          title: '北京时间（CST · UTC+8 · A股交易时段 09:30–11:30 / 13:00–15:00）',
        })
      } else {
        const dst = isUsEasternDst(d)
        const season = dst ? '夏令时' : '冬令时'
        setClock({
          text: `美东(${season}) ${formatted}`,
          title: dst
            ? '美东夏令时（EDT · UTC-4 · 常规盘 北京时间 21:30–04:00）'
            : '美东冬令时（EST · UTC-5 · 常规盘 北京时间 22:30–05:00）',
        })
      }
    }
    tick()
    const id = setInterval(tick, 1000)
    return () => clearInterval(id)
  }, [market])
  return (
    <span className="text-xs text-slate-400 font-mono" title={clock.title}>
      {clock.text}
    </span>
  )
}

function DataFreshnessBadge({ market }: { market: LabMarket }) {
  const navigate = useNavigate()
  const schedulerPath = market === 'cn' ? '/cn/scheduler' : '/us/scheduler'

  const { data: status } = useQuery({
    queryKey: ['scheduler-data-status', market],
    queryFn: () => getSchedulerDataStatus(market),
    staleTime: 30_000,
    refetchInterval: query => {
      const running = query.state.data?.running_data_tasks
      return running && Object.keys(running).length > 0 ? 4_000 : 120_000
    },
    refetchOnWindowFocus: false,
  })

  if (!status) return null

  const runningTasks = Object.keys(status.running_data_tasks ?? {})
  if (runningTasks.length > 0) {
    const labelMap: Record<string, string> = {
      data_update: '美股补齐中',
      russell2000_data_update: '罗素2000补齐中',
      cn_data_update: 'A股补齐中',
      data_health_check: '健康修复中',
    }
    const label = runningTasks.length === 1
      ? (labelMap[runningTasks[0]] ?? '数据任务运行中')
      : `数据任务 (${runningTasks.length})`
    return (
      <button
        onClick={() => navigate(schedulerPath)}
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

  if (market === 'us') {
    const freshness = status.us
    if (!freshness) return null
    const shortDate = freshness.local_as_of ? freshness.local_as_of.slice(5) : '无数据'
    const lag = freshness.lag_trading_days
    const phaseLabel = freshness.market_status?.label ?? ''
    const unfillable = freshness.unfillable_symbols ?? []
    const unfillableNote = unfillable.length > 0
      ? `（另有 ${unfillable.length} 只上游异常保留旧档：${unfillable.slice(0, 5).join(', ')}${unfillable.length > 5 ? '...' : ''}）`
      : ''

    if (freshness.status === 'up_to_date') {
      return (
        <button
          onClick={() => navigate(schedulerPath)}
          title={`美股已同步至 ${freshness.local_as_of ?? '-'}（${phaseLabel}）${unfillableNote} · 点击前往美股任务调度`}
          className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-slate-600 text-slate-300 hover:border-slate-400 text-xs transition-colors"
        >
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
          <span className="font-mono">美股行情 {shortDate}</span>
        </button>
      )
    }

    const label = lag != null && lag > 0
      ? `美股 ${shortDate} · 落后${lag}日`
      : `美股 ${shortDate} · 待补齐`
    return (
      <button
        onClick={() => navigate(schedulerPath)}
        title={`美股目标收盘日 ${freshness.target_date}（${phaseLabel}）· 点击前往美股任务调度补齐`}
        className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-amber-700 bg-amber-900/40 text-amber-300 hover:border-amber-500 text-xs transition-colors"
      >
        <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
        <span className="font-mono">{label}</span>
      </button>
    )
  }

  // market === 'cn'
  const cn = status.cn
  if (!cn) return null
  const mainBoard = cn.boards?.main
  const asOfDates = (['main', 'chinext', 'star'] as const)
    .map(k => cn.boards?.[k]?.local_as_of)
    .filter((d): d is string => Boolean(d))
    .sort()
  const latestCnDate = asOfDates.length > 0 ? asOfDates[asOfDates.length - 1] : null
  const shortDate = latestCnDate ? latestCnDate.slice(5) : '无数据'
  const phaseLabel = mainBoard?.market_status?.label ?? ''
  const cnActionablePending = (cn.total_behind ?? 0) + (cn.total_missing ?? 0)
  const cnSuspendedCount = (cn.total_unfillable ?? 0) + (cn.total_long_stale ?? 0)
  const cnSuspendedNote = cnSuspendedCount > 0 ? `（另有停牌/退市保留旧档 ${cnSuspendedCount} 只）` : ''

  if (!cn.needs_sync) {
    return (
      <button
        onClick={() => navigate(schedulerPath)}
        title={`A股三板块已同步至 ${latestCnDate ?? '-'}（${phaseLabel}）${cnSuspendedNote} · 点击前往 A股任务调度`}
        className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-slate-600 text-slate-300 hover:border-slate-400 text-xs transition-colors"
      >
        <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
        <span className="font-mono">A股行情 {shortDate}</span>
      </button>
    )
  }

  const label = cn.max_lag_trading_days > 0
    ? `A股 ${shortDate} · 落后${cn.max_lag_trading_days}日`
    : `A股 ${shortDate} · 待补${cnActionablePending > 0 ? `(${cnActionablePending})` : ''}`
  return (
    <button
      onClick={() => navigate(schedulerPath)}
      title={`A股目标收盘日 ${mainBoard?.target_date ?? '—'}（${phaseLabel}）· 待补 ${cnActionablePending} 只 · 点击前往 A股任务调度补齐`}
      className="flex items-center gap-1.5 px-2.5 py-1 rounded border border-amber-700 bg-amber-900/40 text-amber-300 hover:border-amber-500 text-xs transition-colors"
    >
      <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
      <span className="font-mono">{label}</span>
    </button>
  )
}

export default function Layout() {
  const location = useLocation()
  const navigate = useNavigate()
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('sidebarCollapsed') === '1')
  useEffect(() => { localStorage.setItem('sidebarCollapsed', collapsed ? '1' : '0') }, [collapsed])

  const workspace: LabMarket = location.pathname.startsWith('/cn') ? 'cn' : 'us'

  useEffect(() => {
    try {
      localStorage.setItem(WORKSPACE_STORAGE_KEY, workspace)
    } catch {
      // ignore storage failure
    }
  }, [workspace])

  const switchWorkspace = (target: LabMarket) => {
    if (target === workspace) return
    const stripped = location.pathname.replace(/^\/(us|cn)(?=\/|$)/, '')
    const subPath = stripped === '/' ? '' : stripped
    const nextPath = SHARED_SUBPATHS.has(subPath) ? `/${target}${subPath}` : `/${target}`
    navigate(nextPath)
  }

  const navItems = NAV_BY_WORKSPACE[workspace]

  return (
    <div className="flex h-screen bg-slate-900 text-slate-200 overflow-hidden">
      {/* 侧边栏 */}
      <aside className={`${collapsed ? 'w-14' : 'w-48'} flex-shrink-0 bg-slate-800 border-r border-slate-700/60 flex flex-col transition-all duration-200`}>
        <div className={`pt-4 pb-3 ${collapsed ? 'px-0 flex justify-center' : 'px-4'}`}>
          <div className="flex items-center gap-2.5">
            <img src="/logo.png" alt="logo" className="w-8 h-8 rounded-lg object-contain flex-shrink-0" />
            {!collapsed && (
              <div className="min-w-0">
                <div className="text-sm font-bold text-slate-200">QuanTrading</div>
                <div className="text-xs text-slate-400 mt-0.5 truncate">
                  {workspace === 'cn' ? 'A股量化工作区' : '美股量化工作区'}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* 双工作区独立切换胶囊 */}
        <div className={`${collapsed ? 'px-1.5' : 'px-3'} pb-2`}>
          {collapsed ? (
            <button
              type="button"
              onClick={() => switchWorkspace(workspace === 'us' ? 'cn' : 'us')}
              title={`当前：${workspace === 'us' ? '美股工作区' : 'A股工作区'} · 点击切换至${workspace === 'us' ? 'A股' : '美股'}工作区`}
              className="w-full py-1.5 rounded-lg bg-slate-900/70 border border-slate-700 hover:border-blue-500 flex items-center justify-center text-base transition-colors"
            >
              {workspace === 'us' ? '🇺🇸' : '🇨🇳'}
            </button>
          ) : (
            <div
              role="group"
              aria-label="工作区切换"
              className="grid grid-cols-2 gap-1 p-1 rounded-lg bg-slate-900/70 border border-slate-700"
            >
              {(
                [
                  { key: 'us' as LabMarket, icon: '🇺🇸', label: '美股' },
                  { key: 'cn' as LabMarket, icon: '🇨🇳', label: 'A股' },
                ]
              ).map(ws => {
                const active = workspace === ws.key
                return (
                  <button
                    key={ws.key}
                    type="button"
                    aria-pressed={active}
                    onClick={() => switchWorkspace(ws.key)}
                    className={`flex items-center justify-center gap-1 py-1.5 rounded-md text-xs transition-colors ${
                      active
                        ? 'bg-blue-600 text-white font-medium shadow-sm'
                        : 'text-slate-400 hover:text-slate-200 hover:bg-slate-700/60'
                    }`}
                  >
                    <span>{ws.icon}</span>
                    <span>{ws.label}</span>
                  </button>
                )
              })}
            </div>
          )}
        </div>

        <nav className="flex-1 py-2">
          {navItems.map(item => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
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
        <header className="h-12 bg-slate-800 border-b border-slate-700/60 flex items-center justify-between px-5 flex-shrink-0">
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
            <DataFreshnessBadge market={workspace} />
            <MarketClock market={workspace} />
            <ThemeToggle />
          </div>
        </header>

        {/* 页面内容 */}
        <main className="flex-1 overflow-auto p-5">
          <ErrorBoundary resetKey={location.pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>
    </div>
  )
}
