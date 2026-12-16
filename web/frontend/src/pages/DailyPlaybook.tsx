import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  getLabEarningsAlerts,
  getLabPortfolioPlaybook,
  getRiskDashboard,
  getSchedulerDataStatus,
  listLabPortfolios,
  stepLabPortfolio,
  type LabEarningsAlert,
  type LabMarket,
  type LabPlaybookBuy,
  type LabPlaybookHoldingRisk,
} from '../api/client'
import type { FearGreedData, FearGreedRating } from '../components/FearGreedGauge'
import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'
import SymbolLink from '../components/SymbolLink'
import { invalidateLabDomain, queryKeys } from '../api/queryKeys'
import { fmtMoney, fmtPct, fmtRawPct, fmtSignedMoney } from '../utils/format'

function getPlaybookRules(market: LabMarket): string[] {
  if (market === 'cn') {
    return [
      '「今日决策」基于本地最新已收盘 A 股行情（T 日收盘判定 → T+1 开盘执行），1:1 沿用当前模拟盘净值、可用现金与板块整手规则（主板/创业板 100 股、科创板 200 股起步）计算建议股数。',
      '「最高可追价」按昨收 × (1 + 滑点上限) 计算；次日集合竞价高开超过此价或一字涨停时应严格放弃追涨。',
      '持仓风控警戒表会高亮距止损线 ≤ 3% 的标的，建议盘前提前设好条件止损提醒，避免主观扛单。',
      '本页仅提供盘前决策依据与量化纪律辅助，不连接任何券商下单接口；点击任意代码可弹出 K 线辅助人工判定。',
    ]
  }
  return [
    '「今日决策」基于本地最新已收盘美股行情（T 日收盘判定 → T+1 开盘执行），1:1 沿用当前模拟盘净值、可用现金与 ATR 风险预算/单仓上限计算建议股数。',
    '顶部「宏观风控与恐贪摘要」直接读取本地风险快照缓存（秒开不联网），聚合综合风险灯号、三维度评分与 CNN Fear & Greed 指数，点击可跳转完整风险监控页。',
    '「最高可追价」按昨收 × (1 + 滑点上限) 计算；次日开盘跳空超过此价应严格放弃追高。',
    '美股财报预警采用异步叠加（基于 12 小时本地缓存），临近财报窗口的候选标的会直接标红提示回避，不影响模拟盘纯离线回测规则。',
    '本页仅提供盘前决策依据与量化纪律辅助，不连接任何券商下单接口；点击任意代码可弹出 K 线与分析师/公告辅助人工判定。',
  ]
}

type RiskLevel = 'low' | 'mid' | 'high' | 'unknown'

interface RiskPillarBrief {
  label: string
  available: boolean
  score: number | null
  level: RiskLevel
  detail: string
}

interface RiskDashboardBrief {
  overall: { level: RiskLevel; label: string; method?: string }
  pillars: Record<'market' | 'portfolio' | 'leverage', RiskPillarBrief>
  reasons: string[]
  data_quality?: {
    thermometer_updated_at?: string
    leverage_generated_at?: string
    leverage_is_stale?: boolean
  }
  fear_greed?: FearGreedData
}

function riskLevelStyle(level?: RiskLevel) {
  if (level === 'high') {
    return {
      band: 'border-red-700/70 bg-red-950/30',
      badge: 'bg-red-900/50 text-red-300 border-red-700/80',
      text: 'text-red-300',
      dot: 'bg-red-500',
      label: '高风险',
    }
  }
  if (level === 'mid') {
    return {
      band: 'border-amber-700/70 bg-amber-950/20',
      badge: 'bg-amber-900/40 text-amber-300 border-amber-700/80',
      text: 'text-amber-300',
      dot: 'bg-amber-500',
      label: '警惕',
    }
  }
  if (level === 'low') {
    return {
      band: 'border-emerald-700/60 bg-emerald-950/20',
      badge: 'bg-emerald-900/40 text-emerald-300 border-emerald-700/70',
      text: 'text-emerald-300',
      dot: 'bg-emerald-500',
      label: '低风险',
    }
  }
  return {
    band: 'border-slate-700 bg-slate-800/80',
    badge: 'bg-slate-700/70 text-slate-300 border-slate-600',
    text: 'text-slate-400',
    dot: 'bg-slate-500',
    label: '数据不足',
  }
}

function fearGreedStyle(score?: number, rating?: FearGreedRating) {
  const key = rating ?? (
    score == null ? 'neutral'
      : score < 25 ? 'extreme fear'
      : score < 45 ? 'fear'
      : score <= 55 ? 'neutral'
      : score <= 75 ? 'greed'
      : 'extreme greed'
  )
  if (key === 'extreme fear') {
    return {
      label: '极度恐惧',
      text: 'text-red-400',
      badge: 'bg-red-900/40 text-red-300 border-red-700/70',
    }
  }
  if (key === 'fear') {
    return {
      label: '恐惧',
      text: 'text-orange-400',
      badge: 'bg-orange-900/40 text-orange-300 border-orange-700/70',
    }
  }
  if (key === 'neutral') {
    return {
      label: '中性',
      text: 'text-amber-400',
      badge: 'bg-amber-900/40 text-amber-300 border-amber-700/70',
    }
  }
  if (key === 'greed') {
    return {
      label: '贪婪',
      text: 'text-green-400',
      badge: 'bg-green-900/40 text-green-300 border-green-700/70',
    }
  }
  return {
    label: '极度贪婪',
    text: 'text-emerald-400',
    badge: 'bg-emerald-900/40 text-emerald-300 border-emerald-700/70',
  }
}

