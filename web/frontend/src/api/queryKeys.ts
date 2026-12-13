/**
 * React Query 统一 Query Key 工厂与按域失效工具，彻底杜绝跨页 Key 冲突或失效遗漏。
 */
import type { QueryClient } from '@tanstack/react-query'
import type { LabMarket } from './client'

export const queryKeys = {
  lab: {
    all: ['lab-portfolios'] as const,
    portfolios: (market: LabMarket, includeArchived: boolean) =>
      ['lab-portfolios', market, includeArchived] as const,
    portfoliosMarket: (market: LabMarket) => ['lab-portfolios', market] as const,
    strategies: (market: LabMarket) => ['lab-strategies', market] as const,
    detailAll: ['lab-detail'] as const,
    detail: (id: number | null | undefined) => ['lab-detail', id] as const,
    equityAll: ['lab-equity'] as const,
    equity: (id: number | null | undefined) => ['lab-equity', id] as const,
    tradesAll: ['lab-trades'] as const,
    trades: (id: number | null | undefined, sleeve?: string, warmup?: string) =>
      sleeve !== undefined || warmup !== undefined
        ? (['lab-trades', id, sleeve, warmup] as const)
        : (['lab-trades', id] as const),
    playbookAll: ['lab-playbook'] as const,
    playbook: (id: number | null | undefined) => ['lab-playbook', id] as const,
    earningsAlerts: (symbolsKey: string) => ['lab-earnings-alerts', symbolsKey] as const,
  },
  scheduler: {
    tasks: (market: LabMarket) => ['scheduler-tasks', market] as const,
    runs: (market: LabMarket, taskFilter?: string) =>
      taskFilter !== undefined
        ? (['task-runs', market, taskFilter] as const)
        : (['task-runs', market] as const),
    dataStatus: (market: LabMarket) => ['scheduler-data-status', market] as const,
  },
  risk: {
    dashboard: ['risk-dashboard'] as const,
    thermometer: ['risk-thermometer'] as const,
    leverage: ['leverage-dashboard'] as const,
  },
  factors: {
    scanAll: ['factors-scan'] as const,
    freshnessAll: ['data-freshness'] as const,
    registry: ['factor-registry'] as const,
    combos: ['factor-combos'] as const,
  },
  backtest: {
    usFreshnessAll: ['us-bt-freshness'] as const,
    usFreshness: (universe: string) => ['us-bt-freshness', universe] as const,
    usHistory: ['bt-history'] as const,
    usStatus: (taskId: string | null) => ['bt-status', taskId] as const,
    usResult: (taskId: string | null) => ['bt-result', taskId] as const,
  },
  cn: {
    boards: ['cn-boards'] as const,
    freshnessAll: ['cn-freshness'] as const,
    freshness: (board: string) => ['cn-freshness', board] as const,
    scanAll: ['cn-scan'] as const,
    scan: (board: string) => ['cn-scan', board] as const,
    btHistory: ['cn-bt-history'] as const,
    btStatus: (taskId: string | null) => ['cn-bt-status', taskId] as const,
    btResult: (taskId: string | null) => ['cn-bt-result', taskId] as const,
  },
  config: {
    all: ['config'] as const,
  },
  stock: {
    detail: (symbol: string, years: number, market: LabMarket) =>
      ['stock-detail', symbol, years, market] as const,
    news: (symbol: string) => ['stock-news', symbol] as const,
  },
} as const

export function invalidateLabDomain(qc: QueryClient, portfolioId?: number | null) {
  qc.invalidateQueries({ queryKey: queryKeys.lab.all })
  qc.invalidateQueries({ queryKey: queryKeys.lab.playbookAll })
  if (portfolioId != null) {
    qc.invalidateQueries({ queryKey: queryKeys.lab.detail(portfolioId) })
    qc.invalidateQueries({ queryKey: queryKeys.lab.equity(portfolioId) })
    qc.invalidateQueries({ queryKey: queryKeys.lab.trades(portfolioId) })
    qc.invalidateQueries({ queryKey: queryKeys.lab.playbook(portfolioId) })
  } else {
    qc.invalidateQueries({ queryKey: queryKeys.lab.detailAll })
    qc.invalidateQueries({ queryKey: queryKeys.lab.equityAll })
    qc.invalidateQueries({ queryKey: queryKeys.lab.tradesAll })
  }
}

export function invalidateRiskDomain(qc: QueryClient) {
  qc.invalidateQueries({ queryKey: queryKeys.risk.dashboard })
  qc.invalidateQueries({ queryKey: queryKeys.risk.thermometer })
  qc.invalidateQueries({ queryKey: queryKeys.risk.leverage })
}

export function invalidateMarketDataDomain(qc: QueryClient, market: LabMarket) {
  qc.invalidateQueries({ queryKey: queryKeys.scheduler.dataStatus(market) })
  qc.invalidateQueries({ queryKey: queryKeys.lab.playbookAll })
  if (market === 'cn') {
    qc.invalidateQueries({ queryKey: queryKeys.cn.freshnessAll })
    qc.invalidateQueries({ queryKey: queryKeys.cn.scanAll })
  } else {
    qc.invalidateQueries({ queryKey: queryKeys.factors.freshnessAll })
    qc.invalidateQueries({ queryKey: queryKeys.backtest.usFreshnessAll })
    qc.invalidateQueries({ queryKey: queryKeys.factors.scanAll })
  }
}
