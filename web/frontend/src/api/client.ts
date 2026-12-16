import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 120_000,
})

export default api

// ── 策略实验室（Strategy Lab，美股 & A 股多组合统一接口）────────

export type LabMarket = 'us' | 'cn'
export type LabStatus = 'running' | 'paused' | 'archived'
export type CNBearMode = 'strict_zero' | 'guarded_bear' | 'light_bear' | 'off'
export type CNNEntryMode = 'auto' | 'breakout' | 'pullback' | 'combo'

export interface LabStrategyMeta {
  id: string
  name: string
  market: LabMarket
  description: string
  default_params: Record<string, any>
  param_schema: {
    key: string
    label: string
    type: 'int' | 'float' | 'select'
    default: number | string
    min?: number
    max?: number
    options?: { value: string; label: string }[]
  }[]
}

export interface LabPluginMeta {
  id: string
  market: LabMarket
  category: string
  name: string
  description: string
  options?: { value: string; label: string }[]
  default_config: Record<string, any>
}

export interface LabStrategiesResponse {
  strategies: LabStrategyMeta[]
  plugins: LabPluginMeta[]
  us_universes: { key: string; label: string }[]
  cn_boards: {
    key: CNBoardKey
    label: string
    description: string
    defaults: CNBoardInfo['defaults']
  }[]
}

export interface LabPortfolioMetrics {
  initial_cash: number
  net_liquidation: number
  cash: number
  market_value: number
  bullet_cash: number
  bullet_market_value: number
  bullet_enabled: boolean
  unrealized_pnl: number
  realized_pnl: number
  bullet_realized_pnl: number
  total_return: number
  forward_return: number | null
  warmup_return: number | null
  has_warmup: boolean
  annual_return: number
  bench_return: number
  excess_return: number
  max_drawdown: number
  sharpe: number
  win_rate: number
  total_closed: number
  positions_count: number
  regime_state: string | null
}

export interface LabBulletState {
  enabled?: boolean
  reserve_pct?: number
  cash?: number
  frozen_budget?: number
  tranches_used?: number
  last_buy_date?: string | null
  entry_date?: string | null
  realized_pnl?: number
}

export interface LabPortfolioCard {
  id: number
  name: string
  market: LabMarket
  strategy_id: string
  strategy_name: string
  status: LabStatus
  is_primary: boolean
  universe: string
  universe_label: string
  start_date: string
  forward_start_date: string
  last_run_date: string | null
  plugins: Record<string, any>
  bullet_state: LabBulletState
  main_positions_count: number
  bullet_positions_count: number
  metrics: LabPortfolioMetrics
  created_at: string
  updated_at: string
}

export interface LabPosition {
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  shares: number
  avg_cost: number
  current_price: number
  market_value: number
  unrealized_pnl: number
  return: number
  weight: number
  entry_date: string
  peak_price: number
  stop_price: number | null
  stop_label: string
  sector: string | null
  industry: string | null
  pending_exit_reason: string | null
}

export interface LabPreviewSell {
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  reason: string
}

export interface LabPreviewBuy {
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  close: number | null
  score: number | null
  rs_score: number | null
  score_label: string
  vol_ratio: number | null
  sector: string | null
  reason: string
}

export interface LabPortfolioDetail {
  portfolio: {
    id: number
    name: string
    market: LabMarket
    strategy_id: string
    strategy_name: string
    status: LabStatus
    is_primary: boolean
    universe: string
    universe_label: string
    bench_name: string
    start_date: string
    forward_start_date: string
    last_run_date: string | null
    eval_day_counter: number
    params: Record<string, any>
    plugins: Record<string, any>
    bullet_state: LabBulletState
  }
  metrics: LabPortfolioMetrics
  regime: {
    available: boolean
    as_of?: string
    bench_name?: string
    bench_close?: number
    vix?: number | null
    spy_252d_dd?: number | null
    bench_ret_20d?: number | null
    breadth_pct?: number | null
    brake?: boolean
    bear_mode?: string
    score?: number
    state?: 'bull' | 'neutral' | 'bear'
    label?: string
    allow_new?: boolean
    eff_max_pos?: number
  }
  positions: LabPosition[]
  next_day_preview: {
    signal_date: string
    regime_state: string
    regime_score: number
    allow_new: boolean
    eff_max_pos: number
    slots_available: number
    block_reason: string | null
    sells: LabPreviewSell[]
    buys: LabPreviewBuy[]
  } | null
  running: boolean
  last_error: string | null
}