function USMacroRiskStrip({
  data,
  isLoading,
  isError,
}: {
  data?: RiskDashboardBrief
  isLoading: boolean
  isError: boolean
}) {
  if (isLoading && !data) {
    return (
      <div className="h-16 rounded-xl bg-slate-800/70 border border-slate-700/80 animate-pulse" />
    )
  }

  if (isError || !data) {
    return (
      <div className="rounded-xl border border-slate-700 bg-slate-800/80 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
        <span>🛡️ 美股宏观风控与 Fear &amp; Greed 缓存暂未就绪，可前往任务调度预热风险快照。</span>
        <div className="flex items-center gap-3">
          <Link to="/us/scheduler" className="text-amber-300 hover:underline">前往预热 →</Link>
          <Link to="/us/risk" className="text-blue-400 hover:underline">风险监控 →</Link>
        </div>
      </div>
    )
  }

  const overallStyle = riskLevelStyle(data.overall?.level)
  const fg = data.fear_greed
  const fgAvailable = Boolean(fg?.available && typeof fg.score === 'number')
  const fgScore = fgAvailable ? Math.max(0, Math.min(100, Number(fg!.score))) : null
  const fgStyle = fearGreedStyle(fgScore ?? undefined, fg?.rating)
  const fgDelta =
    fgScore != null && fg?.previous_close != null
      ? Number((fgScore - fg.previous_close).toFixed(1))
      : null

  const pillarOrder: Array<keyof RiskDashboardBrief['pillars']> = ['market', 'portfolio', 'leverage']
  const overallTipBody = [
    data.overall?.method || '任一维度高风险，或至少两维度同时警惕，即升级为高风险。',
    ...(data.reasons?.length ? ['', ...data.reasons.map(r => `· ${r}`)] : []),
  ].join('\n')

  const fgTipBody = fgAvailable
    ? [
        `CNN Fear & Greed Index：${fgScore!.toFixed(1)}（${fg?.label || fgStyle.label}）`,
        fg?.previous_close != null ? `前收：${fg.previous_close.toFixed(1)}` : null,
        fg?.previous_1_week != null ? `1 周前：${fg.previous_1_week.toFixed(1)}` : null,
        fg?.previous_1_month != null ? `1 月前：${fg.previous_1_month.toFixed(1)}` : null,
        fg?.updated_at ? `缓存时间：${fg.updated_at}` : null,
      ].filter(Boolean).join('\n')
    : (fg?.error || 'Fear & Greed 缓存暂不可用，请前往任务调度运行风险快照预热。')

  return (
    <div className="rounded-xl border border-slate-700 bg-slate-800 px-4 py-3 flex flex-wrap items-center justify-between gap-4">
      {/* 左：综合风险灯号 + 三维度胶囊 */}
      <div className="flex flex-wrap items-center gap-3 min-w-0">
        <HoverTip title="美股综合风险灯号" body={overallTipBody}>
          <div className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border cursor-help ${overallStyle.band}`}>
            <span className="text-xs text-slate-400">🛡️ 综合风控</span>
            <span className={`w-2 h-2 rounded-full shrink-0 ${overallStyle.dot}`} />
            <span className={`text-sm font-semibold ${overallStyle.text}`}>
              {data.overall?.label || overallStyle.label}
            </span>
            <TipHintIcon />
          </div>
        </HoverTip>

        <div className="flex flex-wrap items-center gap-1.5">
          {pillarOrder.map(key => {
            const p = data.pillars?.[key]
            if (!p) return null
            const st = riskLevelStyle(p.level)
            return (
              <HoverTip key={key} title={`${p.label}（${st.label}）`} body={p.detail || '暂无详细说明'}>
                <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-slate-700 bg-slate-900/50 text-xs cursor-help">
                  <span className={`w-1.5 h-1.5 rounded-full ${st.dot}`} />
                  <span className="text-slate-400">{p.label}</span>
                  <span className={`font-mono font-semibold ${st.text}`}>
                    {p.score == null ? '—' : p.score.toFixed(0)}
                  </span>
                </span>
              </HoverTip>
            )
          })}
        </div>
      </div>

      {/* 右：Fear & Greed 紧凑读数与刻度条 + 跳转入口 */}
      <div className="flex flex-wrap items-center justify-between gap-3 w-full lg:w-auto lg:ml-auto pt-2 lg:pt-0 border-t border-slate-700/60 lg:border-t-0">
        <HoverTip title="CNN Fear & Greed Index" body={fgTipBody}>
          <div className="flex items-center gap-3 cursor-help">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-1.5 text-xs">
                <span className="text-slate-400 font-medium">Fear &amp; Greed</span>
                <TipHintIcon />
                {fgAvailable ? (
                  <>
                    <span className={`font-mono text-sm font-bold ${fgStyle.text}`}>
                      {fgScore!.toFixed(1)}
                    </span>
                    <span className={`px-1.5 py-0.5 rounded border text-[11px] font-medium ${fgStyle.badge}`}>
                      {fg?.label || fgStyle.label}
                    </span>
                    {fgDelta !== null && fgDelta !== 0 && (
                      <span className={`font-mono text-[11px] ${fgDelta > 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                        {fgDelta > 0 ? `+${fgDelta.toFixed(1)}` : fgDelta.toFixed(1)}
                      </span>
                    )}
                  </>
                ) : (
                  <span className="text-slate-500">暂无缓存</span>
                )}
              </div>

              {/* 5 段迷你恐贪刻度条（0-25-45-55-75-100） */}
              {fgAvailable && fgScore != null && (
                <div className="relative w-40 sm:w-44 h-1.5 rounded-full overflow-visible flex bg-slate-700/80">
                  <div className="h-full rounded-l-full" style={{ width: '25%', backgroundColor: '#ef4444' }} />
                  <div className="h-full" style={{ width: '20%', backgroundColor: '#f97316' }} />
                  <div className="h-full" style={{ width: '10%', backgroundColor: '#eab308' }} />
                  <div className="h-full" style={{ width: '20%', backgroundColor: '#22c55e' }} />
                  <div className="h-full rounded-r-full" style={{ width: '25%', backgroundColor: '#10b981' }} />
                  <span
                    aria-hidden="true"
                    className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-3 h-3 rounded-full bg-slate-900 border-2 border-slate-100 shadow"
                    style={{ left: `${fgScore}%` }}
                  />
                </div>
              )}
            </div>
          </div>
        </HoverTip>

        <Link
          to="/us/risk"
          className="px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-600 text-slate-300 hover:text-white hover:border-blue-500 hover:bg-slate-700/70 transition-colors shrink-0"
        >
          风控详情 →
        </Link>
      </div>
    </div>
  )
}

