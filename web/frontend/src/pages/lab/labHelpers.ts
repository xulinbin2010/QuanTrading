import type { CNBearMode, LabMarket, LabStatus, LabTrade } from '../../api/client'

export function statusMeta(status: LabStatus): { label: string; cls: string } {
  switch (status) {
    case 'running':
      return {
        label: '运行中',
        cls: 'bg-emerald-900/40 text-emerald-300 border-emerald-800/70',
      }
    case 'paused':
      return {
        label: '已暂停',
        cls: 'bg-amber-900/40 text-amber-300 border-amber-800/70',
      }
    case 'archived':
      return {
        label: '已归档',
        cls: 'bg-slate-700/60 text-slate-400 border-slate-600',
      }
  }
}

export function pluginBadges(card: { market: LabMarket; plugins?: Record<string, any> }) {
  const out: { label: string; cls: string; tip: string }[] = []
  const plugins = card.plugins || {}
  if (card.market === 'us' && plugins.panic_bullet?.enabled) {
    const pct = Math.round(Number(plugins.panic_bullet?.reserve_pct ?? 0.1) * 100)
    out.push({
      label: `恐慌子弹 ${pct}%`,
      cls: 'bg-purple-900/40 text-purple-300 border-purple-800/70',
      tip: `独立保留 ${pct}% 恐慌备用仓（VIX ≥ 35 且 SPY 252日回撤 ≤ -15% 时分3批抄底 SPY）`,
    })
  }
  if (card.market === 'cn') {
    const mode = plugins.cn_regime?.bear_mode as CNBearMode | undefined
    if (mode === 'guarded_bear') {
      out.push({
        label: '受控轻仓',
        cls: 'bg-emerald-900/40 text-emerald-300 border-emerald-800/70',
        tip: '非急跌熔断的慢跌 BEAR 期允许 1 槽 Top 10% 龙头，一旦触发 20 日急跌熔断则强制 0 新仓避险',
      })
    } else if (mode === 'light_bear') {
      out.push({
        label: '弱市轻仓',
        cls: 'bg-sky-900/40 text-sky-300 border-sky-800/70',
        tip: '大盘 BEAR 期保留 1 个轻仓槽位，仅允许 Top 5% RS 龙头严格止损试探',
      })
    } else if (mode === 'off') {
      out.push({
        label: '无风控',
        cls: 'bg-amber-900/40 text-amber-300 border-amber-800/70',
        tip: '关闭板块大盘温度限制，全天候按常规槽位运行',
      })
    } else if (mode === 'strict_zero') {
      out.push({
        label: '严格0仓',
        cls: 'bg-slate-700/60 text-slate-300 border-slate-600',
        tip: '大盘 BEAR 期严禁开新仓并清仓防守（0 槽位）',
      })
    }
  }
  return out
}

export function exportTradesCsv(portfolioName: string, trades: LabTrade[]) {
  const headers = ['日期', '市场阶段', '账户层', '代码', '名称', '方向', '股数', '成交价', '佣金', '盈亏', '收益率', '原因']
  const rows = trades.map(t => [
    t.trade_date,
    t.is_warmup ? '历史预热' : '实盘阶段',
    t.sleeve === 'bullet' ? '恐慌子弹' : '主策略',
    t.symbol,
    t.name || '',
    t.action,
    String(t.shares),
    t.price.toFixed(4),
    t.commission.toFixed(2),
    t.pnl == null ? '' : t.pnl.toFixed(2),
    t.ret == null ? '' : `${(t.ret * 100).toFixed(2)}%`,
    (t.reason || '').replace(/"/g, '""'),
  ])
  const csv = [headers, ...rows]
    .map(r => r.map(c => `"${c}"`).join(','))
    .join('\n')
  const blob = new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${portfolioName || 'lab'}_trades.csv`
  a.click()
  URL.revokeObjectURL(url)
}

export function getLabRules(market: LabMarket): string[] {
  if (market === 'cn') {
    return [
      'A 股模拟盘仅展示人民币计价的 A 股模拟组合（主板 / 创业板 / 科创板），支持多策略/多参数对照组收益同框对比。',
      '每个模拟组合独立隔离账本、现金、持仓与冻结参数；切换或实验新策略不会影响已在运行的旧组合。',
      '严格零前瞻：每日 T-1 收盘后生成信号与风控状态，T 日开盘撮合执行，真实模拟 T+1、涨跌停、整手与税费。',
      '开始日期留空（默认下一交易日）为纯实盘推进；若选择历史日期，系统会用真实历史行情预热回放并在图表中以灰色背景区分（实盘收益率单独统计）。',
    ]
  }
  return [
    '美股模拟盘仅展示美元计价的美股模拟组合，支持多策略/多参数对照组收益同框对比。',
    '每个模拟组合独立隔离账本、现金、持仓与冻结参数；切换或实验新策略不会影响已在运行的旧组合。',
    '严格零前瞻：每日 T-1 收盘后生成信号与风控状态，T 日开盘撮合执行，不直接使用未来收盘价。',
    '开始日期留空（默认下一交易日）为纯实盘推进；若选择历史日期，系统会用真实历史行情预热回放并在图表中以灰色背景区分（实盘收益率单独统计）。',
    '美股可指定 1 个「主组合（★）」，风险监控与杠杆压力模块会自动挂载主组合的持仓相关性数据。',
  ]
}
