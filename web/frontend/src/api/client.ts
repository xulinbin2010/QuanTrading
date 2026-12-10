import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 120_000,
})

export default api

// ── 本地模拟盘（Paper Portfolio，零券商依赖）──────────────────

export type PaperStrategy = 'rs_momentum'
export type PaperPoolMode = 'strict'

export interface PaperAccount {
  id: number
  strategy: PaperStrategy
  pool_mode: PaperPoolMode
  universe: string
  top_n: number
  rebalance_days: number
  initial_cash: number
  cash: number
  start_date: string
  last_run_date: string | null
  created_at: string
  updated_at: string
}

export interface PaperPosition {
  symbol: string
  shares: number
  avg_cost: number
  entry_date: string
  peak_price: number
  atr_at_entry: number | null
  pool_name: string | null
  sector: string | null
  industry: string | null
  cur_price: number
  market_value: number
  weight: number
  unrealized_pnl: number
  unrealized_pnl_pct: number
  days_held: number
  stop_price: number | null
  stop_dist_pct: number | null
  stop_type: string
}

export interface PaperNextSignal {
  symbol: string
  score: number
  score_label: string
  close: number
  pool?: string | null
  sector?: string | null
  in_position?: boolean
}

export interface PaperSummaryResponse {
  account: PaperAccount
  running: boolean
  last_error: string | null
  metrics: {
    net_liquidation: number
    cash: number
    market_value: number
    cash_pct: number
    unrealized_pnl: number
    realized_pnl: number
    total_return: number
    spy_return: number
    excess_return: number
    max_drawdown: number
    positions_count: number
    total_trades: number
    win_rate: number
    total_commission: number
    as_of_date: string | null
  }
  positions: PaperPosition[]
  next_signals: PaperNextSignal[]
}

export interface PaperEquityPoint {
  date: string
  equity: number
  spy_equity: number
  cash: number
  market_value: number
  positions_count: number
}

export interface PaperTrade {
  id: number
  trade_date: string
  symbol: string
  action: 'BUY' | 'SELL'
  shares: number
  price: number
  commission: number
  pnl: number | null
  ret: number | null
  reason: string | null
  pool_name: string | null
  created_at: string
}

export const getPaperSummary = (includePreview = true) =>
  api.get<PaperSummaryResponse>('/paper/summary', { params: { include_preview: includePreview } }).then(r => r.data)

export const getPaperEquity = (limit = 500) =>
  api.get<PaperEquityPoint[]>('/paper/equity', { params: { limit } }).then(r => r.data)

export const getPaperTrades = (symbol?: string, limit = 200) =>
  api.get<PaperTrade[]>('/paper/trades', { params: { ...(symbol ? { symbol } : {}), limit } }).then(r => r.data)

export const stepPaperPortfolio = (auto_update = true) =>
  api.post('/paper/step', { auto_update }, { timeout: 300_000 }).then(r => r.data)

export const resetPaperPortfolio = (body: {
  strategy: PaperStrategy
  initial_cash: number
  start_date?: string
  pool_mode?: PaperPoolMode
  universe?: string
  top_n?: number
  rebalance_days?: number
  auto_backfill?: boolean
  auto_update?: boolean
}) => api.post('/paper/reset', body, { timeout: 300_000 }).then(r => r.data)

// ── 因子 / 个股详情 ──────────────────────────────────────

export type ScanUniverse = 'sp500+ndx+russell2000' | 'sp500+ndx' | 'sp500' | 'nasdaq100' | 'russell2000'

export interface MarketStatus {
  phase: 'weekend' | 'holiday' | 'premarket' | 'intraday' | 'closing' | 'closed'
  label: string
  is_trading_day: boolean
  et_date: string
  et_time: string
  latest_closed_day: string
}

export interface SyncStatus {
  running: boolean
  phase: 'idle' | 'constituents' | 'downloading' | 'stock_info' | 'finalizing' | 'done' | 'cancelled' | 'error'
  universe: string | null
  total_symbols: number
  completed_symbols: number
  written_symbols: number
  failed_symbols: number
  current_batch: number
  total_batches: number
  started_at: string | null
  finished_at: string | null
  elapsed_seconds: number | null
  error: string | null
  summary: string | null
}

