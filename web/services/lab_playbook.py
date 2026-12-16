"""盘前决策清单（Daily Playbook）与美股财报避雷计算模块（由 lab_svc 编排调用）。"""
from __future__ import annotations

from typing import Any

import pandas as pd

from core.cn_market import get_board_config
from core.universe import US_CORE_UNIVERSE_LABEL
from core.engine import DailyPortfolioEngine, MarketContext, PortfolioState
from strategies.registry import get_strategy


def latest_ema21_and_day_chg(
    df: pd.DataFrame | None,
    latest_dt: pd.Timestamp,
) -> tuple[float | None, float | None, float | None]:
    """返回 (ema21, ema21_dist_pct, day_chg_pct)。"""
    if df is None or df.empty:
        return None, None, None
    sub = df.loc[:latest_dt]
    if sub.empty:
        return None, None, None
    close_s = sub['close'].astype(float)
    cur_c = float(close_s.iloc[-1])
    ema21 = float(close_s.ewm(span=21, adjust=False).mean().iloc[-1]) if len(close_s) >= 2 else None
    ema21_dist = round((cur_c - ema21) / ema21, 4) if (ema21 and ema21 > 0) else None
    day_chg = None
    if len(close_s) >= 2:
        prev_c = float(close_s.iloc[-2])
        if prev_c > 0:
            day_chg = round((cur_c - prev_c) / prev_c, 4)
    return (round(ema21, 2) if ema21 is not None else None), ema21_dist, day_chg


