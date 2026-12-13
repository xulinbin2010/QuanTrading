import { useState, useEffect, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  getSchedulerTasks, getTaskRuns, runTaskNow, cancelSchedulerTask,
  upsertSchedulerTask, deleteSchedulerTask, getRunLog, getCronPreview, deleteTaskRun,
  getSchedulerDataStatus, type CNBoardKey, type LabMarket,
} from '../api/client'
import { invalidateLabDomain, invalidateMarketDataDomain, invalidateRiskDomain, queryKeys } from '../api/queryKeys'
import { PageRuleTip } from '../components/HoverTip'

function getSchedulerRules(market: LabMarket): string[] {
  if (market === 'cn') {
    return [
      'A 股主板、创业板、科创板 K 线增量更新与停服多日补齐统一收口至本页；选股扫描、策略回测及模拟盘仅读取本地 Parquet 缓存。',
      '即使服务关闭多日未触发定时任务，重新打开后点击一键补齐即可自动补回所有落后交易日与中间空洞，并自动刷新内存扫描缓存。',
      '盘中手动执行会自动按最近已收盘交易日截断（A 股 15:05 北京时间），绝不写入未收盘 K 线；执行记录默认保留最近 3 天。',
    ]
  }
  return [
    '美股核心池与罗素 2000 的 K 线增量更新、停服多日补齐、风险快照预热与健康修复统一收口至本页；市场扫描与模拟盘仅读取本地缓存。',
    '即使服务关闭多日未触发定时任务，重新打开后点击一键补齐即可自动补回所有落后交易日与近一年中间空洞，并自动刷新内存因子缓存。',
    '盘中手动执行会自动按最近已收盘交易日截断（美股 16:15 ET），绝不写入未收盘 K 线；执行记录默认保留最近 3 天。',
  ]
}

function cronToHuman(expr: string, tz = 'Asia/Shanghai'): string {
  try {
    const [mn, hr, , , dw] = expr.split(' ')
    const dayMap: Record<string, string> = {
      '1-5': '周一至五',
      '2-6': '周二至六',
      '*': '每天',
      '6': '每周六',
      '0': '每周日',
      '7': '每周日',
    }
    const days = dayMap[dw] ?? `周${dw}`
    const tzLabel = tz === 'America/New_York' ? '美东' : '北京'
    return `${days} ${hr.padStart(2, '0')}:${mn.padStart(2, '0')} ${tzLabel}`
  } catch {
    return expr
  }
}

function StatusDot({ status }: { status?: string }) {
  if (status === 'success') return <span className="text-green-400">●</span>
  if (status === 'failed') return <span className="text-red-400">●</span>
  if (status === 'running') return <span className="text-yellow-400 animate-pulse">●</span>
  return <span className="text-slate-600">●</span>
}

function LogModal({ runId, isRunning, onClose }: { runId: number; isRunning?: boolean; onClose: () => void }) {
  const { data, isLoading } = useQuery({
    queryKey: ['run-log', runId],
    queryFn: () => getRunLog(runId),
    refetchInterval: isRunning ? 2500 : false,
  })

  const logRef = useRef<HTMLPreElement>(null)
  useEffect(() => {
    if (logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight
    }
  }, [data?.log])

  return (
    <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50" onClick={onClose}>
      <div className="bg-slate-800 rounded-xl border border-slate-700 w-[760px] max-w-[94vw] max-h-[82vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between px-5 py-3 border-b border-slate-700">
          <div className="flex items-center gap-2">
            <span className="text-white font-medium text-sm">执行日志 #{runId}</span>
            {isRunning && (
              <span className="flex items-center gap-1 text-xs text-yellow-400">
                <span className="w-1.5 h-1.5 rounded-full bg-yellow-400 animate-pulse" />
                运行中
              </span>
            )}
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-white">✕</button>
        </div>
        <div className="flex-1 overflow-auto p-4">
          {isLoading ? (
            <div className="text-slate-400 text-sm">加载中...</div>
          ) : (
            <pre ref={logRef} className="text-xs text-slate-300 font-mono whitespace-pre-wrap leading-5 max-h-full overflow-auto">
              {data?.log || (isRunning ? '任务启动中，等待输出...' : '（无日志）')}
            </pre>
          )}
        </div>
      </div>
    </div>
  )
}