export interface DataFreshness {
  universe: string
  status: 'up_to_date' | 'partial' | 'behind'
  needs_sync: boolean
  local_as_of: string | null
  spy_date: string | null
  target_date: string
  lag_trading_days: number | null
  total_symbols: number
  up_to_date_count: number
  behind_recent_count: number
  long_stale_count: number
  missing_count: number
  behind_recent_symbols?: string[]
  missing_symbols?: string[]
  unfillable_symbols?: string[]
  unfillable_count?: number
  market_status: MarketStatus
  sync: SyncStatus
}

export interface ScanResult {
  rows: any[]; coverage: Record<string, { total: number; valid: number; pct: number }>; total: number
  scanning: boolean; status: 'scanning' | 'error' | 'ready'; error?: string | null
  universe_count?: number; scanned_count?: number; uncovered_count?: number; returned_count?: number
  data_as_of?: string | null; target_date?: string | null; lag_trading_days?: number | null
  market_status?: MarketStatus
  updated_at?: string; elapsed_seconds?: number
  sources?: Record<string, { source: string; as_of?: string; cached: boolean; count?: number }>
}
export const getUniverses  = () => api.get<ScanUniverse[]>('/factors/universes').then(r => r.data)
export const getTickers    = (universe: string) =>
  api.get('/factors/tickers', { params: { universe } }).then(r => r.data)
export const scanFactors   = (universe: ScanUniverse, top = 100, force = false) =>
  api.get<ScanResult>('/factors/scan', { params: { universe, top, force } }).then(r => r.data)
export const getDataFreshness = (universe: ScanUniverse | string = 'sp500+ndx') =>
  api.get<DataFreshness>('/factors/freshness', { params: { universe } }).then(r => r.data)
export const startDataSync = (body: {
  universe: string
  refresh_constituents?: boolean
  force_refresh_recent_days?: number
}) => api.post<SyncStatus>('/factors/sync', body).then(r => r.data)
export const getDataSyncStatus = () =>
  api.get<SyncStatus>('/factors/sync/status').then(r => r.data)
export const cancelDataSync = () =>
  api.post<SyncStatus>('/factors/sync/cancel').then(r => r.data)
type StockDetailRange = number | { years: 1 | 2 }
export const getStockDetail = (symbol: string, range: StockDetailRange = 120) =>
  api.get(`/factors/stock/${symbol}`, { params: typeof range === 'number' ? { days: range } : range }).then(r => r.data)
export const getStockNews = (symbol: string) =>
  api.get(`/factors/stock/${symbol}/news`).then(r => r.data)
export const getEarningsDates  = (symbols: string[]) =>
  api.get('/factors/earnings', { params: { symbols: symbols.join(',') } }).then(r => r.data as Record<string, string | null>)

export const clearFactorCache = (universe?: string) =>
  api.delete('/factors/cache', { params: { universe } }).then(r => r.data)
export const getFactorRegistry = () =>
  api.get('/factors/registry').then(r => r.data)

// ── 策略回测 ──────────────────────────────────────────────

export interface BacktestParams {
  period?: string
  start?: string
  end?: string
  universe: string
  top_n: number
  min_cap_b?: number
  max_cap_b?: number
  deny_industries?: string[]
  daily?: boolean
  factors?: string[]
  factor_params?: Record<string, Record<string, any>>
  pool_mode?: 'strict'
  strategy?: 'rs_momentum'
  // 止损参数覆盖（undefined = 使用 config DB 值）
  stop_loss_pct?:              number
  atr_stop_multiplier?:        number
  atr_stop_floor?:             number
  trail_stop_activate_pct?:    number
  trail_stop_pct?:             number
  trail_stop_tier1_threshold?: number
  trail_stop_tier1_pct?:       number
  trail_stop_tier2_threshold?: number
  trail_stop_tier2_pct?:       number
  rs_decay_enabled?:           boolean
  rs_decay_threshold?:         number
  rs_decay_min_profit?:        number
  time_stop_days?:             number
  time_stop_min_return?:       number
}

export const runBacktest      = (params: BacktestParams) =>
  api.post('/backtest/run', params).then(r => r.data)
export const getBacktestStatus = (taskId: string) =>
  api.get(`/backtest/status/${taskId}`).then(r => r.data)
export const getBacktestResult = (taskId: string) =>
  api.get(`/backtest/result/${taskId}`).then(r => r.data)
export const getBacktestHistory = () =>
  api.get('/backtest/history').then(r => r.data)

export const listFactorCombos = () =>
  api.get('/backtest/combos').then(r => r.data as FactorCombo[])
