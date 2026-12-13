import { BrowserRouter, Routes, Route, Navigate, useLocation, useSearchParams } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Layout, { readSavedWorkspace } from './components/Layout'
import { StockChartProvider } from './components/StockChartProvider'
import DailyPlaybook from './pages/DailyPlaybook'
import StrategyLab from './pages/StrategyLab'
import MarketScan from './pages/MarketScan'
import BacktestHub from './pages/BacktestHub'
import Scheduler from './pages/Scheduler'
import Config from './pages/Config'
import RiskMonitor from './pages/RiskMonitor'
import CNBacktest from './pages/CNBacktest'
import CNScanner from './pages/CNScanner'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 30_000 },
  },
})

function RootRedirect() {
  const [params] = useSearchParams()
  const qMarket = params.get('market')
  if (qMarket === 'cn') return <Navigate to="/cn" replace />
  if (qMarket === 'us') return <Navigate to="/us" replace />
  const saved = readSavedWorkspace()
  return <Navigate to={saved === 'cn' ? '/cn' : '/us'} replace />
}

function CNWorkspaceIndex() {
  const [params] = useSearchParams()
  const tab = params.get('tab')
  if (tab === 'backtest') return <Navigate to="/cn/backtest" replace />
  if (tab === 'scanner') return <Navigate to="/cn/scanner" replace />
  return <DailyPlaybook key="playbook-cn" market="cn" />
}

function LegacyPreserveSearchRedirect({ to }: { to: string }) {
  const location = useLocation()
  return <Navigate to={`${to}${location.search}`} replace />
}

function LegacySchedulerRedirect() {
  const saved = readSavedWorkspace()
  return <Navigate to={saved === 'cn' ? '/cn/scheduler' : '/us/scheduler'} replace />
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <StockChartProvider>
        <BrowserRouter>
          <Routes>
            <Route element={<Layout />}>
              <Route index element={<RootRedirect />} />

              {/* 🇺🇸 美股工作区（独立路由前缀 /us/*） */}
              <Route path="us">
                <Route index element={<DailyPlaybook key="playbook-us" market="us" />} />
                <Route path="paper" element={<StrategyLab key="lab-us" market="us" />} />
                <Route path="backtest" element={<BacktestHub />} />
                <Route path="scanner" element={<MarketScan />} />
                <Route path="risk" element={<RiskMonitor />} />
                <Route path="scheduler" element={<Scheduler key="sched-us" market="us" />} />
                <Route path="config" element={<Config />} />
                <Route path="*" element={<Navigate to="/us" replace />} />
              </Route>

              {/* 🇨🇳 A股工作区（独立路由前缀 /cn/*） */}
              <Route path="cn">
                <Route index element={<CNWorkspaceIndex />} />
                <Route path="paper" element={<StrategyLab key="lab-cn" market="cn" />} />
                <Route path="backtest" element={<CNBacktest />} />
                <Route path="scanner" element={<CNScanner />} />
                <Route path="scheduler" element={<Scheduler key="sched-cn" market="cn" />} />
                <Route path="*" element={<Navigate to="/cn" replace />} />
              </Route>

              {/* 旧路由无缝兼容重定向 */}
              <Route path="scanner" element={<Navigate to="/us/scanner" replace />} />
              <Route path="backtest" element={<LegacyPreserveSearchRedirect to="/us/backtest" />} />
              <Route path="single-bt" element={<Navigate to="/us/backtest?tab=single" replace />} />
              <Route path="comparison" element={<Navigate to="/us/backtest?tab=compare" replace />} />
              <Route path="risk" element={<LegacyPreserveSearchRedirect to="/us/risk" />} />
              <Route path="leverage" element={<Navigate to="/us/risk?tab=leverage" replace />} />
              <Route path="scheduler" element={<LegacySchedulerRedirect />} />
              <Route path="config" element={<Navigate to="/us/config" replace />} />
              <Route path="*" element={<RootRedirect />} />
            </Route>
          </Routes>
        </BrowserRouter>
      </StockChartProvider>
    </QueryClientProvider>
  )
}