function regimeStyle(state?: string) {
  if (state === 'bull') {
    return {
      badge: 'bg-emerald-900/50 text-emerald-300 border-emerald-700/70',
      dot: 'bg-emerald-400',
      label: '强市进攻',
    }
  }
  if (state === 'bear') {
    return {
      badge: 'bg-red-900/50 text-red-300 border-red-700/70',
      dot: 'bg-red-400',
      label: '弱市防守',
    }
  }
  return {
    badge: 'bg-amber-900/40 text-amber-300 border-amber-700/70',
    dot: 'bg-amber-400',
    label: '震荡谨慎',
  }
}

function stopAlertBadge(h: LabPlaybookHoldingRisk) {
  if (h.alert_level === 'triggered') {
    return {
      cls: 'bg-red-900/50 text-red-300 border-red-700/80',
      text: '已触发卖出',
    }
  }
  if (h.alert_level === 'danger') {
    const d = h.stop_distance_pct != null ? `${(h.stop_distance_pct * 100).toFixed(1)}%` : ''
    return {
      cls: 'bg-amber-900/50 text-amber-300 border-amber-700/80',
      text: `⚠️ 逼近止损 ${d}`,
    }
  }
  if (h.alert_level === 'caution') {
    const d = h.stop_distance_pct != null ? `${(h.stop_distance_pct * 100).toFixed(1)}%` : ''
    return {
      cls: 'bg-yellow-900/40 text-yellow-300 border-yellow-700/70',
      text: `留意 ${d}`,
    }
  }
  const d = h.stop_distance_pct != null ? `+${(h.stop_distance_pct * 100).toFixed(1)}%` : '安全'
  return {
    cls: 'bg-emerald-900/40 text-emerald-300 border-emerald-800/70',
    text: `安全 ${d}`,
  }
}