export const saveFactorCombo = (name: string, factors: string[], factor_params?: Record<string, any>) =>
  api.post('/backtest/combos', { name, factors, factor_params: factor_params ?? {} }).then(r => r.data as FactorCombo)
export const deleteFactorCombo = (id: string) =>
  api.delete(`/backtest/combos/${id}`).then(r => r.data)

export interface FactorCombo {
  id: string
  name: string
  builtin: boolean
  factors: string[]
  factor_params: Record<string, any>
  description?: string
  created_at?: string
}

export const runWalkForward = (params: {
  train_months: number; test_months: number
  total_start: string; total_end?: string
  universe: string; top_n: number
}) => api.post('/backtest/walk-forward', params).then(r => r.data)

// ── 系统配置 ──────────────────────────────────────────────

export const getConfig    = () => api.get('/config').then(r => r.data)
export const updateConfig = (params: { key: string; value: string }[]) =>
  api.put('/config', { params }).then(r => r.data)
export const reloadConfig = () => api.post('/config/reload').then(r => r.data)

// ── 任务调度 ──────────────────────────────────────────────

export interface SchedulerDataStatus {
  us: DataFreshness
  cn: {
    boards: Record<CNBoardKey, CNFreshness>
    needs_sync: boolean
    max_lag_trading_days: number
    total_behind: number
    total_missing: number
    total_unfillable?: number
    total_long_stale: number
  }
  running_data_tasks: Record<string, number>
}

export const getSchedulerTasks  = () => api.get('/scheduler/tasks').then(r => r.data)
export const upsertSchedulerTask = (body: object) =>
  api.post('/scheduler/tasks', body).then(r => r.data)
export const deleteSchedulerTask = (taskId: string) =>
  api.delete(`/scheduler/tasks/${taskId}`).then(r => r.data)
export const runTaskNow         = (taskId: string) =>
  api.post(`/scheduler/tasks/${taskId}/run-now`).then(r => r.data)
export const cancelSchedulerTask = (taskId: string) =>
  api.post(`/scheduler/tasks/${taskId}/cancel`).then(r => r.data)
export const getSchedulerDataStatus = () =>
  api.get<SchedulerDataStatus>('/scheduler/data-status').then(r => r.data)
export const getTaskRuns        = (taskId?: string, limit = 50) =>
  api.get('/scheduler/runs', { params: { task_id: taskId, limit } }).then(r => r.data)
export const getRunLog          = (runId: number) =>
  api.get(`/scheduler/runs/${runId}/log`).then(r => r.data)
export const deleteTaskRun      = (runId: number) =>
  api.delete(`/scheduler/runs/${runId}`).then(r => r.data)
export const getCronPreview     = (expr: string, count = 5, tz = 'Asia/Shanghai') =>
  api.get('/scheduler/cron-preview', { params: { expr, count, tz } }).then(r => r.data)

// ── 收益对比 ──────────────────────────────────────────────

export const getComparison = (symbols: string[], start: string, end?: string) =>
  api.get('/compare', { params: { symbols: symbols.join(','), start, end }, timeout: 120_000 }).then(r => r.data)

// ── 单股回测（EMA21 补仓）──────────────────────────────────

export type SingleBacktestParams = {
  symbol: string; start: string; end: string
  initial_cash?: number; base_pct?: number
  add_size_mult?: number; max_adds?: number
  touch_tol?: number; sell_atr_mult?: number
  stop_ema_period?: number; ema_fast?: number
  entry_mode?: 'rs_momentum' | 'ema_relaxed'
}
export const runSingleBacktest    = (params: SingleBacktestParams) =>
  api.post('/single-bt/run', params).then(r => r.data as { task_id: string })
export const getSingleBtStatus    = (task_id: string) =>
  api.get(`/single-bt/status/${task_id}`).then(r => r.data)
export const getSingleBtResult    = (task_id: string) =>
  api.get(`/single-bt/result/${task_id}`).then(r => r.data)
export const getSingleBtHistory   = (limit = 30) =>
  api.get('/single-bt/history', { params: { limit } }).then(r => r.data as { items: any[] })

// ── 风险监控 ─────────────────────────────────────────────────

export const getRiskThermometer = (force = false) =>
  api.get('/risk/thermometer', { params: force ? { force: true } : {} }).then(r => r.data)
export const getFearGreed = (force = false) =>
  api.get('/risk/fear-greed', { params: force ? { force: true } : {} }).then(r => r.data)