export interface LabEquityPoint {
  date: string
  net_liquidation: number
  cash: number
  market_value: number
  bullet_cash: number
  bullet_market_value: number
  bullet_total: number
  bench_equity: number | null
  bench_close: number | null
  regime_state: string | null
  positions_count: number
  is_warmup: boolean
}

export interface LabTrade {
  id: number
  portfolio_id: number
  trade_date: string
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  action: 'BUY' | 'SELL'
  shares: number
  price: number
  commission: number
  pnl: number | null
  ret: number | null
  reason: string | null
  is_warmup: number
  created_at: string
}

export interface LabCreatePayload {
  name: string
  market: LabMarket
  strategy_id: string
  universe: string
  initial_cash: number
  start_date?: string
  params_override?: Record<string, any>
  plugins?: Record<string, any>
  is_primary?: boolean
}

export interface LabClonePayload {
  name?: string
  start_date?: string
  initial_cash?: number
  params_override?: Record<string, any>
  plugins_override?: Record<string, any>
}

export interface LabPlaybookSell {
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  shares: number
  avg_cost: number
  current_price: number
  market_value: number
  unrealized_pnl: number
  return: number
  entry_date: string
  reason: string
  deferred_from_prev: boolean
  action_note: string
}

export interface LabPlaybookHoldingRisk {
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  shares: number
  avg_cost: number
  current_price: number
  market_value: number
  unrealized_pnl: number
  return: number
  weight: number
  entry_date: string
  peak_price: number
  stop_price: number | null
  stop_label: string
  stop_distance_pct: number | null
  alert_level: 'triggered' | 'danger' | 'caution' | 'safe'
  ema21: number | null
  ema21_dist_pct: number | null
  day_chg_pct: number | null
  sector: string | null
  industry: string | null
  is_planned_sell: boolean
  sell_reason: string | null
}

export interface LabPlaybookBuy {
  rank: number
  priority: 'primary' | 'backup'
  symbol: string
  name: string
  sleeve: 'main' | 'bullet'
  ref_price: number
  max_chase_price: number | null
  max_entry_slippage: number | null
  suggested_shares: number
  estimated_amount: number
  estimated_weight: number
  estimated_commission: number
  initial_stop_price: number | null
  initial_stop_pct: number | null
  initial_stop_label: string
  max_risk_amount: number | null
  max_risk_nav_pct: number | null
  score: number | null
  rs_score: number | null
  score_label: string
  vol_ratio: number | null
  reason: string
  ema21: number | null
  ema21_dist_pct: number | null
  day_chg_pct: number | null
  sector: string | null
  sector_held_count: number
  max_per_sector: number | null
  industry: string | null
  market_cap_b: number | null
  roe: number | null
  revenue_growth: number | null
  debt_to_equity: number | null
  min_buy_shares: number
  limit_pct: number | null
  warnings: string[]
}

export interface LabPlaybook {
  portfolio: {
    id: number
    name: string
    market: LabMarket
    strategy_id: string
    strategy_name: string
    status: LabStatus
    is_primary: boolean
    universe: string
    universe_label: string
    bench_name: string
    last_run_date: string | null
  }
  summary: {
    action_level: 'act' | 'watch' | 'hold'
    headline: string
    subtext: string
    signal_date: string
    data_as_of: string
    last_run_date: string | null
    needs_step: boolean
    sells_count: number
    buys_count: number
    actionable_buys_count: number
    danger_holdings_count: number
    holdings_count: number
    slots_available: number
    eff_max_pos: number
    total_nav: number
    main_nav: number
    cash_now: number
    estimated_sell_proceeds: number
    available_cash_for_buys: number
    bullet_enabled: boolean
    bullet_cash: number
    max_entry_slippage: number
  }
  regime: LabPortfolioDetail['regime'] & { block_reason?: string | null }
  sells: LabPlaybookSell[]
  holdings_risk: LabPlaybookHoldingRisk[]
  buys: LabPlaybookBuy[]
}