def build_portfolio_playbook(
    p: dict[str, Any],
    state: PortfolioState,
    ctx: MarketContext,
    latest_dt: pd.Timestamp,
    bundle: Any,
    reg_dec: Any,
    regime_info: dict[str, Any],
) -> dict[str, Any]:
    """基于已加载的组合状态与市场上下文，生成「今日盘前决策清单」纯计算结果。"""
    latest_date_str = str(latest_dt.date())
    cur_reg_state = reg_dec.state
    eff_trail_pct = reg_dec.eff_trail_pct

    preview = DailyPortfolioEngine().preview_next_day(latest_dt, state, ctx, bundle)

    # 计算当前实时估值（主账户与总账户）
    pos_price_map: dict[tuple[str, str], float] = {}
    main_mv = 0.0
    bullet_mv = 0.0
    for key, pos in state.positions.items():
        df = ctx.stock_data.get(pos.symbol)
        cur_p = (
            float(df.loc[:latest_dt, 'close'].iloc[-1])
            if (df is not None and not df.loc[:latest_dt].empty)
            else float(pos.last_close or pos.avg_cost)
        )
        pos_price_map[key] = cur_p
        if pos.sleeve == 'bullet':
            bullet_mv += pos.shares * cur_p
        else:
            main_mv += pos.shares * cur_p

    main_nav = float(state.cash) + main_mv
    total_nav = main_nav + float(state.bullet.cash) + bullet_mv
    if main_nav <= 0:
        main_nav = float(p['initial_cash'])
    if total_nav <= 0:
        total_nav = float(p['initial_cash'])

    # 1. 计划卖出清单 + 估算卖出回笼现金
    sell_key_map: dict[tuple[str, str], str] = {}
    planned_sells: list[dict[str, Any]] = []
    est_main_sell_proceeds = 0.0
    for item in preview.get('sells') or []:
        sym = str(item['symbol'])
        sleeve = str(item.get('sleeve') or 'main')
        reason = str(item.get('reason') or '')
        sell_key_map[(sym, sleeve)] = reason
        pos = state.positions.get((sym, sleeve))
        if pos is None:
            continue
        cur_p = pos_price_map.get((sym, sleeve), float(pos.last_close or pos.avg_cost))
        mv = pos.shares * cur_p
        comm = bundle.rules.calc_commission(pos.shares, cur_p, is_sell=True)
        if sleeve == 'main':
            est_main_sell_proceeds += max(0.0, mv - comm)
        upnl = pos.shares * (cur_p - pos.avg_cost)
        ret = (cur_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
        planned_sells.append({
            'symbol': sym,
            'name': pos.name or ctx.names.get(sym, sym),
            'sleeve': sleeve,
            'shares': pos.shares,
            'avg_cost': round(pos.avg_cost, 4),
            'current_price': round(cur_p, 4),
            'market_value': round(mv, 2),
            'unrealized_pnl': round(upnl, 2),
            'return': round(ret, 6),
            'entry_date': pos.entry_date,
            'reason': reason,
            'deferred_from_prev': bool(pos.pending_exit_reason),
            'action_note': (
                '次日开盘卖出（若一字跌停自动顺延）' if p['market'] == 'cn'
                else '次日开盘卖出（OPG / 开盘市价）'
            ),
        })

    # 2. 持仓风控警戒表（含距止损线距离 % 与 <=3% 高亮预警）
    holdings_risk: list[dict[str, Any]] = []
    active_sector_counts: dict[str, int] = {}
    for key, pos in state.positions.items():
        cur_p = pos_price_map.get(key, float(pos.last_close or pos.avg_cost))
        mv = pos.shares * cur_p
        upnl = pos.shares * (cur_p - pos.avg_cost)
        ret = (cur_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
        if pos.sleeve == 'bullet':
            stop_price, stop_label = None, 'VIX<20 或 满120日退出'
        else:
            stop_price, stop_label = bundle.exit_plugin.estimate_position_stop(
                pos, cur_reg_state, eff_trail_pct, p['params']
            )
        is_sell = key in sell_key_map
        if pos.sleeve == 'main' and not is_sell:
            sec = pos.sector or ctx.sector_map.get(pos.symbol) or 'Unknown'
            active_sector_counts[sec] = active_sector_counts.get(sec, 0) + 1
        stop_dist_pct = round((cur_p - stop_price) / cur_p, 4) if (stop_price is not None and cur_p > 0) else None
        if is_sell:
            alert_level = 'triggered'
        elif stop_dist_pct is not None and stop_dist_pct <= 0.03:
            alert_level = 'danger'
        elif stop_dist_pct is not None and stop_dist_pct <= 0.06:
            alert_level = 'caution'
        else:
            alert_level = 'safe'
        ema21, ema21_dist, day_chg = latest_ema21_and_day_chg(ctx.stock_data.get(pos.symbol), latest_dt)
        holdings_risk.append({
            'symbol': pos.symbol,
            'name': pos.name or ctx.names.get(pos.symbol, pos.symbol),
            'sleeve': pos.sleeve,
            'shares': pos.shares,
            'avg_cost': round(pos.avg_cost, 4),
            'current_price': round(cur_p, 4),
            'market_value': round(mv, 2),
            'unrealized_pnl': round(upnl, 2),
            'return': round(ret, 6),
            'weight': round(mv / total_nav, 4) if total_nav > 0 else 0.0,
            'entry_date': pos.entry_date,
            'peak_price': round(max(pos.peak_price, cur_p), 4),
            'stop_price': stop_price,
            'stop_label': stop_label,
            'stop_distance_pct': stop_dist_pct,
            'alert_level': alert_level,
            'ema21': ema21,
            'ema21_dist_pct': ema21_dist,
            'day_chg_pct': day_chg,
            'sector': pos.sector or ctx.sector_map.get(pos.symbol),
            'industry': pos.industry or ctx.industry_map.get(pos.symbol),
            'is_planned_sell': is_sell,
            'sell_reason': sell_key_map.get(key),
        })

    alert_rank = {'triggered': 0, 'danger': 1, 'caution': 2, 'safe': 3}
    holdings_risk.sort(
        key=lambda x: (
            alert_rank.get(x['alert_level'], 9),
            x['stop_distance_pct'] if x['stop_distance_pct'] is not None else 9.9,
        )
    )

    # 3. 候选买入指令单（严格 1:1 沿用模拟盘净值、可用现金与引擎算股公式）
    available_cash_for_buys = float(state.cash) + est_main_sell_proceeds
    min_cash_reserve = main_nav * float(p['params'].get('cash_reserve_pct', 0.0))
    max_entry_slippage = float(p['params'].get('max_entry_slippage', 0.02))
    max_per_sector = int(p['params'].get('max_per_sector', 3)) if p['market'] == 'us' else None
    slots_available = int(preview.get('slots_available') or 0)
    bcfg = ctx.board_cfg or {}

    planned_buys: list[dict[str, Any]] = []
    for idx, b in enumerate(preview.get('buys') or []):
        sym = str(b['symbol'])
        sleeve = str(b.get('sleeve') or 'main')
        df = ctx.stock_data.get(sym)
        ref_price = float(b.get('close') or 0.0)
        if ref_price <= 0 and df is not None and not df.loc[:latest_dt].empty:
            ref_price = float(df.loc[:latest_dt, 'close'].iloc[-1])

        atr_s = ctx.atr_series.get(sym)
        atr_val = None
        if atr_s is not None and not atr_s.empty:
            sub_atr = atr_s.loc[:latest_dt].dropna()
            if not sub_atr.empty:
                atr_val = float(sub_atr.iloc[-1])

        if sleeve == 'bullet':
            tranches = max(1, int((p.get('plugins') or {}).get('panic_bullet', {}).get('tranches', 3)))
            budget_base = state.bullet.frozen_budget if state.bullet.frozen_budget > 0 else state.bullet.cash
            tranche_budget = min(state.bullet.cash, budget_base / tranches)
            qty, comm, _ = bundle.rules.calc_buy_order(
                open_p=ref_price,
                main_open_nav=main_nav,
                available_cash=float(state.bullet.cash),
                min_cash_reserve=0.0,
                atr_val=None,
                params=bundle.params,
                sleeve='bullet',
                target_budget=tranche_budget,
            )
            max_chase_price = None
            init_stop_price, init_stop_pct, init_stop_label = None, None, 'VIX<20 或 满120日退出'
        else:
            qty, comm, _ = bundle.rules.calc_buy_order(
                open_p=ref_price,
                main_open_nav=main_nav,
                available_cash=available_cash_for_buys,
                min_cash_reserve=min_cash_reserve,
                atr_val=atr_val,
                params=bundle.params,
                sleeve='main',
            )
            max_chase_price = round(ref_price * (1.0 + max_entry_slippage), 2) if ref_price > 0 else None
            init_stop_price, init_stop_pct, init_stop_label = bundle.exit_plugin.estimate_initial_stop(
                ref_price, atr_val, p['params']
            )

        est_amount = round(qty * ref_price, 2) if (qty > 0 and ref_price > 0) else 0.0
        est_weight = round(est_amount / total_nav, 4) if total_nav > 0 else 0.0
        max_risk_amt = (
            round(qty * max(0.0, ref_price - init_stop_price), 2)
            if (qty > 0 and init_stop_price is not None and ref_price > 0)
            else None
        )
        max_risk_nav_pct = (
            round(max_risk_amt / total_nav, 4)
            if (max_risk_amt is not None and total_nav > 0)
            else None
        )

        ema21, ema21_dist, day_chg = latest_ema21_and_day_chg(df, latest_dt)
        info = ctx.info_map.get(sym, {}) if p['market'] == 'us' else {}
        sector = b.get('sector') or info.get('sector') or ctx.sector_map.get(sym)
        sector_held_count = active_sector_counts.get(sector, 0) if (p['market'] == 'us' and sector) else 0

        warnings_list: list[str] = []
        if qty <= 0:
            warnings_list.append('可用现金不足一手/一仓')
        if ema21_dist is not None and ema21_dist >= 0.12:
            warnings_list.append(f'偏离EMA21达 +{ema21_dist * 100:.1f}%（防短期追高）')
        if p['market'] == 'us' and max_per_sector and sector and sector_held_count >= max_per_sector - 1 and sector_held_count > 0:
            warnings_list.append(f'同行业已持 {sector_held_count}/{max_per_sector} 只')
        if p['market'] == 'cn' and day_chg is not None:
            lim = float(bcfg.get('limit_pct', 0.10))
            if day_chg >= lim * 0.85:
                warnings_list.append(f'昨日大涨 +{day_chg * 100:.1f}%（临近涨停防高开追板）')

        planned_buys.append({
            'rank': idx + 1,
            'priority': 'primary' if (sleeve == 'bullet' or idx < slots_available) else 'backup',
            'symbol': sym,
            'name': b.get('name') or ctx.names.get(sym, sym),
            'sleeve': sleeve,
            'ref_price': round(ref_price, 4),
            'max_chase_price': max_chase_price,
            'max_entry_slippage': max_entry_slippage if sleeve == 'main' else None,
            'suggested_shares': int(qty),
            'estimated_amount': est_amount,
            'estimated_weight': est_weight,
            'estimated_commission': round(comm, 2),
            'initial_stop_price': init_stop_price,
            'initial_stop_pct': init_stop_pct,
            'initial_stop_label': init_stop_label,
            'max_risk_amount': max_risk_amt,
            'max_risk_nav_pct': max_risk_nav_pct,
            'score': b.get('score'),
            'rs_score': b.get('rs_score'),
            'score_label': b.get('score_label', 'RS'),
            'vol_ratio': b.get('vol_ratio'),
            'reason': b.get('reason', ''),
            'ema21': ema21,
            'ema21_dist_pct': ema21_dist,
            'day_chg_pct': day_chg,
            'sector': sector,
            'sector_held_count': sector_held_count,
            'max_per_sector': max_per_sector,
            'industry': info.get('industry'),
            'market_cap_b': info.get('market_cap_b'),
            'roe': info.get('roe'),
            'revenue_growth': info.get('revenue_growth'),
            'debt_to_equity': info.get('debt_to_equity'),
            'min_buy_shares': bcfg.get('min_buy_shares') if p['market'] == 'cn' else 1,
            'limit_pct': bcfg.get('limit_pct') if p['market'] == 'cn' else None,
            'warnings': warnings_list,
        })

    # 4. 今日行动总结论
    danger_count = sum(1 for h in holdings_risk if h['alert_level'] == 'danger')
    actionable_buys_count = sum(1 for b in planned_buys if b['suggested_shares'] > 0)
    needs_step = bool(p.get('last_run_date') and latest_date_str > str(p['last_run_date']))

    if planned_sells or planned_buys:
        action_level = 'act'
        parts: list[str] = []
        if planned_sells:
            parts.append(f'计划卖出 {len(planned_sells)} 只')
        if planned_buys:
            parts.append(f'候选买入 {len(planned_buys)} 只（可用槽位 {slots_available}）')
        headline = '今日有交易指令：' + ' · '.join(parts)
        subtext = (
            '请先核对卖出止损单，再对候选买单做人工复核（留意最高可追价与财报/偏离提醒）；超滑点上限宁可放弃不追高。'
            if p['market'] == 'us'
            else '请先核对卖出止损单，再按整手与滑点上限复核候选买单；开盘一字涨停或高开超上限坚决不追。'
        )
    elif danger_count > 0:
        action_level = 'watch'
        headline = f'今日无新开/必卖指令 · 但有 {danger_count} 只持仓逼近止损线（≤3%）'
        subtext = '无需开新仓；建议盘前为逼近止损线的持仓提前挂好条件止损单，严格守住底线。'
    else:
        action_level = 'hold'
        if holdings_risk:
            headline = '今日空操作 · 持股不动，管住手'
            subtext = '当前持仓均处于安全区间，且无满足条件的新买点或调仓信号，耐心持有等待趋势延续。'
        else:
            headline = '今日空操作 · 空仓观望，管住手'
            subtext = reg_dec.block_reason or '当前市场环境或候选标的未满足严格开仓条件，现金观望就是最好的防守。'

    strat_meta = get_strategy(p['strategy_id'])
    return {
        'portfolio': {
            'id': int(p['id']),
            'name': p['name'],
            'market': p['market'],
            'strategy_id': p['strategy_id'],
            'strategy_name': strat_meta.name,
            'status': p['status'],
            'is_primary': p['is_primary'],
            'universe': p['universe'],
            'universe_label': (
                get_board_config(p['universe'])['name'] if p['market'] == 'cn' else US_CORE_UNIVERSE_LABEL
            ),
            'bench_name': 'SPY' if p['market'] == 'us' else get_board_config(p['universe'])['benchmark_name'],
            'last_run_date': p['last_run_date'],
        },
        'summary': {
            'action_level': action_level,
            'headline': headline,
            'subtext': subtext,
            'signal_date': preview.get('signal_date') or latest_date_str,
            'data_as_of': latest_date_str,
            'last_run_date': p['last_run_date'],
            'needs_step': needs_step,
            'sells_count': len(planned_sells),
            'buys_count': len(planned_buys),
            'actionable_buys_count': actionable_buys_count,
            'danger_holdings_count': danger_count,
            'holdings_count': len(holdings_risk),
            'slots_available': slots_available,
            'eff_max_pos': int(preview.get('eff_max_pos') or reg_dec.eff_max_pos),
            'total_nav': round(total_nav, 2),
            'main_nav': round(main_nav, 2),
            'cash_now': round(float(state.cash), 2),
            'estimated_sell_proceeds': round(est_main_sell_proceeds, 2),
            'available_cash_for_buys': round(available_cash_for_buys, 2),
            'bullet_enabled': bool(state.bullet.enabled),
            'bullet_cash': round(float(state.bullet.cash), 2),
            'max_entry_slippage': max_entry_slippage,
        },
        'regime': regime_info,
        'sells': planned_sells,
        'holdings_risk': holdings_risk,
        'buys': planned_buys,
    }


def get_earnings_alerts(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """批量查询美股财报避雷与持仓财报预警（基于 12h 本地缓存，供决策台异步叠加）。"""
    import config
    from core.earnings import (
        check_earnings_block,
        format_holding_earnings_badge,
        prefetch_earnings_detail,
    )

    clean = [s.strip().upper() for s in symbols if s and s.strip() and not s.strip().startswith('^')]
    clean = list(dict.fromkeys(clean))[:30]
    if not clean:
        return {}

    avoid_days = int(getattr(config, 'EARNINGS_AVOID_DAYS', 2) or 0)
    post_days = int(getattr(config, 'EARNINGS_POST_COOLDOWN_DAYS', 0) or 0)
    prefetch_earnings_detail(clean)

    out: dict[str, dict[str, Any]] = {}
    for sym in clean:
        try:
            blocked, block_reason = check_earnings_block(
                sym,
                avoid_days=avoid_days,
                post_cooldown_days=post_days,
            )
            badge = format_holding_earnings_badge(sym, warn_days=5)
            out[sym] = {
                'blocked': bool(blocked),
                'block_reason': block_reason or '',
                'holding_badge': badge or '',
            }
        except Exception:
            out[sym] = {'blocked': False, 'block_reason': '', 'holding_badge': ''}
    return out