export const getRiskDashboard = (force = false) =>
  api.get('/risk/dashboard', {
    params: force ? { force: true } : {},
    timeout: 120_000,
  }).then(r => r.data)

// ── 杠杆压力监控 ─────────────────────────────────────────────

export const getLeverageDashboard = (force = false) =>
  api.get('/leverage/dashboard', {
    params: force ? { force: true } : {},
    timeout: 120_000,
  }).then(r => r.data)

// ── A 股分板块量化（选股扫描 + 策略回测）──────────────────

export type CNBoardKey = 'main' | 'chinext' | 'star'
export type CNStrategyKey = 'cn_rs_momentum' | 'cn_rotation'

export interface CNBoardInfo {
  key: CNBoardKey
  name: string
  short_name: string
  benchmark: string
  benchmark_name: string
  limit_pct: number
  min_buy_shares: number
  buy_step: number
  description: string
  defaults: {
    rs_period: number
    stop_loss_pct: number
    atr_stop_multiplier: number
    atr_stop_floor: number
    trail_activate_pct: number
    trail_stop_pct: number
    avoid_limit_up_pct: number
    max_positions: number
    position_pct: number
    rebalance_days: number
    rotation_top_n: number
    bear_brake_pct: number
  }
}

export interface CNFreshness {
  board: CNBoardKey
  board_name: string
  benchmark: string
  benchmark_name: string
  bench_date?: string | null
  status: 'up_to_date' | 'partial' | 'behind' | 'empty'
  needs_sync: boolean
  local_as_of?: string | null
  target_date?: string | null
  lag_trading_days: number
  total_symbols: number
  up_to_date_count: number
  behind_recent_count: number
  long_stale_count: number
  missing_count: number
  unfillable_count?: number
  unfillable_symbols?: string[]
  long_stale_symbols?: string[]
  market_status?: {
    phase: string
    label: string
    is_trading_day: boolean
    cn_date: string
    cn_time: string
    latest_closed_day: string
  }
  sync?: CNSyncStatus
}

export interface CNSyncStatus {
  running: boolean
  phase: string
  board?: string | null
  total_symbols: number
  completed_symbols: number
  written_symbols: number
  failed_symbols: number
  current_batch: number
  total_batches: number
  started_at?: string | null
  finished_at?: string | null
  elapsed_seconds?: number | null
  error?: string | null
  summary?: string | null
}

export interface CNBacktestParams {
  board: CNBoardKey
  strategy: CNStrategyKey
  period?: string
  start?: string
  end?: string
  initial_cash?: number
  max_positions?: number
  position_pct?: number
  stop_loss_pct?: number
  atr_stop_multiplier?: number
  trail_activate_pct?: number
  trail_stop_pct?: number
  rs_period?: number
  rebalance_days?: number
  rotation_top_n?: number
  regime_enabled?: boolean
  breadth_override_pct?: number | null
  force_flat_in_bear?: boolean
}

export const getCnBoards = () =>
  api.get<{ boards: CNBoardInfo[] }>('/cn/boards').then(r => r.data.boards)
export const getCnFreshness = (board: CNBoardKey = 'main') =>
  api.get<CNFreshness>('/cn/freshness', { params: { board } }).then(r => r.data)
export const startCnSync = (board: CNBoardKey, refresh_constituents = false) =>
  api.post<CNSyncStatus>('/cn/sync', { board, refresh_constituents }).then(r => r.data)
export const getCnSyncStatus = () =>
  api.get<CNSyncStatus>('/cn/sync/status').then(r => r.data)
export const cancelCnSync = () =>
  api.post<CNSyncStatus>('/cn/sync/cancel').then(r => r.data)
export const scanCnBoard = (board: CNBoardKey = 'main', top = 0, force = false) =>
  api.get('/cn/scan', { params: { board, top, force } }).then(r => r.data)
export const getCnStockDetail = (code: string, range: StockDetailRange = 120) =>
  api.get(`/cn/stock/${code}`, { params: typeof range === 'number' ? { days: range } : range }).then(r => r.data)
export const runCnBacktest = (params: CNBacktestParams) =>
  api.post<{ task_id: string }>('/cn/backtest/run', params).then(r => r.data)
export const getCnBacktestStatus = (task_id: string) =>
  api.get(`/cn/backtest/status/${task_id}`).then(r => r.data)
export const getCnBacktestResult = (task_id: string) =>
  api.get(`/cn/backtest/result/${task_id}`).then(r => r.data)