export interface LabEarningsAlert {
  blocked: boolean
  block_reason: string
  holding_badge: string
}

export const getLabStrategies = (market?: LabMarket) =>
  api.get<LabStrategiesResponse>('/lab/strategies', { params: market ? { market } : {} }).then(r => r.data)

export const listLabPortfolios = (market?: LabMarket, includeArchived = true) =>
  api.get<{ items: LabPortfolioCard[] }>('/lab/portfolios', {
    params: { ...(market ? { market } : {}), include_archived: includeArchived },
  }).then(r => r.data.items)

export const createLabPortfolio = (body: LabCreatePayload) =>
  api.post<{ portfolio: any; warmup: any; detail: LabPortfolioDetail }>('/lab/portfolios', body, { timeout: 300_000 }).then(r => r.data)

export const getLabPortfolioDetail = (id: number, includePreview = true) =>
  api.get<LabPortfolioDetail>(`/lab/portfolios/${id}`, { params: { include_preview: includePreview } }).then(r => r.data)

export const getLabPortfolioPlaybook = (id: number) =>
  api.get<LabPlaybook>(`/lab/portfolios/${id}/playbook`).then(r => r.data)

export const getLabEarningsAlerts = (symbols: string[]) =>
  api.get<Record<string, LabEarningsAlert>>('/lab/earnings-alerts', {
    params: { symbols: symbols.join(',') },
    timeout: 45_000,
  }).then(r => r.data)

export const getLabPortfolioEquity = (id: number, limit = 1000) =>
  api.get<LabEquityPoint[]>(`/lab/portfolios/${id}/equity`, { params: { limit } }).then(r => r.data)

export const getLabPortfolioTrades = (id: number, opts?: { sleeve?: 'main' | 'bullet'; is_warmup?: number; limit?: number }) =>
  api.get<LabTrade[]>(`/lab/portfolios/${id}/trades`, { params: opts }).then(r => r.data)

export const stepLabPortfolio = (id: number) =>
  api.post<{ step: any; detail: LabPortfolioDetail }>(`/lab/portfolios/${id}/step`, {}, { timeout: 300_000 }).then(r => r.data)

export const stepAllLabPortfolios = (market?: LabMarket) =>
  api.post('/lab/portfolios/step-all', market ? { market } : {}, { timeout: 300_000 }).then(r => r.data)

export const cloneLabPortfolio = (id: number, body: LabClonePayload) =>
  api.post<{ portfolio: any; warmup: any; detail: LabPortfolioDetail }>(`/lab/portfolios/${id}/clone`, body, { timeout: 300_000 }).then(r => r.data)

export const updateLabPortfolioStatus = (id: number, status: LabStatus) =>
  api.patch(`/lab/portfolios/${id}/status`, { status }).then(r => r.data)

export const setLabPrimaryPortfolio = (id: number) =>
  api.post(`/lab/portfolios/${id}/primary`).then(r => r.data)

export const deleteLabPortfolio = (id: number) =>
  api.delete(`/lab/portfolios/${id}`).then(r => r.data)

// ── 因子 / 个股详情 ──────────────────────────────────────

export const US_CORE_UNIVERSE = 'sp500+ndx' as const
export type ScanUniverse = typeof US_CORE_UNIVERSE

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
export const getTickers    = (universe: string = US_CORE_UNIVERSE) =>
  api.get('/factors/tickers', { params: { universe } }).then(r => r.data)
export const scanFactors   = (universe: ScanUniverse = US_CORE_UNIVERSE, top = 100, force = false) =>
  api.get<ScanResult>('/factors/scan', { params: { universe, top, force } }).then(r => r.data)
export const getDataFreshness = (universe: ScanUniverse | string = US_CORE_UNIVERSE) =>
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
  initial_cash?: number
  position_pct?: number
  exit_mode?: 'legacy' | 'simple'
  min_cap_b?: number
  max_cap_b?: number
  deny_industries?: string[]
  daily?: boolean
  factors?: string[]
  factor_params?: Record<string, Record<string, any>>
  pool_mode?: 'strict'
  strategy?: 'rs_momentum'
  strategy_id?: string
  plugins?: Record<string, any>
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

