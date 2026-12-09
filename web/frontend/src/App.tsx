import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Layout from './components/Layout'
import { StockChartProvider } from './components/StockChartProvider'
import Portfolio from './pages/Portfolio'
import MarketScan from './pages/MarketScan'
import BacktestHub from './pages/BacktestHub'
import Scheduler from './pages/Scheduler'
import Config from './pages/Config'
import RiskMonitor from './pages/RiskMonitor'
import CNQuantHub from './pages/CNQuantHub'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 30_000 },
  },
})

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <StockChartProvider>
        <BrowserRouter>
          <Routes>
            <Route element={<Layout />}>
              <Route index element={<Portfolio />} />
              <Route path="scanner"    element={<MarketScan />} />
              <Route path="cn"         element={<CNQuantHub />} />
              <Route path="backtest"   element={<BacktestHub />} />
              {/* 旧路由兼容重定向 */}
              <Route path="single-bt"  element={<Navigate to="/backtest?tab=single" replace />} />
              <Route path="comparison" element={<Navigate to="/backtest?tab=compare" replace />} />
              <Route path="risk"       element={<RiskMonitor />} />
              <Route path="leverage"   element={<Navigate to="/risk?tab=leverage" replace />} />
              <Route path="scheduler"  element={<Scheduler />} />
              <Route path="config"     element={<Config />} />
              <Route path="*"          element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
        </BrowserRouter>
      </StockChartProvider>
    </QueryClientProvider>
  )
}
