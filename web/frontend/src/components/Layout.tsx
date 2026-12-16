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
    { to: '/us/risk',      label: '风险监控', icon: '🛡️' },
    { to: '/us/paper',     label: '模拟盘',   icon: '💼' },
    { to: '/us/backtest',  label: '回测',     icon: '📈' },
    { to: '/us/scanner',   label: '市场扫描', icon: '🔭' },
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

const MOBILE_TABS_BY_WORKSPACE: Record<LabMarket, NavItem[]> = {
  us: [
    { to: '/us',       label: '决策',   icon: '📋', end: true },
    { to: '/us/risk',  label: '风控',   icon: '🛡️' },
    { to: '/us/paper', label: '模拟盘', icon: '💼' },
  ],
  cn: [
    { to: '/cn',         label: '决策',   icon: '📋', end: true },
    { to: '/cn/paper',   label: '模拟盘', icon: '💼' },
    { to: '/cn/scanner', label: '扫描',   icon: '🔭' },
  ],
}

const SHARED_SUBPATHS = new Set(['', '/paper', '/backtest', '/scanner', '/scheduler'])

type Theme = 'light' | 'dark' | 'system'
type AccentColor = 'orange' | 'blue' | 'emerald' | 'cyan' | 'violet'

const ACCENT_STORAGE_KEY = 'accentColor'

const ACCENTS: { key: AccentColor; label: string; swatch: string }[] = [
  { key: 'orange',  label: '活力橙', swatch: '#f97316' },
  { key: 'blue',    label: '专业蓝', swatch: '#3b82f6' },
  { key: 'emerald', label: '翡翠绿', swatch: '#10b981' },
  { key: 'cyan',    label: '冰川青', swatch: '#06b6d4' },
  { key: 'violet',  label: '星耀紫', swatch: '#8b5cf6' },
]

function useAccent(): [AccentColor, (a: AccentColor) => void] {
  const [accent, setAccentState] = useState<AccentColor>(() => {
    try {
      const saved = localStorage.getItem(ACCENT_STORAGE_KEY) as AccentColor
      return ACCENTS.some(item => item.key === saved) ? saved : 'orange'
    } catch {
      return 'orange'
    }
  })

  useEffect(() => {
    document.documentElement.dataset.accent = accent
  }, [accent])

  const setAccent = (next: AccentColor) => {
    try {
      localStorage.setItem(ACCENT_STORAGE_KEY, next)
    } catch {
      // ignore storage failure
    }
    setAccentState(next)
  }

  return [accent, setAccent]
}