export interface PeriodBreakdownRow {
  label: string
  start_date: string
  end_date: string
  trading_days: number
  is_partial: boolean
  strategy_return: number
  spy_return: number
  excess_return: number
  sharpe: number | null
  max_drawdown: number
  trades: number
  win_rate: number | null
}

export interface PeriodBreakdownSummary {
  total_periods: number
  positive_return_count: number
  positive_return_pct: number
  beat_bench_count: number
  beat_bench_pct: number
  positive_sharpe_count: number
  valid_sharpe_periods: number
  best_period: string
  best_return: number
  worst_period: string
  worst_return: number
  worst_period_dd: number
}

export interface PeriodBreakdown {
  granularity: 'year' | 'quarter'
  rows: PeriodBreakdownRow[]
  summary: PeriodBreakdownSummary | null
}

export interface BacktestHistoryItem {
  task_id: string
  status: string
  created_at: string
  universe: string
  factors: string[]
  exit_mode?: 'legacy' | 'simple'
  bullet_enabled?: boolean
  top_n?: number
  total_return?: number | null
  excess_return?: number | null
  max_drawdown?: number | null
  sharpe?: number | null
  total_trades?: number | null
  bt_start?: string | null
  bt_end?: string | null
  avg_days?: number | null
}

export const runBacktest      = (params: BacktestParams) =>
  api.post('/backtest/run', params).then(r => r.data)
export const getBacktestStatus = (taskId: string) =>
  api.get(`/backtest/status/${taskId}`).then(r => r.data)
export const getBacktestResult = (taskId: string) =>
  api.get(`/backtest/result/${taskId}`).then(r => r.data)
export const getBacktestHistory = () =>
  api.get<BacktestHistoryItem[]>('/backtest/history').then(r => r.data)
export const deleteBacktestHistoryItem = (taskId: string) =>
  api.delete(`/backtest/history/${taskId}`).then(r => r.data)
export const clearBacktestHistory = () =>
  api.delete('/backtest/history').then(r => r.data)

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

// ── 系统配置 ──────────────────────────────────────────────

export const getConfig    = () => api.get('/config').then(r => r.data)
export const updateConfig = (params: { key: string; value: string }[]) =>
  api.put('/config', { params }).then(r => r.data)
export const reloadConfig = () => api.post('/config/reload').then(r => r.data)

// ── 任务调度 ──────────────────────────────────────────────

export interface SchedulerDataStatus {
  us: DataFreshness | null
  cn: {
    boards: Record<CNBoardKey, CNFreshness>
    needs_sync: boolean
    max_lag_trading_days: number
    total_behind: number
    total_missing: number
    total_unfillable?: number
    total_long_stale: number
  } | null
  running_data_tasks: Record<string, number>
}

export const getSchedulerTasks  = (market?: LabMarket) =>
  api.get('/scheduler/tasks', { params: market ? { market } : {} }).then(r => r.data)
export const upsertSchedulerTask = (body: object) =>
  api.post('/scheduler/tasks', body).then(r => r.data)
export const deleteSchedulerTask = (taskId: string) =>
  api.delete(`/scheduler/tasks/${taskId}`).then(r => r.data)
export const runTaskNow         = (taskId: string) =>
  api.post(`/scheduler/tasks/${taskId}/run-now`).then(r => r.data)
export const cancelSchedulerTask = (taskId: string) =>
  api.post(`/scheduler/tasks/${taskId}/cancel`).then(r => r.data)
export const getSchedulerDataStatus = (market?: LabMarket) =>
  api.get<SchedulerDataStatus>('/scheduler/data-status', { params: market ? { market } : {} }).then(r => r.data)
export const getTaskRuns        = (taskId?: string, limit = 50, market?: LabMarket) =>
  api.get('/scheduler/runs', { params: { task_id: taskId, limit, ...(market ? { market } : {}) } }).then(r => r.data)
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
export type CNStrategyKey = 'cn_rs_momentum' | 'cn_rotation' | 'cn_n_wave'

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
  n_entry_mode?: CNNEntryMode
  max_pullback_days?: number
  shrink_vol_ratio?: number
  time_stop_days?: number
  regime_enabled?: boolean
  bear_mode?: CNBearMode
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