function BuyOrderCard({
  buy,
  market,
  earnings,
}: {
  buy: LabPlaybookBuy
  market: LabMarket
  earnings?: LabEarningsAlert
}) {
  const isBullet = buy.sleeve === 'bullet'
  const isEarningsBlocked = market === 'us' && Boolean(earnings?.blocked)

  return (
    <div
      className={`bg-slate-800 rounded-xl border p-4 space-y-3 transition-colors ${
        isEarningsBlocked
          ? 'border-red-700/80'
          : buy.priority === 'primary'
            ? 'border-slate-700'
            : 'border-slate-700/70 opacity-90'
      }`}
    >
      {/* 财报红牌避雷条（美股异步叠加） */}
      {isEarningsBlocked && earnings && (
        <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-red-950/50 border border-red-800 text-red-300 text-xs font-medium">
          <span>🔴 财报回避窗口：{earnings.block_reason}</span>
          <span className="shrink-0 px-1.5 py-0.5 rounded bg-red-900/60 border border-red-700 text-[10px]">
            建议回避
          </span>
        </div>
      )}

      {/* 顶部标识行 */}
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span
            className={`px-2 py-0.5 rounded text-[11px] font-mono font-semibold border ${
              isBullet
                ? 'bg-purple-900/40 text-purple-300 border-purple-700/70'
                : buy.priority === 'primary'
                  ? 'bg-blue-900/40 text-blue-300 border-blue-700/70'
                  : 'bg-slate-700/70 text-slate-300 border-slate-600'
            }`}
          >
            {isBullet ? '恐慌子弹' : buy.priority === 'primary' ? `#${buy.rank} 优先` : `#${buy.rank} 备选`}
          </span>
          <SymbolLink symbol={buy.symbol} className="text-base font-mono font-bold" />
          {buy.name && buy.name !== buy.symbol && (
            <span className="text-sm text-slate-300 truncate max-w-[160px]">{buy.name}</span>
          )}
          {buy.sector && buy.sector !== 'Unknown' && (
            <span className="px-2 py-0.5 rounded text-[11px] bg-slate-700/60 border border-slate-600 text-slate-300">
              {buy.sector}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2 text-xs font-mono">
          {buy.rs_score != null && (
            <span className="px-2 py-0.5 rounded bg-emerald-900/40 border border-emerald-800/70 text-emerald-300">
              {buy.score_label} {buy.score_label.includes('轮动') ? buy.rs_score.toFixed(2) : fmtPct(buy.rs_score, 1)}
            </span>
          )}
          {buy.vol_ratio != null && buy.vol_ratio > 0 && (
            <span className="text-slate-400">量比 {buy.vol_ratio.toFixed(1)}x</span>
          )}
        </div>
      </div>

      {/* 4 项核心下单参数 */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
        <div className="rounded-lg bg-slate-900/60 border border-slate-700/80 p-2.5">
          <div className="text-[11px] text-slate-400">建议买入（1:1模拟盘）</div>
          <div className="text-sm font-mono font-bold text-white mt-0.5">
            {buy.suggested_shares > 0 ? `${buy.suggested_shares.toLocaleString()} 股` : '现金不足'}
          </div>
          <div className="text-[11px] text-slate-400 font-mono mt-0.5">
            {buy.suggested_shares > 0
              ? `${fmtMoney(buy.estimated_amount, market)} · ${fmtRawPct(buy.estimated_weight)}`
              : market === 'cn'
                ? `起步 ${buy.min_buy_shares} 股`
                : '需先释放资金'}
          </div>
        </div>

        <div className="rounded-lg bg-slate-900/60 border border-slate-700/80 p-2.5">
          <HoverTip
            title="最高可追买入价（滑点上限）"
            body="按昨收价 × (1 + 策略最大滑点) 测算。若次日集合竞价或开盘价高于此价，说明跳空过多、盈亏比恶化，应严格放弃追高。"
          >
            <div className="inline-flex items-center text-[11px] text-slate-400 cursor-help">
              最高可追价
              <TipHintIcon />
            </div>
          </HoverTip>
          <div className="text-sm font-mono font-bold text-blue-400 mt-0.5">
            {buy.max_chase_price != null ? buy.max_chase_price.toFixed(2) : '不限价'}
          </div>
          <div className="text-[11px] text-slate-400 font-mono mt-0.5">
            昨收 {buy.ref_price.toFixed(2)}
            {buy.max_entry_slippage != null ? ` (+${(buy.max_entry_slippage * 100).toFixed(1)}%)` : ''}
          </div>
        </div>

        <div className="rounded-lg bg-slate-900/60 border border-slate-700/80 p-2.5">
          <div className="text-[11px] text-slate-400">预设初始止损</div>
          <div className="text-sm font-mono font-bold text-amber-300 mt-0.5">
            {buy.initial_stop_price != null ? buy.initial_stop_price.toFixed(2) : '规则退出'}
          </div>
          <div className="text-[11px] text-slate-400 font-mono mt-0.5">
            {buy.initial_stop_pct != null
              ? `${buy.initial_stop_label} ${(buy.initial_stop_pct * 100).toFixed(1)}%`
              : buy.initial_stop_label}
          </div>
        </div>

        <div className="rounded-lg bg-slate-900/60 border border-slate-700/80 p-2.5">
          <HoverTip
            title="单笔最大预估亏损"
            body="按建议买入股数 × (参考昨收 − 预设初始止损价) 计算。帮助你开仓前明确单笔最坏情况亏损额与占总净值比例。"
          >
            <div className="inline-flex items-center text-[11px] text-slate-400 cursor-help">
              单笔止损风险
              <TipHintIcon />
            </div>
          </HoverTip>
          <div className="text-sm font-mono font-bold text-red-400 mt-0.5">
            {buy.max_risk_amount != null && buy.max_risk_amount > 0
              ? fmtSignedMoney(-buy.max_risk_amount, market)
              : '—'}
          </div>
          <div className="text-[11px] text-slate-400 font-mono mt-0.5">
            {buy.max_risk_nav_pct != null && buy.max_risk_nav_pct > 0
              ? `占总净值 -${(buy.max_risk_nav_pct * 100).toFixed(2)}%`
              : '按子仓规则控制'}
          </div>
        </div>
      </div>

      {/* 人工判定辅助证据行 */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-400 pt-1 border-t border-slate-700/60">
        {buy.ema21_dist_pct != null && (
          <span>
            距 EMA21：
            <span
              className={`font-mono ${
                buy.ema21_dist_pct >= 0.12 ? 'text-amber-400 font-semibold' : 'text-slate-200'
              }`}
            >
              {fmtPct(buy.ema21_dist_pct, 1)}
            </span>
          </span>
        )}
        {buy.day_chg_pct != null && (
          <span>
            昨涨跌：
            <span className={`font-mono ${buy.day_chg_pct >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
              {fmtPct(buy.day_chg_pct, 2)}
            </span>
          </span>
        )}
        {market === 'us' && buy.max_per_sector != null && buy.sector && buy.sector !== 'Unknown' && (
          <span>
            同行业持仓：
            <span className="font-mono text-slate-200">
              {buy.sector_held_count}/{buy.max_per_sector}
            </span>
          </span>
        )}
        {market === 'us' && buy.market_cap_b != null && (
          <span>
            市值 <span className="font-mono text-slate-200">${buy.market_cap_b.toFixed(0)}B</span>
          </span>
        )}
        {market === 'us' && buy.roe != null && (
          <span>
            ROE <span className="font-mono text-slate-200">{(buy.roe * 100).toFixed(1)}%</span>
          </span>
        )}
        {market === 'us' && buy.revenue_growth != null && (
          <span>
            营收增速 <span className="font-mono text-slate-200">{fmtPct(buy.revenue_growth, 1)}</span>
          </span>
        )}
        {market === 'us' && earnings?.holding_badge && !earnings.blocked && (
          <span className="text-amber-400 font-medium">{earnings.holding_badge}</span>
        )}
      </div>

      {/* 本地风险提示标签 */}
      {buy.warnings.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {buy.warnings.map((w, i) => (
            <span
              key={i}
              className="px-2 py-0.5 rounded text-[11px] bg-amber-900/40 border border-amber-700/70 text-amber-300"
            >
              ⚠️ {w}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

export default function DailyPlaybook({ market = 'us' }: { market?: LabMarket }) {
  const qc = useQueryClient()
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [stepMsg, setStepMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)

  const marketLabel = market === 'cn' ? 'A 股' : '美股'
  const paperPath = market === 'cn' ? '/cn/paper' : '/us/paper'
  const schedulerPath = market === 'cn' ? '/cn/scheduler' : '/us/scheduler'

  // 1. 读取本市场活跃模拟组合
  const portfoliosQ = useQuery({
    queryKey: queryKeys.lab.portfolios(market, false),
    queryFn: () => listLabPortfolios(market, false),
    refetchInterval: 60_000,
  })

  const activePortfolios = useMemo(
    () => (portfoliosQ.data || []).filter(p => p.market === market && p.status !== 'archived'),
    [portfoliosQ.data, market],
  )

  useEffect(() => {
    if (!activePortfolios.length) {
      setSelectedId(null)
      return
    }
    if (selectedId == null || !activePortfolios.some(p => p.id === selectedId)) {
      const primary = activePortfolios.find(p => p.is_primary) ?? activePortfolios[0]
      setSelectedId(primary.id)
    }
  }, [activePortfolios, selectedId])

  // 2. 读取选中组合的纯本地盘前决策清单（秒开）
  const playbookQ = useQuery({
    queryKey: queryKeys.lab.playbook(selectedId),
    queryFn: () => getLabPortfolioPlaybook(selectedId!),
    enabled: selectedId != null,
    staleTime: 30_000,
  })

  // 3. 读取本市场本地行情新鲜度（仅查本市场，绝不跨市场）
  const freshnessQ = useQuery({
    queryKey: queryKeys.scheduler.dataStatus(market),
    queryFn: () => getSchedulerDataStatus(market),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  })

  // 4. 美股异步财报避雷校验（仅对持仓 + 候选买入拉取，不阻塞首屏渲染）
  const earningsSymbols = useMemo(() => {
    if (market !== 'us' || !playbookQ.data) return []
    const syms = new Set<string>()
    playbookQ.data.holdings_risk.forEach(h => {
      if (h.sleeve === 'main') syms.add(h.symbol)
    })
    playbookQ.data.buys.forEach(b => {
      if (b.sleeve === 'main') syms.add(b.symbol)
    })
    return Array.from(syms).sort()
  }, [market, playbookQ.data])

  const earningsQ = useQuery({
    queryKey: queryKeys.lab.earningsAlerts(earningsSymbols.join(',')),
    queryFn: () => getLabEarningsAlerts(earningsSymbols),
    enabled: market === 'us' && earningsSymbols.length > 0,
    staleTime: 30 * 60 * 1000,
    retry: 0,
    refetchOnWindowFocus: false,
  })

  // 5. 美股宏观风险 & Fear & Greed 摘要（读取本地预热缓存，秒开且与风险监控页共享 Query 缓存）
  const riskQ = useQuery<RiskDashboardBrief>({
    queryKey: queryKeys.risk.dashboard,
    queryFn: () => getRiskDashboard(false),
    enabled: market === 'us',
    staleTime: 10 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  })

  const stepMut = useMutation({
    mutationFn: (id: number) => stepLabPortfolio(id),
    onSuccess: (res, id) => {
      const processed = res?.step?.advanced_days ?? res?.step?.processed_days ?? 0
      setStepMsg({
        type: 'ok',
        text: processed > 0 ? `已推进 ${processed} 个交易日并刷新今日决策清单` : '已是最新闭市日，决策清单已刷新',
      })
      invalidateLabDomain(qc, id)
    },
    onError: (err: any) => {
      setStepMsg({ type: 'err', text: err?.response?.data?.detail || err?.message || '推进失败' })
    },
  })

  const pb = playbookQ.data
  const reg = pb?.regime
  const regMeta = regimeStyle(reg?.state)
  const earningsMap = earningsQ.data || {}

  const marketNeedsSync =
    market === 'us'
      ? Boolean(freshnessQ.data?.us && freshnessQ.data.us.status !== 'up_to_date')
      : Boolean(freshnessQ.data?.cn?.needs_sync)

  const actionBannerStyle =
    pb?.summary.action_level === 'act'
      ? 'border-blue-600/70 bg-blue-950/30'
      : pb?.summary.action_level === 'watch'
        ? 'border-amber-700/80 bg-amber-950/30'
        : 'border-emerald-700/60 bg-emerald-950/20'

  const actionBadge =
    pb?.summary.action_level === 'act'
      ? { cls: 'bg-blue-600 text-white', label: '有待执行指令' }
      : pb?.summary.action_level === 'watch'
        ? { cls: 'bg-amber-900/60 border border-amber-700 text-amber-300', label: '止损警戒' }
        : { cls: 'bg-emerald-900/50 border border-emerald-700 text-emerald-300', label: '今日空操作' }

  const earningsBlockedCount = useMemo(() => {
    if (market !== 'us' || !pb) return 0
    return pb.buys.filter(b => b.sleeve === 'main' && earningsMap[b.symbol]?.blocked).length
  }, [market, pb, earningsMap])

  return (
    <div className="space-y-5">
      {/* 顶部标题栏 + 组合切换 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl font-bold text-white">{marketLabel}今日决策</h1>
            <PageRuleTip title={`${marketLabel}盘前决策规则`} items={getPlaybookRules(market)} />
          </div>
          <p className="text-xs text-slate-400 mt-0.5">
            {market === 'us'
              ? '美股盘前行动台 · 1:1 模拟盘仓位算股 · 滑点上限与财报排雷辅助人工判定'
              : 'A 股盘前行动台 · 1:1 模拟盘整手算股 · T+1 / 涨跌停与止损警戒辅助人工判定'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {activePortfolios.length > 1 && (
            <select
              value={selectedId ?? ''}
              onChange={e => {
                setSelectedId(Number(e.target.value))
                setStepMsg(null)
              }}
              aria-label="切换决策组合"
              className="bg-slate-800 border border-slate-600 rounded-lg px-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-blue-500"
            >
              {activePortfolios.map(p => (
                <option key={p.id} value={p.id}>
                  {p.is_primary ? '★ ' : ''}{p.name} ({p.universe_label})
                </option>
              ))}
            </select>
          )}
          {pb?.summary.needs_step && selectedId != null && (
            <button
              type="button"
              onClick={() => stepMut.mutate(selectedId)}
              disabled={stepMut.isPending}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white transition-colors disabled:opacity-50"
            >
              {stepMut.isPending ? '推进中…' : '▶ 推进模拟盘至最新日'}
            </button>
          )}
          <Link
            to={paperPath}
            className="px-3 py-1.5 rounded-lg text-xs border border-slate-600 text-slate-300 hover:text-white hover:bg-slate-700 transition-colors"
          >
            查看完整模拟盘 →
          </Link>
        </div>
      </div>

      {/* 行情落后提醒条 */}
      {marketNeedsSync && (
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 rounded-lg bg-amber-900/30 border border-amber-700/70 text-xs text-amber-300">
          <span>
            ⚠️ 本地{marketLabel}行情尚未补齐至最新收盘日，当前决策单基于旧行情生成。建议先补齐行情后再做盘前判定。
          </span>
          <Link
            to={schedulerPath}
            className="px-2.5 py-1 rounded bg-amber-900/50 border border-amber-700 text-amber-200 hover:border-amber-500 font-medium transition-colors"
          >
            前往{marketLabel}任务调度补齐 →
          </Link>
        </div>
      )}

      {stepMsg && (
        <div
          className={`flex items-center justify-between px-4 py-2.5 rounded-lg border text-xs ${
            stepMsg.type === 'ok'
              ? 'bg-emerald-900/30 border-emerald-800 text-emerald-300'
              : 'bg-red-900/30 border-red-800 text-red-300'
          }`}
        >
          <span>{stepMsg.text}</span>
          <button onClick={() => setStepMsg(null)} className="opacity-70 hover:opacity-100 ml-3">✕</button>
        </div>
      )}

      {/* 加载 / 空状态 / 错误 */}
      {portfoliosQ.isLoading || (selectedId != null && playbookQ.isLoading) ? (
        <div className="bg-slate-800 border border-slate-700 rounded-xl p-10 text-center text-sm text-slate-400 animate-pulse">
          正在生成{marketLabel}盘前决策清单...
        </div>
      ) : activePortfolios.length === 0 ? (
        <div className="bg-slate-800 border border-slate-700 rounded-xl p-10 text-center space-y-3">
          <div className="text-base font-semibold text-white">尚未创建{marketLabel}模拟盘组合</div>
          <p className="text-xs text-slate-400">
            请先在「模拟盘」创建一个运行中的{marketLabel}组合，之后「今日决策」会自动基于该组合生成每日可执行清单。
          </p>
          <Link
            to={paperPath}
            className="inline-block px-4 py-2 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white"
          >
            前往{marketLabel}模拟盘创建组合 →
          </Link>
        </div>
      ) : playbookQ.isError || !pb ? (
        <div className="bg-red-900/30 border border-red-800 rounded-xl p-5 text-sm text-red-300 space-y-2">
          <div>生成决策清单失败：{(playbookQ.error as any)?.response?.data?.detail || (playbookQ.error as any)?.message || '本地行情可能不足'}</div>
          <Link to={schedulerPath} className="inline-block text-xs underline text-amber-300">
            前往{marketLabel}任务调度检查行情数据 →
          </Link>
        </div>
      ) : (
        <>
          {/* ① 今日行动总结论 + 大盘红绿灯横幅 */}
          <div className={`rounded-xl border p-5 space-y-4 ${actionBannerStyle}`}>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`px-2.5 py-0.5 rounded text-xs font-semibold ${actionBadge.cls}`}>
                    {actionBadge.label}
                  </span>
                  <span className="text-xs text-slate-400">
                    依据组合：<strong className="text-slate-200">{pb.portfolio.name}</strong>
                    {pb.portfolio.is_primary && <span className="ml-1 text-amber-400">★ 主组合</span>}
                    <span className="mx-1.5">·</span>
                    {pb.portfolio.strategy_name} ({pb.portfolio.universe_label})
                  </span>
                </div>
                <h2 className="text-lg font-bold text-white">{pb.summary.headline}</h2>
                <p className="text-xs text-slate-300 leading-relaxed">{pb.summary.subtext}</p>
              </div>

              <div className="text-right text-xs font-mono text-slate-400 shrink-0 space-y-0.5">
                <div>信号收盘日：<span className="text-slate-200">{pb.summary.signal_date}</span></div>
                <div>组合进度：{pb.summary.last_run_date ?? '尚未步进'}</div>
              </div>
            </div>

            {/* 4 格核心上下文指标 */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-2 border-t border-slate-700/60">
              <div className="bg-slate-800/90 border border-slate-700 rounded-lg p-3 space-y-1">
                <div className="flex items-center justify-between text-xs text-slate-400">
                  <span>大盘红绿灯</span>
                  <span className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[11px] font-medium ${regMeta.badge}`}>
                    <span className={`w-1.5 h-1.5 rounded-full ${regMeta.dot}`} />
                    {regMeta.label}
                  </span>
                </div>
                <div className="text-xs text-slate-200 font-mono">
                  {market === 'us' ? (
                    <>
                      MSS {reg?.score != null ? reg.score.toFixed(2) : '—'}
                      {reg?.vix != null ? ` · VIX ${reg.vix.toFixed(1)}` : ''}
                      {reg?.breadth_pct != null ? ` · 宽度 ${(reg.breadth_pct * 100).toFixed(0)}%` : ''}
                    </>
                  ) : (
                    <>
                      温度 {reg?.score != null ? reg.score.toFixed(2) : '—'}
                      {reg?.breadth_pct != null ? ` · 宽度 ${(reg.breadth_pct * 100).toFixed(0)}%` : ''}
                      {reg?.brake ? ' · 急跌熔断' : ''}
                    </>
                  )}
                </div>
                {reg?.block_reason && (
                  <div className="text-[11px] text-amber-300 truncate" title={reg.block_reason}>
                    {reg.block_reason}
                  </div>
                )}
              </div>

              <div className="bg-slate-800/90 border border-slate-700 rounded-lg p-3 space-y-1">
                <div className="text-xs text-slate-400">仓位槽位（当前 / 上限）</div>
                <div className="text-sm font-mono font-bold text-white">
                  已持 {pb.summary.holdings_count} 只 · 可新开{' '}
                  <span className={pb.summary.slots_available > 0 ? 'text-emerald-400' : 'text-slate-400'}>
                    {pb.summary.slots_available}
                  </span>{' '}
                  槽
                </div>
                <div className="text-[11px] text-slate-400">
                  当前大盘上限 {pb.summary.eff_max_pos} 只 · 滑点上限 +{(pb.summary.max_entry_slippage * 100).toFixed(1)}%
                </div>
              </div>

              <div className="bg-slate-800/90 border border-slate-700 rounded-lg p-3 space-y-1">
                <div className="text-xs text-slate-400">可动用资金（1:1 模拟盘）</div>
                <div className="text-sm font-mono font-bold text-white">
                  {fmtMoney(pb.summary.available_cash_for_buys, market)}
                </div>
                <div className="text-[11px] text-slate-400 font-mono">
                  现钞 {fmtMoney(pb.summary.cash_now, market)}
                  {pb.summary.estimated_sell_proceeds > 0 && ` + 卖单回笼 ${fmtMoney(pb.summary.estimated_sell_proceeds, market)}`}
                </div>
              </div>

              <div className="bg-slate-800/90 border border-slate-700 rounded-lg p-3 space-y-1">
                <div className="text-xs text-slate-400">总净值与风控提醒</div>
                <div className="text-sm font-mono font-bold text-white">
                  {fmtMoney(pb.summary.total_nav, market)}
                </div>
                <div className="text-[11px] text-slate-400">
                  {pb.summary.danger_holdings_count > 0 ? (
                    <span className="text-amber-300 font-medium">
                      ⚠️ {pb.summary.danger_holdings_count} 只持仓距止损 ≤3%
                    </span>
                  ) : (
                    <span>所有持仓距止损安全</span>
                  )}
                  {market === 'us' && earningsBlockedCount > 0 && (
                    <span className="text-red-400 font-medium ml-2">
                      · 🔴 {earningsBlockedCount} 买单临近财报
                    </span>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* ①.5 美股宏观风控 & Fear & Greed 紧凑摘要条（纯本地缓存秒开） */}
          {market === 'us' && (
            <USMacroRiskStrip
              data={riskQ.data}
              isLoading={riskQ.isLoading}
              isError={riskQ.isError}
            />
          )}

          {/* ② 计划卖出指令区（最高优先级） */}
          <section className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h3 className="text-sm font-semibold text-white">1. 计划卖出指令</h3>
                <span
                  className={`px-2 py-0.5 rounded text-xs font-mono ${
                    pb.sells.length > 0
                      ? 'bg-red-900/50 text-red-300 border border-red-700/80 font-semibold'
                      : 'bg-slate-700 text-slate-400'
                  }`}
                >
                  {pb.sells.length} 笔
                </span>
              </div>
              <span className="text-xs text-slate-400">卖出止损优先级最高，开盘优先执行以截断亏损/兑现利润</span>
            </div>

            {pb.sells.length === 0 ? (
              <div className="py-3 px-3 rounded-lg bg-slate-900/40 border border-slate-700/60 text-xs text-slate-400">
                ✓ 无触发止损或离场信号的持仓。
              </div>
            ) : (
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                {pb.sells.map(s => (
                  <div
                    key={`${s.sleeve}-${s.symbol}`}
                    className="rounded-lg bg-red-950/30 border border-red-800/70 p-3.5 flex flex-col justify-between gap-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-red-900/60 border border-red-700 text-red-300">
                          卖出 {s.shares.toLocaleString()} 股
                        </span>
                        <SymbolLink symbol={s.symbol} className="text-sm font-mono font-bold" />
                        {s.name && s.name !== s.symbol && <span className="text-xs text-slate-300">{s.name}</span>}
                        {s.deferred_from_prev && (
                          <span className="px-1.5 py-0.5 rounded text-[10px] bg-amber-900/50 border border-amber-700 text-amber-300">
                            前日顺延
                          </span>
                        )}
                      </div>
                      <span className="px-2 py-0.5 rounded text-xs bg-red-900/50 text-red-300 font-medium">
                        {s.reason}
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono text-slate-300">
                      <span>
                        成本 {s.avg_cost.toFixed(2)} → 现价 <strong className="text-white">{s.current_price.toFixed(2)}</strong>
                      </span>
                      <span className={s.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}>
                        预计盈亏 {fmtSignedMoney(s.unrealized_pnl, market)} ({fmtPct(s.return)})
                      </span>
                    </div>

                    <div className="text-[11px] text-slate-400">{s.action_note} · 建仓日 {s.entry_date}</div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* ③ 候选买入指令单 */}
          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h3 className="text-sm font-semibold text-white">2. 候选买入指令单</h3>
                <span
                  className={`px-2 py-0.5 rounded text-xs font-mono ${
                    pb.buys.length > 0
                      ? 'bg-emerald-900/50 text-emerald-300 border border-emerald-700/70 font-semibold'
                      : 'bg-slate-700 text-slate-400'
                  }`}
                >
                  {pb.buys.length} 只候选 · 可开 {pb.summary.slots_available} 槽
                </span>
              </div>
              <div className="text-xs text-slate-400">
                {market === 'us' && earningsSymbols.length > 0 && (
                  <span>
                    {earningsQ.isLoading
                      ? '正在异步校验美股财报窗口…'
                      : earningsQ.isError
                        ? '财报接口暂不可用（已降级纯离线显示）'
                        : '✓ 已校验美股财报避雷窗口'}
                  </span>
                )}
              </div>
            </div>

            {pb.buys.length === 0 ? (
              <div className="bg-slate-800 border border-slate-700 rounded-xl p-5 text-xs text-slate-400">
                {reg?.block_reason
                  ? `⛔ 当前大盘限制新开仓：${reg.block_reason}`
                  : pb.summary.slots_available <= 0
                    ? '✓ 当前仓位槽位已满，无需新开仓，耐心持有现有龙头即可。'
                    : '✓ 今日无同时满足全部严格买点条件的候选标的，现金观望。'}
              </div>
            ) : (
              <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
                {pb.buys.map(b => (
                  <BuyOrderCard
                    key={`${b.sleeve}-${b.symbol}`}
                    buy={b}
                    market={market}
                    earnings={earningsMap[b.symbol]}
                  />
                ))}
              </div>
            )}
          </section>

          {/* ④ 持仓风控警戒表 */}
          <section className="bg-slate-800 border border-slate-700 rounded-xl p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h3 className="text-sm font-semibold text-white">
                  3. 持仓风控警戒表（{pb.holdings_risk.length} 只）
                </h3>
                <span className="text-xs text-slate-400">按距止损线由近到远排序 · 距止损 ≤3% 自动预警</span>
              </div>
              <span className="text-xs text-slate-400">点击代码看 K 线与 EMA7/EMA21</span>
            </div>

            {pb.holdings_risk.length === 0 ? (
              <div className="py-5 text-center text-xs text-slate-500">当前空仓，无持仓风控敞口</div>
            ) : (
              <>
                {/* 移动端免横滑卡片列表 */}
                <div className="md:hidden space-y-2.5">
                  {pb.holdings_risk.map(h => {
                    const badge = stopAlertBadge(h)
                    const eInfo = market === 'us' ? earningsMap[h.symbol] : undefined
                    return (
                      <div
                        key={`m-${h.sleeve}-${h.symbol}`}
                        className={`rounded-lg border p-3 space-y-2 ${
                          h.alert_level === 'triggered'
                            ? 'border-red-700/80 bg-red-950/20'
                            : h.alert_level === 'danger'
                              ? 'border-amber-700/80 bg-amber-950/20'
                              : 'border-slate-700/80 bg-slate-900/40'
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <SymbolLink symbol={h.symbol} className="text-sm font-mono font-bold" />
                              {h.name && h.name !== h.symbol && (
                                <span className="text-xs text-slate-300 truncate max-w-[120px]">{h.name}</span>
                              )}
                              {h.sleeve === 'bullet' && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-purple-900/40 text-purple-300 border border-purple-800/70">
                                  恐慌子弹
                                </span>
                              )}
                              {eInfo?.holding_badge && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-amber-900/40 text-amber-300 border border-amber-700/70">
                                  {eInfo.holding_badge}
                                </span>
                              )}
                            </div>
                            <div className="text-[11px] text-slate-400 mt-0.5">
                              {h.shares.toLocaleString()} 股 · 仓位 {fmtRawPct(h.weight)} · 建仓 {h.entry_date}
                            </div>
                          </div>
                          <span className={`shrink-0 px-2 py-0.5 rounded border font-mono text-[11px] font-medium ${badge.cls}`}>
                            {badge.text}
                          </span>
                        </div>

                        <div className="grid grid-cols-3 gap-2 pt-2 border-t border-slate-700/60 text-xs font-mono">
                          <div>
                            <div className="text-[10px] text-slate-400 font-sans">现价 / 成本</div>
                            <div className="text-white font-semibold">{h.current_price.toFixed(2)}</div>
                            <div className="text-[11px] text-slate-400">{h.avg_cost.toFixed(2)}</div>
                          </div>
                          <div>
                            <div className="text-[10px] text-slate-400 font-sans">浮盈</div>
                            <div className={h.unrealized_pnl >= 0 ? 'text-emerald-400 font-semibold' : 'text-red-400 font-semibold'}>
                              {fmtPct(h.return)}
                            </div>
                            <div className={`text-[11px] ${h.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                              {fmtSignedMoney(h.unrealized_pnl, market)}
                            </div>
                          </div>
                          <div className="text-right">
                            <div className="text-[10px] text-slate-400 font-sans">止损 / EMA21</div>
                            <div className="text-amber-300 font-semibold">
                              {h.stop_price != null ? h.stop_price.toFixed(2) : '—'}
                            </div>
                            <div className="text-[11px] text-slate-400">
                              {h.ema21_dist_pct != null ? `EMA ${fmtPct(h.ema21_dist_pct, 1)}` : '—'}
                            </div>
                          </div>
                        </div>
                      </div>
                    )
                  })}
                </div>

                {/* 桌面端完整表格 */}
                <div className="hidden md:block overflow-x-auto">
                <table className="w-full text-xs text-left border-collapse">
                  <thead>
                    <tr className="border-b border-slate-700 text-slate-400">
                      <th className="py-2 px-2">代码 / 名称</th>
                      <th className="py-2 px-2 text-right">股数</th>
                      <th className="py-2 px-2 text-right">成本 / 现价</th>
                      <th className="py-2 px-2 text-right">浮盈 (%)</th>
                      <th className="py-2 px-2 text-right">仓位</th>
                      <th className="py-2 px-2 text-right">止损参考价</th>
                      <th className="py-2 px-2 text-right">距止损安全距离</th>
                      <th className="py-2 px-2 text-right">距 EMA21</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pb.holdings_risk.map(h => {
                      const badge = stopAlertBadge(h)
                      const eInfo = market === 'us' ? earningsMap[h.symbol] : undefined
                      return (
                        <tr
                          key={`${h.sleeve}-${h.symbol}`}
                          className={`border-b border-slate-700/60 ${
                            h.alert_level === 'danger' ? 'bg-amber-950/20' : h.alert_level === 'triggered' ? 'bg-red-950/20' : ''
                          }`}
                        >
                          <td className="py-2.5 px-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <SymbolLink symbol={h.symbol} className="font-mono font-semibold" />
                              {h.name && h.name !== h.symbol && (
                                <span className="text-slate-300 truncate max-w-[110px]">{h.name}</span>
                              )}
                              {h.sleeve === 'bullet' && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-purple-900/40 text-purple-300 border border-purple-800/70">
                                  恐慌子弹
                                </span>
                              )}
                              {eInfo?.holding_badge && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-amber-900/40 text-amber-300 border border-amber-700/70">
                                  {eInfo.holding_badge}
                                </span>
                              )}
                            </div>
                            <div className="text-[10px] text-slate-400 mt-0.5">
                              建仓 {h.entry_date}
                              {h.sector && h.sector !== 'Unknown' ? ` · ${h.sector}` : ''}
                            </div>
                          </td>
                          <td className="py-2.5 px-2 text-right font-mono text-slate-200">
                            {h.shares.toLocaleString()}
                          </td>
                          <td className="py-2.5 px-2 text-right font-mono">
                            <div className="text-slate-400">{h.avg_cost.toFixed(2)}</div>
                            <div className="text-white font-medium">{h.current_price.toFixed(2)}</div>
                          </td>
                          <td
                            className={`py-2.5 px-2 text-right font-mono ${
                              h.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-red-400'
                            }`}
                          >
                            <div>{fmtSignedMoney(h.unrealized_pnl, market)}</div>
                            <div>{fmtPct(h.return)}</div>
                          </td>
                          <td className="py-2.5 px-2 text-right font-mono text-slate-300">
                            {fmtRawPct(h.weight)}
                          </td>
                          <td className="py-2.5 px-2 text-right font-mono">
                            <div className="text-amber-300 font-medium">
                              {h.stop_price != null ? h.stop_price.toFixed(2) : '—'}
                            </div>
                            <div className="text-[10px] text-slate-400">{h.stop_label}</div>
                          </td>
                          <td className="py-2.5 px-2 text-right">
                            <span className={`inline-block px-2 py-0.5 rounded border font-mono text-[11px] font-medium ${badge.cls}`}>
                              {badge.text}
                            </span>
                          </td>
                          <td className="py-2.5 px-2 text-right font-mono text-slate-300">
                            {h.ema21_dist_pct != null ? fmtPct(h.ema21_dist_pct, 1) : '—'}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
              </>
            )}
          </section>
        </>
      )}
    </div>
  )
}