export const getCnBacktestHistory = (limit = 30) =>
  api.get('/cn/backtest/history', { params: { limit } }).then(r => r.data as { items: any[] })

// ── A 股本地模拟盘（当前持仓） ─────────────────────────────────

export interface CNPaperAccount {
  id: number
  board: CNBoardKey
  board_name: string
  benchmark: string
  benchmark_name: string
  strategy: 'cn_rs_momentum' | 'cn_rotation'
  strategy_label: string
  initial_cash: number
  cash: number
  max_positions: number
  position_pct: number
  rebalance_days: number
  rotation_top_n: number
  regime_enabled: number | boolean
  force_flat_in_bear: number | boolean
  min_buy_shares: number
  limit_pct: number
  universe_count: number
  start_date: string
  last_run_date: string | null
  latest_market_date: string
  needs_step: boolean
  net_liquidation: number
  market_value: number
  position_ratio: number
  total_pnl: number
  total_return: number
  bench_return: number
  excess_return: number
  unrealized_pnl: number
  realized_pnl: number
  total_commission: number
  total_trades: number
  win_rate: number
  max_drawdown: number
  positions_count: number
}

export interface CNPaperPosition {
  symbol: string
  name: string
  shares: number
  avg_cost: number
  current_price: number
  market_value: number
  weight: number
  unrealized_pnl: number
  return_pct: number
  entry_date: string
  days_held: number
  peak_price: number
  stop_price: number
  stop_label: string
  dist_to_stop: number
  t1_sellable: boolean
  suspended: boolean
  pending_exit_reason: string | null
}

export interface CNPaperPreviewSell {
  symbol: string
  name: string
  shares: number
  current_price: number
  return_pct: number
  reason: string
  deferred: boolean
}

export interface CNPaperPreviewBuy {
  symbol: string
  name: string
  close: number
  score: number
  score_label: string
  vol_ratio: number | null
  reason: string
  est_shares: number
  min_lot_cost: number
  affordable: boolean
}

export interface CNPaperSummaryResponse {
  account: CNPaperAccount
  regime: {
    available: boolean
    as_of?: string
    bench_name?: string
    bench_close?: number
    bench_ret_20d?: number
    breadth_pct?: number
    brake?: boolean
    score?: number
    state?: 'bull' | 'neutral' | 'bear'
    label?: string
  }
  positions: CNPaperPosition[]
  next_day_preview?: {
    signal_date: string
    allow_new: boolean
    eff_max_pos: number
    slots_available: number
    block_reason: string | null
    sells: CNPaperPreviewSell[]
    buys: CNPaperPreviewBuy[]
  } | null
  freshness?: CNFreshness | null
  run_status?: { running: boolean; last_error: string | null }
}

export interface CNPaperEquityPoint {
  date: string
  net_liquidation: number
  cash: number
  market_value: number
  return_pct: number
  bench_return_pct: number
  bench_close: number | null
  regime_state: string | null
  positions_count: number
}

export interface CNPaperTrade {
  id: number
  trade_date: string
  symbol: string
  name: string
  action: 'BUY' | 'SELL'
  shares: number
  price: number
  commission: number
  pnl: number | null
  ret: number | null
  reason: string | null
  created_at: string
}

export const getCnPaperSummary = (includePreview = true) =>
  api.get<CNPaperSummaryResponse>('/cn/paper/summary', { params: { include_preview: includePreview } }).then(r => r.data)

export const getCnPaperEquity = (limit = 500) =>
  api.get<CNPaperEquityPoint[]>('/cn/paper/equity', { params: { limit } }).then(r => r.data)

export const getCnPaperTrades = (symbol?: string, limit = 200) =>
  api.get<CNPaperTrade[]>('/cn/paper/trades', { params: { ...(symbol ? { symbol } : {}), limit } }).then(r => r.data)

export const stepCnPaperPortfolio = () =>
  api.post('/cn/paper/step', {}, { timeout: 300_000 }).then(r => r.data)

export const resetCnPaperPortfolio = (body: {
  board?: CNBoardKey
  strategy?: 'cn_rs_momentum' | 'cn_rotation'
  initial_cash?: number
  max_positions?: number
  position_pct?: number
  rebalance_days?: number
  rotation_top_n?: number
  regime_enabled?: boolean
  force_flat_in_bear?: boolean
  start_date?: string
  auto_backfill?: boolean
}) => api.post('/cn/paper/reset', body, { timeout: 300_000 }).then(r => r.data)