function getCategoryOrder(market: LabMarket): { key: string; title: string; subtitle: string }[] {
  const mLabel = market === 'cn' ? 'A 股' : '美股'
  return [
    { key: 'data', title: `${mLabel}行情补齐与数据维护`, subtitle: '支持停服多日后手动一键补齐缺失交易日与中间空洞，盘中自动截断不写入未收盘 K 线' },
    { key: 'strategy', title: `${mLabel}模拟盘调度`, subtitle: `紧随${mLabel}收盘行情补齐之后，纯本地自动推进${mLabel}模拟盘组合` },
    { key: 'maintenance', title: '系统维护', subtitle: '定期清理过期日志文件与调度执行记录（双工作区共用）' },
    { key: 'custom', title: '自定义任务', subtitle: `当前${mLabel}工作区的自定义调度命令（支持随时编辑与删除）` },
  ]
}

export default function Scheduler({ market = 'us' }: { market?: LabMarket }) {
  const [selectedLog, setSelectedLog] = useState<{ id: number; running: boolean } | null>(null)
  const [editTask, setEditTask] = useState<any | null>(null)
  const [runFilterTask, setRunFilterTask] = useState<string>('')
  const [cronTimes, setCronTimes] = useState<string[]>([])
  const [cronError, setCronError] = useState<string>('')
  const [localRunning, setLocalRunning] = useState<Set<string>>(new Set())
  const queryClient = useQueryClient()

  // cron 预览：输入后 600ms debounce 调用后端
  useEffect(() => {
    const expr = editTask?.cron_expr?.trim()
    if (!expr) { setCronTimes([]); setCronError(''); return }
    const tz = editTask?.tz ?? 'Asia/Shanghai'
    const timer = setTimeout(async () => {
      try {
        const res = await getCronPreview(expr, 5, tz)
        setCronTimes(res.times ?? [])
        setCronError(res.error ?? '')
      } catch {
        setCronTimes([])
        setCronError('解析失败')
      }
    }, 600)
    return () => clearTimeout(timer)
  }, [editTask?.cron_expr, editTask?.tz])

  const { data: tasks = [], isLoading: tasksLoading, isError: tasksError } = useQuery({
    queryKey: ['scheduler-tasks', market],
    queryFn: () => getSchedulerTasks(market),
    refetchInterval: (query) => {
      const data = query.state.data as any[] | undefined
      const hasRunning = data?.some(t => t.is_running || t.last_run?.status === 'running') || localRunning.size > 0
      return hasRunning ? 3_000 : 15_000
    },
    retry: 1,
  })

  const { data: dataStatus, isFetching: statusFetching, refetch: refetchDataStatus } = useQuery({
    queryKey: ['scheduler-data-status', market],
    queryFn: () => getSchedulerDataStatus(market),
    staleTime: 15_000,
    refetchInterval: (query) => {
      const running = query.state.data?.running_data_tasks
      return (running && Object.keys(running).length > 0) || localRunning.size > 0 ? 4_000 : 60_000
    },
    refetchOnWindowFocus: false,
  })

  const todayBJ = new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Shanghai' })

  const { data: runs = [], isLoading: runsLoading } = useQuery({
    queryKey: ['task-runs', market, runFilterTask],
    queryFn: () => getTaskRuns(runFilterTask || undefined, 50, market),
    refetchInterval: (query) => {
      const data = query.state.data as any[] | undefined
      const hasRunning = data?.some(r => r.status === 'running') || localRunning.size > 0
      return hasRunning ? 3_000 : 10_000
    },
    retry: 1,
  })

  const runningTaskIds = new Set<string>([
    ...(tasks as any[]).filter(t => t.is_running).map(t => t.task_id),
    ...(runs as any[]).filter(r => r.status === 'running').map(r => r.task_id),
    ...Array.from(localRunning),
  ])

  const runningRunMap = new Map<string, number>()
  for (const t of tasks as any[]) {
    if (t.running_run_id) runningRunMap.set(t.task_id, t.running_run_id)
  }
  for (const r of runs as any[]) {
    if (r.status === 'running' && !runningRunMap.has(r.task_id)) {
      runningRunMap.set(r.task_id, r.id)
    }
  }

  // 当任意运行中任务结束时立即刷新执行记录，并按任务域联动刷新模拟盘/风控/行情缓存
  const prevRunningSet = useRef<Set<string>>(new Set())
  useEffect(() => {
    const finished: string[] = []
    prevRunningSet.current.forEach(id => {
      if (!runningTaskIds.has(id)) finished.push(id)
    })
    if (finished.length > 0) {
      queryClient.invalidateQueries({ queryKey: queryKeys.scheduler.runs(market) })
      queryClient.invalidateQueries({ queryKey: queryKeys.scheduler.tasks(market) })
      if (finished.some(id => id === 'paper_trader' || id === 'cn_paper_trader')) {
        invalidateLabDomain(queryClient)
      }
      if (finished.includes('risk_snapshot')) {
        invalidateRiskDomain(queryClient)
      }
    }
    prevRunningSet.current = new Set(runningTaskIds)
  }, [runningTaskIds.size, queryClient, market])

  const prevRunningDataCount = useRef(0)
  const watchedDataTasks = market === 'cn'
    ? ['cn_data_update']
    : ['data_update', 'russell2000_data_update', 'data_health_check']
  const currentRunningDataCount = watchedDataTasks.filter(id => runningTaskIds.has(id)).length
  useEffect(() => {
    if (prevRunningDataCount.current > 0 && currentRunningDataCount === 0) {
      invalidateMarketDataDomain(queryClient, market)
    }
    prevRunningDataCount.current = currentRunningDataCount
  }, [currentRunningDataCount, queryClient, market])

  const toggleMutation = useMutation({
    mutationFn: (task: any) => upsertSchedulerTask({
      task_id: task.task_id,
      name: task.name,
      command: task.command,
      cron_expr: task.cron_expr,
      enabled: !task.enabled,
      market: task.market,
    }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['scheduler-tasks', market] }),
  })

  const runNowMutation = useMutation({
    mutationFn: (taskId: string) => {
      setLocalRunning(prev => new Set(prev).add(taskId))
      return runTaskNow(taskId)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['task-runs', market] })
      queryClient.invalidateQueries({ queryKey: ['scheduler-tasks', market] })
      queryClient.invalidateQueries({ queryKey: ['scheduler-data-status', market] })
    },
    onError: (_err, taskId) => {
      setLocalRunning(prev => { const s = new Set(prev); s.delete(taskId); return s })
    },
  })

  const cancelMutation = useMutation({
    mutationFn: (taskId: string) => cancelSchedulerTask(taskId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['task-runs', market] })
      queryClient.invalidateQueries({ queryKey: ['scheduler-tasks', market] })
      queryClient.invalidateQueries({ queryKey: ['scheduler-data-status', market] })
    },
  })

  useEffect(() => {
    if (localRunning.size === 0) return
    const activeServerIds = new Set<string>([
      ...(tasks as any[]).filter(t => t.is_running).map(t => t.task_id),
      ...(runs as any[]).filter(r => r.status === 'running').map(r => r.task_id),
    ])
    setLocalRunning(prev => {
      const next = new Set(prev)
      prev.forEach(id => { if (activeServerIds.has(id)) next.delete(id) })
      return next.size === prev.size ? prev : next
    })
  }, [tasks, runs, localRunning.size])

  const deleteRunMutation = useMutation({
    mutationFn: (runId: number) => deleteTaskRun(runId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['task-runs', market] }),
  })

  const deleteTaskMutation = useMutation({
    mutationFn: (taskId: string) => deleteSchedulerTask(taskId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['scheduler-tasks', market] }),
  })

  const saveMutation = useMutation({
    mutationFn: (body: any) => upsertSchedulerTask({
      task_id: body.task_id,
      name: body.name,
      command: body.command,
      cron_expr: body.cron_expr,
      enabled: body.enabled,
      market: body.market ?? market,
    }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['scheduler-tasks', market] })
      setEditTask(null)
    },
  })

  const usFresh = dataStatus?.us
  const cnOverview = dataStatus?.cn
  const usRunning = runningTaskIds.has('data_update')
  const healthRunning = runningTaskIds.has('data_health_check')
  const cnRunning = runningTaskIds.has('cn_data_update')

  const renderTaskCard = (task: any) => {
    const isPending = runNowMutation.isPending && runNowMutation.variables === task.task_id
    const isRunning = runningTaskIds.has(task.task_id)
    const activeRunId = runningRunMap.get(task.task_id)
    return (
      <div key={task.task_id} className="bg-slate-800 rounded-lg border border-slate-700 p-4 flex flex-col justify-between gap-3">
        <div>
          <div className="flex items-start justify-between gap-2 mb-2">
            <div>
              <div className="text-white font-medium text-sm">{task.name}</div>
              <div className="text-xs text-slate-400 mt-0.5 font-mono">{task.task_id}</div>
            </div>
            <label className="relative inline-flex items-center cursor-pointer flex-shrink-0" title={task.enabled ? '定时已启用' : '定时未启用'}>
              <input
                type="checkbox"
                className="sr-only peer"
                checked={task.enabled}
                onChange={() => toggleMutation.mutate(task)}
              />
              <div className="w-9 h-5 bg-slate-600 peer-checked:bg-blue-600 rounded-full peer transition-colors after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-4" />
            </label>
          </div>

          {task.description && (
            <p className="text-xs text-slate-400 leading-relaxed mb-2.5">{task.description}</p>
          )}

          <div className="space-y-1.5 text-xs text-slate-400">
            <div className="font-mono text-slate-300 bg-slate-700/50 rounded px-2 py-1 truncate" title={task.command}>
              {task.command}
            </div>
            <div className="flex flex-wrap justify-between gap-1">
              <span>⏱ {cronToHuman(task.cron_expr, task.tz)}</span>
              {task.next_run && <span className="text-slate-400">下次：{task.next_run}</span>}
            </div>
            {task.last_run && (
              <div className="flex items-center gap-1">
                <StatusDot status={task.last_run.status} />
                <span>上次：{task.last_run.started_at}</span>
                <span className={task.last_run.status === 'success' ? 'text-green-400' : task.last_run.status === 'failed' ? 'text-red-400' : 'text-yellow-400'}>
                  ({task.last_run.status})
                </span>
              </div>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          {isRunning ? (
            <>
              <button
                onClick={() => activeRunId && setSelectedLog({ id: activeRunId, running: true })}
                disabled={!activeRunId}
                className="px-2.5 py-1 text-xs rounded border border-blue-500/60 bg-blue-900/30 text-blue-300 hover:border-blue-400 transition-colors disabled:opacity-50"
              >
                <span className="flex items-center gap-1.5">
                  <span className="inline-block w-2 h-2 rounded-full bg-yellow-400 animate-pulse" />
                  运行中 · 看日志
                </span>
              </button>
              <button
                onClick={() => cancelMutation.mutate(task.task_id)}
                disabled={cancelMutation.isPending && cancelMutation.variables === task.task_id}
                className="px-2.5 py-1 text-xs rounded border border-red-700 bg-red-900/40 text-red-300 hover:border-red-500 transition-colors disabled:opacity-50"
              >
                停止
              </button>
            </>
          ) : (
            <button
              onClick={() => runNowMutation.mutate(task.task_id)}
              disabled={isPending}
              className="px-2.5 py-1 text-xs rounded transition-all active:scale-95 disabled:cursor-not-allowed
                bg-slate-700 hover:bg-slate-600 active:bg-slate-500 text-slate-200
                disabled:opacity-60"
            >
              {isPending ? (
                <span className="flex items-center gap-1">
                  <span className="inline-block w-2.5 h-2.5 border border-slate-400 border-t-transparent rounded-full animate-spin" />
                  触发中
                </span>
              ) : (
                '▶ 立即执行'
              )}
            </button>
          )}
          <button
            onClick={() => setEditTask({ ...task })}
            className="px-2.5 py-1 text-xs border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 rounded transition-colors"
          >
            编辑
          </button>
          {task.builtin === false && (
            <button
              onClick={() => {
                if (window.confirm(`确认删除自定义任务「${task.name}」？`)) {
                  deleteTaskMutation.mutate(task.task_id)
                }
              }}
              disabled={isRunning || deleteTaskMutation.isPending}
              className="px-2.5 py-1 text-xs border border-red-800 text-red-400 hover:text-red-300 hover:border-red-600 rounded transition-colors disabled:opacity-40"
            >
              删除
            </button>
          )}
        </div>
      </div>
    )
  }

  const marketLabel = market === 'cn' ? 'A股' : '美股'
  const categoryOrder = getCategoryOrder(market)

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-semibold text-white">{marketLabel}任务调度与行情补齐</h1>
            <PageRuleTip title={`${marketLabel}调度与补齐规则`} items={getSchedulerRules(market)} />
          </div>
          <p className="text-xs text-slate-400 mt-0.5">
            {market === 'cn'
              ? '管理 A 股三板块（主板 / 创业板 / 科创板）K 线补齐与 A 股模拟盘定时任务，支持服务离线后随时手动补回丢失交易日'
              : '管理美股 K 线补齐、风险快照预热、数据健康修复与美股模拟盘定时任务，支持服务离线后随时手动补回丢失交易日'}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => refetchDataStatus()}
            disabled={statusFetching}
            className="px-3 py-1.5 text-xs border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 rounded transition-colors disabled:opacity-50"
          >
            {statusFetching ? '检查中…' : '↻ 刷新行情状态'}
          </button>
          <button
            onClick={() => setEditTask({
              task_id: '',
              name: '',
              command: '',
              cron_expr: market === 'cn' ? '0 16 * * 1-5' : '0 8 * * 2-6',
              enabled: true,
              market,
              _new: true,
            })}
            className="px-3 py-1.5 text-sm bg-blue-600 hover:bg-blue-500 text-white rounded transition-colors"
          >
            + 新建任务
          </button>
        </div>
      </div>

      {/* 本地行情数据状态总览（按当前工作区严格隔离展示） */}
      {dataStatus && market === 'us' && usFresh && (
        <div className="bg-slate-800 rounded-lg border border-slate-700 p-4 flex flex-col justify-between gap-3">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-semibold text-white">美股核心行情（SP500+NDX+关键ETF）</span>
                  {usFresh?.status === 'up_to_date' ? (
                    <span className="px-2 py-0.5 rounded text-xs bg-emerald-900/50 border border-emerald-700 text-emerald-300 font-medium">
                      已最新
                    </span>
                  ) : (
                    <span className="px-2 py-0.5 rounded text-xs bg-amber-900/40 border border-amber-700 text-amber-300 font-medium">
                      {usFresh && usFresh.lag_trading_days != null && usFresh.lag_trading_days > 0
                        ? `落后 ${usFresh.lag_trading_days} 个交易日`
                        : '待补齐'}
                    </span>
                  )}
                </div>
                <span className="text-xs text-slate-400">{usFresh?.market_status?.label ?? ''}</span>
              </div>

              <div className="text-xs text-slate-400 font-mono">
                本地截止：{usFresh?.local_as_of ?? '暂无'} · 目标收盘日：{usFresh?.target_date ?? '—'}
              </div>

              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-400">
                <span>
                  最新：<span className="font-mono text-emerald-400">{usFresh?.up_to_date_count ?? 0}</span>/{usFresh?.total_symbols ?? 0}
                </span>
                {(usFresh?.behind_recent_count ?? 0) > 0 && (
                  <span>待补：<span className="font-mono text-amber-400">{usFresh?.behind_recent_count}</span></span>
                )}
                {(usFresh?.missing_count ?? 0) > 0 && (
                  <span>缺失：<span className="font-mono text-amber-400">{usFresh?.missing_count}</span></span>
                )}
                {(usFresh?.long_stale_count ?? 0) > 0 && (
                  <span>长期停牌/退市：<span className="font-mono">{usFresh?.long_stale_count}</span></span>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-700/70">
              {usRunning ? (
                <>
                  <button
                    onClick={() => {
                      const rid = runningRunMap.get('data_update')
                      if (rid) setSelectedLog({ id: rid, running: true })
                    }}
                    className="px-3 py-1.5 text-xs rounded border border-blue-500/60 bg-blue-900/30 text-blue-300 hover:border-blue-400 transition-colors"
                  >
                    美股补齐运行中 · 查看日志
                  </button>
                  <button
                    onClick={() => cancelMutation.mutate('data_update')}
                    className="px-2.5 py-1.5 text-xs rounded border border-red-700 bg-red-900/40 text-red-300 hover:border-red-500 transition-colors"
                  >
                    停止
                  </button>
                </>
              ) : (
                <button
                  onClick={() => runNowMutation.mutate('data_update')}
                  disabled={runNowMutation.isPending && runNowMutation.variables === 'data_update'}
                  className="px-3 py-1.5 text-xs font-medium rounded bg-blue-600 hover:bg-blue-500 text-white transition-colors disabled:opacity-50"
                >
                  {usFresh?.needs_sync ? '▶ 补齐美股缺失数据' : '▶ 检查并补齐美股'}
                </button>
              )}

              {healthRunning ? (
                <button
                  onClick={() => {
                    const rid = runningRunMap.get('data_health_check')
                    if (rid) setSelectedLog({ id: rid, running: true })
                  }}
                  className="px-2.5 py-1.5 text-xs rounded border border-blue-500/60 bg-blue-900/30 text-blue-300"
                >
                  健康修复运行中 · 看日志
                </button>
              ) : (
                <button
                  onClick={() => runNowMutation.mutate('data_health_check')}
                  disabled={runNowMutation.isPending && runNowMutation.variables === 'data_health_check'}
                  title="全库扫描并自动修复历史缺失、价格偏移、数据空洞与异常 Parquet"
                  className="px-2.5 py-1.5 text-xs rounded border border-slate-600 text-slate-300 hover:text-white hover:border-slate-400 transition-colors disabled:opacity-50"
                >
                  健康检查与修复
                </button>
              )}
            </div>
        </div>
      )}

      {dataStatus && market === 'cn' && cnOverview && (
        <div className="bg-slate-800 rounded-lg border border-slate-700 p-4 flex flex-col justify-between gap-3">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-semibold text-white">A 股三板块行情（主板 / 创业板 / 科创板）</span>
                  {!cnOverview?.needs_sync ? (
                    <span className="px-2 py-0.5 rounded text-xs bg-emerald-900/50 border border-emerald-700 text-emerald-300 font-medium">
                      全部已最新
                    </span>
                  ) : (
                    <span className="px-2 py-0.5 rounded text-xs bg-amber-900/40 border border-amber-700 text-amber-300 font-medium">
                      {cnOverview.max_lag_trading_days > 0
                        ? `最大落后 ${cnOverview.max_lag_trading_days} 个交易日`
                        : '部分标的待补齐'}
                    </span>
                  )}
                </div>
                <span className="text-xs text-slate-400">
                  {cnOverview?.boards?.main?.market_status?.label ?? ''}
                </span>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                {(['main', 'chinext', 'star'] as CNBoardKey[]).map(bk => {
                  const b = cnOverview?.boards?.[bk]
                  if (!b) return null
                  const pending = (b.behind_recent_count ?? 0) + (b.missing_count ?? 0)
                  const suspendedCount = (b.unfillable_count ?? 0) + (b.long_stale_count ?? 0)
                  const suspendedList = [
                    ...(b.unfillable_symbols ?? []),
                    ...(b.long_stale_symbols ?? []),
                  ]
                  return (
                    <div key={bk} className="rounded border border-slate-700/80 bg-slate-900/40 px-2.5 py-1.5 text-xs space-y-0.5">
                      <div className="flex items-center justify-between">
                        <span className="font-medium text-slate-200">{b.board_name}</span>
                        <span className={`font-mono ${b.needs_sync ? 'text-amber-400' : 'text-emerald-400'}`}>
                          {b.local_as_of ? b.local_as_of.slice(5) : '无'}
                        </span>
                      </div>
                      <div className="text-slate-400 font-mono flex items-center flex-wrap gap-x-1.5">
                        <span>最新 {b.up_to_date_count}/{b.total_symbols}</span>
                        {pending > 0 && <span className="text-amber-400">· 缺 {pending}</span>}
                        {suspendedCount > 0 && (
                          <span
                            className="text-slate-400 cursor-help"
                            title={`停牌或退市保留旧档（不计入待补）：${suspendedList.slice(0, 10).join(', ')}${suspendedList.length > 10 ? '...' : ''}`}
                          >
                            · 停牌 {suspendedCount}
                          </span>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-700/70">
              {cnRunning ? (
                <>
                  <button
                    onClick={() => {
                      const rid = runningRunMap.get('cn_data_update')
                      if (rid) setSelectedLog({ id: rid, running: true })
                    }}
                    className="px-3 py-1.5 text-xs rounded border border-blue-500/60 bg-blue-900/30 text-blue-300 hover:border-blue-400 transition-colors"
                  >
                    A股补齐运行中 · 查看日志
                  </button>
                  <button
                    onClick={() => cancelMutation.mutate('cn_data_update')}
                    className="px-2.5 py-1.5 text-xs rounded border border-red-700 bg-red-900/40 text-red-300 hover:border-red-500 transition-colors"
                  >
                    停止
                  </button>
                </>
              ) : (
                <button
                  onClick={() => runNowMutation.mutate('cn_data_update')}
                  disabled={runNowMutation.isPending && runNowMutation.variables === 'cn_data_update'}
                  className="px-3 py-1.5 text-xs font-medium rounded bg-blue-600 hover:bg-blue-500 text-white transition-colors disabled:opacity-50"
                >
                  {cnOverview?.needs_sync ? '▶ 补齐 A 股三板块缺失数据' : '▶ 检查并补齐 A 股'}
                </button>
              )}
              <span className="text-xs text-slate-400">
                目标收盘日：{cnOverview?.boards?.main?.target_date ?? '—'}
              </span>
            </div>
        </div>
      )}

      {/* 加载 / 错误状态 */}
      {tasksError && (
        <div className="bg-red-900/30 border border-red-800 rounded-lg px-4 py-3 text-sm text-red-300">
          调度器数据加载失败，请检查后端服务和数据库连接是否正常。
        </div>
      )}

      {/* 任务卡片 — 按职能分组 */}
      {tasksLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="bg-slate-800 rounded-lg border border-slate-700 p-4 animate-pulse">
              <div className="flex items-start justify-between mb-3">
                <div className="space-y-1.5">
                  <div className="h-4 w-36 bg-slate-700 rounded" />
                  <div className="h-3 w-20 bg-slate-700/60 rounded" />
                </div>
                <div className="h-5 w-9 bg-slate-700 rounded-full" />
              </div>
              <div className="space-y-2 mb-3">
                <div className="h-6 bg-slate-700/50 rounded" />
                <div className="h-3 w-48 bg-slate-700/40 rounded" />
              </div>
              <div className="flex gap-2">
                <div className="h-6 w-20 bg-slate-700 rounded" />
                <div className="h-6 w-12 bg-slate-700 rounded" />
              </div>
            </div>
          ))}
        </div>
      ) : tasks.length === 0 ? (
        <div className="text-center py-10 text-slate-400 text-sm">暂无任务，点击「+ 新建任务」添加</div>
      ) : (
        <div className="space-y-5">
          {categoryOrder.map(cat => {
            const groupTasks = (tasks as any[]).filter(t => (t.category || 'custom') === cat.key)
            if (groupTasks.length === 0) return null
            return (
              <div key={cat.key} className="space-y-2.5">
                <div className="flex flex-wrap items-baseline gap-2">
                  <h2 className="text-sm font-semibold text-slate-200">{cat.title}</h2>
                  <span className="text-xs text-slate-400">{cat.subtitle}</span>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {groupTasks.map(renderTaskCard)}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* 执行历史 */}
      <div className="bg-slate-800 rounded-lg border border-slate-700">
        <div className="px-4 py-3 border-b border-slate-700 flex flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-medium text-slate-300">最近执行记录</span>
          <select
            value={runFilterTask}
            onChange={e => setRunFilterTask(e.target.value)}
            className="bg-slate-700 border border-slate-600 rounded px-2.5 py-1 text-xs text-slate-200 focus:outline-none focus:border-blue-500"
          >
            <option value="">全部任务</option>
            {(tasks as any[]).map(t => (
              <option key={t.task_id} value={t.task_id}>{t.name}</option>
            ))}
          </select>
        </div>
        {runsLoading ? (
          <div className="px-4 py-8 text-center text-slate-400 text-sm animate-pulse">加载执行记录中...</div>
        ) : runs.length === 0 ? (
          <div className="px-4 py-8 text-center text-slate-400 text-sm">暂无执行记录</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-slate-400 border-b border-slate-700">
                  {['任务', '开始时间', '耗时', '状态', '操作'].map(h => (
                    <th key={h} className="px-4 py-2 text-left font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {runs.map((r: any) => {
                  const isToday = typeof r.started_at === 'string' && r.started_at.slice(0, 10) === todayBJ
                  return (
                    <tr key={r.id} className={`border-b border-slate-700/50 hover:bg-slate-700/30 ${isToday ? '' : 'opacity-60'}`}>
                      <td className="px-4 py-2 font-medium text-slate-300">{r.task_name}</td>
                      <td className="px-4 py-2 text-slate-400 font-mono">{r.started_at}</td>
                      <td className="px-4 py-2 text-slate-400">
                        {r.duration_s != null ? `${r.duration_s}s` : r.status === 'running' ? '运行中' : '-'}
                      </td>
                      <td className="px-4 py-2">
                        <span className={`flex items-center gap-1 ${
                          r.status === 'success' ? 'text-green-400' :
                          r.status === 'failed' ? 'text-red-400' :
                          r.status === 'running' ? 'text-yellow-400' : 'text-slate-400'
                        }`}>
                          <StatusDot status={r.status} />
                          {r.status}
                        </span>
                      </td>
                      <td className="px-4 py-2">
                        <div className="flex items-center gap-3">
                          <button
                            onClick={() => setSelectedLog({ id: r.id, running: r.status === 'running' })}
                            className="text-blue-400 hover:text-blue-300"
                          >
                            查看日志
                          </button>
                          <button
                            onClick={() => deleteRunMutation.mutate(r.id)}
                            disabled={deleteRunMutation.isPending}
                            className="text-red-400 hover:text-red-300 disabled:opacity-40"
                          >
                            删除
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 日志弹窗 */}
      {selectedLog !== null && (
        <LogModal
          runId={selectedLog.id}
          isRunning={selectedLog.running}
          onClose={() => setSelectedLog(null)}
        />
      )}

      {/* 编辑任务弹窗 */}
      {editTask && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50">
          <div className="bg-slate-800 rounded-xl border border-slate-700 w-[500px] max-w-[94vw]">
            <div className="flex items-center justify-between px-5 py-3 border-b border-slate-700">
              <div className="text-white font-medium text-sm">{editTask._new ? '新建任务' : '编辑任务'}</div>
              <button onClick={() => setEditTask(null)} className="text-slate-400 hover:text-white">✕</button>
            </div>
            <div className="p-5 space-y-3">
              {[
                { label: 'Task ID（唯一标识）', key: 'task_id', disabled: !editTask._new },
                { label: '任务名称', key: 'name' },
                { label: '执行命令', key: 'command' },
              ].map(({ label, key, disabled }) => (
                <div key={key}>
                  <label className="block text-xs text-slate-400 mb-1">{label}</label>
                  <input
                    disabled={disabled}
                    className="w-full bg-slate-700 border border-slate-600 rounded px-2 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-blue-500 disabled:opacity-50"
                    value={editTask[key] ?? ''}
                    onChange={e => setEditTask((t: any) => ({ ...t, [key]: e.target.value }))}
                  />
                </div>
              ))}
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  {editTask.tz === 'America/New_York'
                    ? 'Cron 表达式（美东时间，自动夏/冬令时）'
                    : 'Cron 表达式（北京时间）'}
                </label>
                <input
                  placeholder="0 22 * * 1-5"
                  className="w-full bg-slate-700 border border-slate-600 rounded px-2 py-1.5 text-sm text-white font-mono focus:outline-none focus:border-blue-500"
                  value={editTask.cron_expr ?? ''}
                  onChange={e => setEditTask((t: any) => ({ ...t, cron_expr: e.target.value }))}
                />
                {cronError && (
                  <div className="mt-1.5 text-xs text-red-400">{cronError}</div>
                )}
                {cronTimes.length > 0 && (
                  <div className="mt-1.5 space-y-0.5">
                    <div className="text-xs text-slate-400">未来5次执行时间（北京）：</div>
                    {cronTimes.map((t, i) => (
                      <div key={i} className="text-xs font-mono text-slate-400 pl-2">
                        {i + 1}. {t}
                      </div>
                    ))}
                  </div>
                )}
              </div>
              <label className="flex items-center gap-2 text-sm text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  className="accent-blue-500"
                  checked={editTask.enabled}
                  onChange={e => setEditTask((t: any) => ({ ...t, enabled: e.target.checked }))}
                />
                启用
              </label>
            </div>
            <div className="px-5 py-3 border-t border-slate-700 flex justify-end gap-2">
              <button
                onClick={() => setEditTask(null)}
                className="px-4 py-1.5 text-sm border border-slate-600 text-slate-300 hover:text-white rounded"
              >
                取消
              </button>
              <button
                onClick={() => {
                  const { _new, ...body } = editTask
                  saveMutation.mutate(body)
                }}
                disabled={saveMutation.isPending}
                className="px-4 py-1.5 text-sm bg-blue-600 hover:bg-blue-500 text-white rounded"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