function AccentToggle({
  accent,
  setAccent,
}: {
  accent: AccentColor
  setAccent: (a: AccentColor) => void
}) {
  const [open, setOpen] = useState(false)
  const current = ACCENTS.find(a => a.key === accent) ?? ACCENTS[0]

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen(s => !s)}
        title={`主题色：${current.label}`}
        aria-label={`切换主题色（当前：${current.label}）`}
        className="flex items-center gap-1.5 px-2 py-1 rounded border border-slate-600 text-slate-400 hover:text-slate-200 hover:border-slate-400 text-xs transition-colors"
      >
        <span
          aria-hidden="true"
          className="w-2.5 h-2.5 rounded-full shrink-0 ring-1 ring-white/30"
          style={{ backgroundColor: current.swatch }}
        />
        <span>{current.label}</span>
        <svg className="w-3 h-3 opacity-50" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
        </svg>
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-1 z-50 bg-slate-800 border border-slate-600 rounded-lg shadow-xl overflow-hidden min-w-[112px]">
            {ACCENTS.map(a => {
              const active = accent === a.key
              return (
                <button
                  key={a.key}
                  type="button"
                  onClick={() => { setAccent(a.key); setOpen(false) }}
                  className={`w-full flex items-center gap-2 px-3 py-2 text-xs transition-colors ${
                    active
                      ? 'bg-blue-600 text-white font-medium'
                      : 'text-slate-300 hover:bg-slate-700 hover:text-white'
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className={`w-2.5 h-2.5 rounded-full shrink-0 ${active ? 'ring-2 ring-white/80' : 'ring-1 ring-slate-500/40'}`}
                    style={{ backgroundColor: a.swatch }}
                  />
                  <span>{a.label}</span>
                </button>
              )
            })}
          </div>
        </>
      )}
    </div>
  )
}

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
    let resolved: 'dark' | 'day' | 'night' = 'dark'
    const previewTheme = new URLSearchParams(window.location.search).get('__theme')
    if (previewTheme === 'dark' || previewTheme === 'day' || previewTheme === 'night') {
      resolved = previewTheme
    } else if (t === 'dark') {
      resolved = 'dark'
    } else if (t === 'light') {
      // 浅色：按时间段切换白天灰调/夜晚白调
      resolved = isDayTime() ? 'day' : 'night'
    } else {
      // 跟随系统
      const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
      resolved = prefersDark ? 'dark' : (isDayTime() ? 'day' : 'night')
    }
    html.classList.add(resolved)
    const meta = document.querySelector('meta[name="theme-color"]')
    if (meta) {
      meta.setAttribute(
        'content',
        resolved === 'dark' ? '#0f172a' : resolved === 'day' ? '#edf0f5' : '#f0ede7',
      )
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

function ThemeToggle({
  theme,
  setTheme,
}: {
  theme: Theme
  setTheme: (t: Theme) => void
}) {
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
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [accent, setAccent] = useAccent()
  const [theme, setTheme] = useTheme()
  useEffect(() => { localStorage.setItem('sidebarCollapsed', collapsed ? '1' : '0') }, [collapsed])

  const workspace: LabMarket = location.pathname.startsWith('/cn') ? 'cn' : 'us'

  // 路由切换时自动关闭手机抽屉
  useEffect(() => {
    setMobileMenuOpen(false)
  }, [location.pathname])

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
  const mobileTabs = MOBILE_TABS_BY_WORKSPACE[workspace]
  const isInMobileTabs = mobileTabs.some(t =>
    t.end
      ? location.pathname === t.to || location.pathname === `${t.to}/`
      : location.pathname === t.to || location.pathname.startsWith(`${t.to}/`),
  )

  return (
    <div className="flex h-[100dvh] bg-slate-900 text-slate-200 overflow-hidden">
      {/* 桌面端侧边栏（< md 自动隐藏） */}
      <aside className={`hidden md:flex ${collapsed ? 'w-14' : 'w-48'} flex-shrink-0 bg-slate-800 border-r border-slate-700/60 flex-col transition-all duration-200`}>
        <div className={`pt-4 pb-3 ${collapsed ? 'px-0 flex justify-center' : 'px-4'}`}>
          <div className="flex items-center gap-2.5">
            <img src="/logo.png?v=3" alt="logo" className="w-9 h-9 rounded-lg object-contain flex-shrink-0" />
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
      <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
        {/* 顶栏：桌面完整版 + 手机精简版 */}
        <header className="h-12 bg-slate-800 border-b border-slate-700/60 flex items-center justify-between gap-2 px-3 md:px-5 flex-shrink-0">
          {/* 左侧：桌面折叠按钮 / 手机美股A股快切 */}
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => setCollapsed(c => !c)}
              title={collapsed ? '展开菜单' : '收起菜单'}
              className="hidden md:inline-flex p-1.5 -ml-2 rounded text-slate-400 hover:text-slate-200 hover:bg-slate-700 transition-colors"
            >
              <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.8}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </button>

            <div className="flex md:hidden items-center gap-2 min-w-0">
              <img src="/logo.png?v=3" alt="logo" className="w-7 h-7 rounded object-contain shrink-0" />
              <div
                role="group"
                aria-label="移动端工作区切换"
                className="inline-flex items-center p-0.5 rounded-lg bg-slate-900/70 border border-slate-700"
              >
                {(
                  [
                    { key: 'us' as LabMarket, label: '🇺🇸 美股' },
                    { key: 'cn' as LabMarket, label: '🇨🇳 A股' },
                  ]
                ).map(ws => {
                  const active = workspace === ws.key
                  return (
                    <button
                      key={ws.key}
                      type="button"
                      aria-pressed={active}
                      onClick={() => switchWorkspace(ws.key)}
                      className={`px-2 py-1 rounded-md text-xs transition-colors whitespace-nowrap ${
                        active
                          ? 'bg-blue-600 text-white font-medium'
                          : 'text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {ws.label}
                    </button>
                  )
                })}
              </div>
            </div>
          </div>

          {/* 右侧：行情灯 + 桌面时钟与外观切换 / 手机抽屉按钮 */}
          <div className="flex items-center gap-2 md:gap-3 shrink-0">
            <DataFreshnessBadge market={workspace} />
            <div className="hidden lg:flex items-center">
              <MarketClock market={workspace} />
            </div>
            <div className="hidden md:flex items-center gap-2">
              <AccentToggle accent={accent} setAccent={setAccent} />
              <ThemeToggle theme={theme} setTheme={setTheme} />
            </div>
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="打开完整菜单与外观设置"
              className="md:hidden p-1.5 rounded border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 transition-colors"
            >
              <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </button>
          </div>
        </header>

        {/* 页面内容（手机端底部为 Tab 栏预留空间） */}
        <main className="flex-1 overflow-y-auto overflow-x-hidden p-3 sm:p-4 md:p-5 pb-20 md:pb-5">
          <ErrorBoundary resetKey={location.pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>

      {/* 移动端底部固定 Tab 栏 */}
      <nav
        aria-label="移动端主导航"
        className="md:hidden fixed bottom-0 inset-x-0 z-40 bg-slate-800/95 backdrop-blur border-t border-slate-700/80 safe-bottom"
      >
        <div className="grid grid-cols-4 h-14">
          {mobileTabs.map(item => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                `flex flex-col items-center justify-center gap-0.5 text-[11px] transition-colors ${
                  isActive
                    ? 'text-blue-400 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`
              }
            >
              <span className="text-base leading-none">{item.icon}</span>
              <span>{item.label}</span>
            </NavLink>
          ))}
          <button
            type="button"
            onClick={() => setMobileMenuOpen(true)}
            aria-label="更多页面与外观设置"
            className={`flex flex-col items-center justify-center gap-0.5 text-[11px] transition-colors ${
              mobileMenuOpen || !isInMobileTabs
                ? 'text-blue-400 font-semibold'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <span className="text-base leading-none">☰</span>
            <span>更多</span>
          </button>
        </div>
      </nav>

      {/* 移动端滑出抽屉（全部菜单 + 时钟 + 主题色 + 明暗模式） */}
      {mobileMenuOpen && (
        <div className="md:hidden fixed inset-0 z-50 flex justify-end">
          <div
            className="fixed inset-0 bg-black/60 backdrop-blur-[1px]"
            onClick={() => setMobileMenuOpen(false)}
          />
          <div
            role="dialog"
            aria-modal="true"
            aria-label="导航与外观设置"
            className="relative z-10 w-72 max-w-[85vw] h-full bg-slate-800 border-l border-slate-700 shadow-2xl flex flex-col safe-bottom"
          >
            <div className="flex items-center justify-between px-4 py-3 border-b border-slate-700">
              <div className="flex items-center gap-2">
                <img src="/logo.png?v=3" alt="logo" className="w-7 h-7 rounded object-contain" />
                <div>
                  <div className="text-sm font-bold text-slate-100">QuanTrading</div>
                  <div className="text-[11px] text-slate-400">
                    {workspace === 'cn' ? 'A股量化工作区' : '美股量化工作区'}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setMobileMenuOpen(false)}
                aria-label="关闭菜单"
                className="p-1.5 rounded text-slate-400 hover:text-white hover:bg-slate-700"
              >
                ✕
              </button>
            </div>

            {/* 完整页面菜单 */}
            <nav className="flex-1 overflow-y-auto py-2">
              {navItems.map(item => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  onClick={() => setMobileMenuOpen(false)}
                  className={({ isActive }) =>
                    `flex items-center gap-3 px-4 py-3 text-sm transition-colors border-l-[4px] ${
                      isActive
                        ? 'border-blue-500 bg-slate-700/40 text-white font-medium'
                        : 'border-transparent text-slate-300 hover:bg-slate-700/60 hover:text-white'
                    }`
                  }
                >
                  <span className="text-base">{item.icon}</span>
                  <span>{item.label}</span>
                </NavLink>
              ))}
            </nav>

            {/* 底部外观与时钟区 */}
            <div className="border-t border-slate-700 p-4 space-y-3.5 bg-slate-900/40">
              <div>
                <div className="text-[11px] text-slate-400 mb-2">主题色</div>
                <div className="grid grid-cols-5 gap-1.5">
                  {ACCENTS.map(a => {
                    const active = accent === a.key
                    return (
                      <button
                        key={a.key}
                        type="button"
                        onClick={() => setAccent(a.key)}
                        title={a.label}
                        className={`flex flex-col items-center gap-1 py-1.5 rounded-lg border text-[10px] transition-colors ${
                          active
                            ? 'border-blue-500 bg-blue-900/30 text-slate-100 font-medium'
                            : 'border-slate-700 bg-slate-800/80 text-slate-400 hover:border-slate-500'
                        }`}
                      >
                        <span
                          aria-hidden="true"
                          className="w-3.5 h-3.5 rounded-full ring-1 ring-white/30"
                          style={{ backgroundColor: a.swatch }}
                        />
                        <span>{a.label.slice(-1)}</span>
                      </button>
                    )
                  })}
                </div>
              </div>

              <div>
                <div className="text-[11px] text-slate-400 mb-2">明暗模式</div>
                <div className="grid grid-cols-3 gap-1.5">
                  {THEMES.map(t => (
                    <button
                      key={t.key}
                      type="button"
                      onClick={() => setTheme(t.key)}
                      className={`flex items-center justify-center gap-1 py-1.5 rounded-lg border text-xs transition-colors ${
                        theme === t.key
                          ? 'bg-blue-600 border-blue-500 text-white font-medium'
                          : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:border-slate-500'
                      }`}
                    >
                      {t.icon}
                      <span>{t.label}</span>
                    </button>
                  ))}
                </div>
              </div>

              <div className="pt-1 flex items-center justify-between text-[11px] text-slate-400">
                <MarketClock market={workspace} />
                <span>v1.0</span>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
