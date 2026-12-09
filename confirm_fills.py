"""
成交确认模块：查询今日自动交易订单成交情况，回写 SQLite，写日志。

执行时机：
  每天美东 10:45 运行一次（夏令时北京 22:45 / 冬令时北京 23:45，配合 --cancel-unfilled-buys）
  对早盘 10:15 提交的 DAY 限价买单：确认成交结果，并将 30 分钟内仍未成交的买单自动撤单（不追高）。

用法：
  uv run python confirm_fills.py                         # 确认今日成交（美东日期）
  uv run python confirm_fills.py --cancel-unfilled-buys  # 确认成交并撤销超期未成交的当日自动买单
  uv run python confirm_fills.py --date 2026-03-21       # 补确认历史某天（不撤单、不补仓）
  uv run python confirm_fills.py --debug                 # 打印 IB 原始数据用于排查
"""
import argparse
import os
import subprocess
import sys
from datetime import date, datetime
from collections import defaultdict

from ib_insync import ExecutionFilter, Stock

from core.connection import IBConnection
from core.database  import Database
from core.market_calendar import et_today
from core.trading   import Trading
from core.logger    import get_logger
import config

logger = get_logger('confirm_fills')


def _flat_sell_symbols(ib, candidates: set[str]) -> set[str]:
    """返回已确认完整卖出且 IB 实际持仓已归零的股票。

    只把真实归零的仓位交给当日补仓流程，避免 OPG 限价单未成交时提前扩仓。
    查询失败时保守返回空集合，不触发补仓。
    """
    if not candidates:
        return set()

    held: dict[str, float] = defaultdict(float)
    try:
        for position in ib.positions():
            contract = getattr(position, 'contract', None)
            if contract is None or getattr(contract, 'secType', 'STK') != 'STK':
                continue
            symbol = str(getattr(contract, 'symbol', '')).upper()
            if symbol:
                held[symbol] += float(position.position)
    except Exception as e:
        logger.warning(f'[补仓] 无法确认卖出后的实际持仓，跳过当日补仓：{e}')
        return set()

    # 美股整股交易，允许小于 0.5 的浮点误差；若仍有仓位或意外变成空头，均不释放。
    return {
        symbol for symbol in candidates
        if abs(held.get(symbol.upper(), 0.0)) < 0.5
    }


def _is_today_trade_date(trade_date: str) -> bool:
    """判断 trade_date 是否为当日（优先美东日期，并兼容本地日期单测）。"""
    return trade_date in {
        et_today().strftime('%Y-%m-%d'),
        date.today().strftime('%Y-%m-%d'),
    }


def _run_same_day_replenish(symbols: set[str], trade_date: str) -> None:
    """成交确认后触发一次当日 entry-only 补仓。

    历史日期补确认不触发新交易；entry-only 子进程独立连接 IB，避免与本确认进程
    共用连接，也避免完整 auto_trader 再次处理止损/待确认出场。
    """
    if not symbols or not _is_today_trade_date(trade_date):
        return

    root = os.path.dirname(os.path.abspath(__file__))
    command = [
        sys.executable,
        os.path.join(root, 'auto_trader.py'),
        '--run',
        '--entries-only',
    ]
    symbol_text = ', '.join(sorted(symbols))
    logger.info(f'[补仓] 已确认实际平仓：{symbol_text}，启动当日 entry-only 扫描')
    try:
        result = subprocess.run(command, cwd=root, check=False)
    except Exception as e:
        logger.error(f'[补仓] entry-only 扫描启动失败：{e}')
        return
    if result.returncode != 0:
        logger.error(f'[补仓] entry-only 扫描失败，退出码 {result.returncode}')
    else:
        logger.info('[补仓] entry-only 扫描完成')


def _fetch_ib_data(ib, debug: bool):
    """
    从 IB Gateway 获取今日成交数据，返回两个 dict：
      fill_map:  orderId -> {'shares': float, 'avg_price': float}  (来自 reqExecutions)
      trade_map: orderId -> Trade                                   (来自 ib.trades() 备用)

    reqExecutions 是主要数据源：它显式向 IB 请求今日成交回报，
    不依赖当前 session 是否下过这些单，解决跨 session 成交查询问题。
    ib.trades() 作为备用，覆盖 reqExecutions 未包含的未完结状态（Cancelled 等）。
    """
    ib.sleep(5)   # 等待 IB Gateway 推送 openOrders 等初始数据

    # ── reqExecutions：今日所有成交回报（不限 session）────────────────
    fills = ib.reqExecutions(ExecutionFilter())
    ib.sleep(1)   # 给 IB 时间把 commissionReport 也推过来

    # 同一 orderId 可能有多笔部分成交，汇总成一条
    agg: dict[int, dict] = defaultdict(lambda: {'shares': 0.0, 'cost': 0.0, 'symbol': '', 'side': '', 'time': None})
    for f in fills:
        oid = f.execution.orderId
        agg[oid]['shares'] += f.execution.shares
        agg[oid]['cost']   += f.execution.shares * f.execution.price
        agg[oid]['symbol']  = f.contract.symbol
        agg[oid]['side']    = f.execution.side
        agg[oid]['time']    = f.execution.time

    fill_map = {}
    for oid, d in agg.items():
        fill_map[oid] = {
            'shares':    d['shares'],
            'avg_price': d['cost'] / d['shares'] if d['shares'] else 0,
            'symbol':    d['symbol'],
            'side':      d['side'],
            'time':      d['time'],
        }

    # ── ib.trades()：当前 session 能看到的订单状态（含 Cancelled）────
    trade_map = {t.order.orderId: t for t in ib.trades()}

    if debug:
        logger.info(f'[诊断] reqExecutions 返回 {len(fills)} 条执行回报，汇总 {len(fill_map)} 个 orderId:')
        for oid, d in fill_map.items():
            logger.info(f'  orderId={oid} [{d["symbol"]}] {d["side"]} '
                        f'{d["shares"]:.0f}股 avgPrice=${d["avg_price"]:.4f} time={d["time"]}')

        logger.info(f'[诊断] ib.trades() 返回 {len(trade_map)} 条:')
        for oid, t in trade_map.items():
            logger.info(f'  orderId={oid} [{t.contract.symbol}] {t.order.action} '
                        f'tif={t.order.tif} status={t.orderStatus.status} '
                        f'filled={t.orderStatus.filled} avgPrice={t.orderStatus.avgFillPrice}')

    return fill_map, trade_map


def _try_rebuy(trader, ib, db, symbol: str, qty: int, opg_limit: float):
    """OPG 买单完全未成交（被 OPG 限价保护取消）→ 盘中补一次 DAY 限价单。

    安全护栏（任一不满足则放弃，绝不追高/重复买）：
      ① 已持有该票               → 跳过（防重复买）
      ② 持仓数已达 MAX_POSITIONS → 跳过（仓位槽已满）
      ③ 现价 > 昨收×1.03         → 放弃（跳空太猛，不追）
      ④ 新限价 = min(现价×1.005, 昨收×1.03)

    昨收由原 OPG 限价反推：opg_limit = 昨收 × (1 + MAX_ENTRY_SLIPPAGE)。
    注意：补出的 DAY 单成交情况由下一轮 confirm_fills 确认（与现有
    “部分成交补 DAY 单”行为一致）。
    """
    try:
        # ① 防重复 + ② 仓位槽（直接用 ib.positions()，与 account.print_positions 同源）
        held = {p.contract.symbol: p.position
                for p in ib.positions()
                if p.contract.secType == 'STK' and p.position != 0}
        if symbol in held:
            logger.info(f'[{symbol}] 已持仓 {held[symbol]:.0f} 股，跳过补单（防重复）')
            return
        if len(held) >= config.MAX_POSITIONS:
            logger.info(f'[{symbol}] 持仓数已达上限 {config.MAX_POSITIONS}，跳过补单')
            return

        # ③ 取现价（reqHistoricalData，不依赖 Level1 行情订阅）
        bars = ib.reqHistoricalData(
            Stock(symbol, 'SMART', 'USD'), endDateTime='', durationStr='1 D',
            barSizeSetting='1 min', whatToShow='TRADES', useRTH=False,
        )
        if not bars:
            logger.warning(f'[{symbol}] 取不到现价，放弃补单')
            return
        px = bars[-1].close

        # ④ 放弃阈值：昨收 + 3%（昨收由 OPG 限价反推）
        prev_close = opg_limit / (1 + config.MAX_ENTRY_SLIPPAGE)
        ceiling = round(prev_close * 1.03, 2)
        if px > ceiling:
            logger.warning(
                f'[{symbol}] 现价 ${px:.2f} > 昨收+3% ${ceiling:.2f}，'
                f'跳空太猛，放弃补单（不追高）'
            )
            return

        # ⑤ 新限价 = min(现价+0.5%, 天花板)，补 DAY 限价买单
        new_limit = round(min(px * 1.005, ceiling), 2)
        logger.warning(
            f'[{symbol}] OPG 未成交 → 盘中补 DAY 限价买 {qty} 股 @ ${new_limit:.2f} '
            f'（现价 ${px:.2f}，上限 ${ceiling:.2f}）'
        )
        trader.limit_buy(symbol, qty, new_limit, tif='DAY')
    except Exception as e:
        logger.error(f'[{symbol}] 补单失败：{e}')


_ACTIVE_STATUSES = {'Submitted', 'PreSubmitted', 'PendingSubmit'}


def _cancel_unfilled_buy(ib, db, trade, order_id: int, symbol: str,
                         update_db: bool = True) -> bool:
    """撤销超期未成交的当日自动限价买单（绝不撤 SELL 单或非 DB 登记的手工单）。"""
    try:
        ib.cancelOrder(trade.order)
        ib.sleep(1)
        if update_db:
            db.update_order_fill(order_id, None, 0, 'Cancelled')
        logger.warning(f'[{symbol}] 早盘限价买单超时未成交，已自动撤单（不追高）')
        return True
    except Exception as e:
        logger.error(f'[{symbol}] 自动撤单失败（order_id={order_id}）：{e}')
        return False


def run(trade_date: str, debug: bool = False, cancel_unfilled_buys: bool = False):
    logger.info(
        f'===== 成交确认开始  日期：{trade_date}'
        f'{"  [超时撤单模式]" if cancel_unfilled_buys else ""} ====='
    )
    can_cancel_today = cancel_unfilled_buys and _is_today_trade_date(trade_date)

    # ── 查询当天待确认订单 ───────────────────────────────────
    db = Database()
    db.connect()

    # 清扫历史遗留：账龄 ≥3 天仍未对账的非终态单必然已死，标记 Expired，防止累积
    _stale = db.expire_stale_orders(days=3)
    if _stale:
        logger.warning(f'清扫 {_stale} 笔过期未对账订单（账龄≥3天）→ Expired')

    pending = db.get_pending_orders(trade_date)

    if not pending:
        logger.info('无待确认订单，退出')
        db.close()
        return

    logger.info(f'待确认订单：{len(pending)} 笔')
    if debug:
        for row in pending:
            db_id, symbol, action, order_type, qty, limit_price, order_id = row
            logger.info(f'  DB: id={db_id} [{symbol}] {action} order_id={order_id} '
                        f'limit_price={limit_price}')

    # ── 连接 IB Gateway，拉取今日成交 ────────────────────────
    conn = IBConnection()
    ib   = conn.connect()

    fill_map, trade_map = _fetch_ib_data(ib, debug)
    trader = Trading(ib, db=db)

    # ── 逐单比对，回写结果 ───────────────────────────────────
    filled_count    = 0
    partial_count   = 0
    cancelled_count = 0
    unfilled_count  = 0
    filled_sell_candidates: set[str] = set()

    for row in pending:
        db_id, symbol, action, order_type, qty, limit_price, order_id = row
        logger.info(f'--- [{symbol}] {action} order_id={order_id}')

        # ① 优先用 reqExecutions（跨 session 可靠）
        fill = fill_map.get(order_id)
        if fill:
            filled_qty = fill['shares']
            remainder  = int(qty) - int(filled_qty)
            is_partial = remainder > 0 and int(filled_qty) > 0
            status     = 'PartialFill' if is_partial else 'Filled'

            db.update_order_fill(order_id, fill['avg_price'], filled_qty, status)
            logger.info(
                f'[{symbol}] {action} {int(filled_qty)}股 '
                f'成交价 ${fill["avg_price"]:.4f}  ✓ {status}'
            )
            filled_count += 1

            if action == 'SELL' and not is_partial and int(filled_qty) >= int(qty):
                filled_sell_candidates.add(symbol.upper())

            # 离线兜底：部分成交处理
            if is_partial and action == 'BUY':
                partial_count += 1
                if can_cancel_today and order_type == 'LMT':
                    # 早盘超时确认：撤销剩余挂单，不补追已跑飞的剩余股数
                    open_trade = trade_map.get(order_id)
                    if open_trade and open_trade.orderStatus.status in _ACTIVE_STATUSES:
                        _cancel_unfilled_buy(ib, db, open_trade, order_id, symbol, update_db=False)
                    logger.warning(
                        f'[{symbol}] 买入部分成交 {int(filled_qty)}/{int(qty)} 股，'
                        f'已保留成交部分并放弃剩余 {remainder} 股（不追高）'
                    )
                else:
                    day_limit = round(fill['avg_price'] * (1 + config.MAX_ENTRY_SLIPPAGE), 2)
                    logger.warning(
                        f'[{symbol}] 部分成交 {int(filled_qty)}/{int(qty)} 股，'
                        f'补挂 DAY 限价买单 {remainder} 股 @ ${day_limit:.2f}'
                    )
                    trader.limit_buy(symbol, remainder, price=day_limit, tif='DAY')
            elif is_partial and action == 'SELL':
                partial_count += 1
                # 卖出部分成交 — 补挂 DAY 市价卖（确保剩余仓位能清掉）
                logger.warning(
                    f'[{symbol}] 卖出部分成交 {int(filled_qty)}/{int(qty)} 股，'
                    f'补挂 DAY 市价卖单 {remainder} 股'
                )
                trader.market_sell(symbol, remainder, tif='DAY')
            continue

        # ② 备用：ib.trades()（处理 Cancelled / PreSubmitted 等状态）
        trade = trade_map.get(order_id)
        if trade:
            status     = trade.orderStatus.status
            filled_qty = trade.orderStatus.filled
            avg_price  = trade.orderStatus.avgFillPrice
            order_tif  = getattr(trade.order, 'tif', '')

            if status == 'Filled':
                db.update_order_fill(order_id, avg_price, filled_qty, 'Filled')
                logger.info(
                    f'[{symbol}] {action} {int(filled_qty)}股 '
                    f'成交价 ${avg_price:.4f}  ✓ Filled (via trades)'
                )
                filled_count += 1
                if action == 'SELL' and int(filled_qty) >= int(qty):
                    filled_sell_candidates.add(symbol.upper())

            elif status in ('Cancelled', 'ApiCancelled', 'Inactive'):
                db.update_order_fill(order_id, None, 0, status)
                suffix = ''
                if order_type == 'LMT' and limit_price and order_tif == 'OPG':
                    suffix = f'  （开盘价高于限价 ${limit_price:.2f}，OPG 保护生效）'
                logger.warning(f'[{symbol}] {action} 未成交 — 状态：{status}{suffix}')
                cancelled_count += 1

                # 仅 OPG 买单完全未成交时才允许盘中补 DAY 限价单；DAY 限价买单已取消绝不二次追单
                if action == 'BUY' and order_type == 'LMT' and limit_price and order_tif == 'OPG':
                    _try_rebuy(trader, ib, db, symbol, int(qty), limit_price)

            elif (can_cancel_today and action == 'BUY' and order_type == 'LMT'
                  and status in _ACTIVE_STATUSES):
                # 早盘 DAY 限价买单超过 30 分钟仍未成交 → 自动撤单不追高
                if _cancel_unfilled_buy(ib, db, trade, order_id, symbol, update_db=True):
                    cancelled_count += 1
                else:
                    unfilled_count += 1

            else:
                # Submitted / PreSubmitted：订单仍在途（或为 SELL 单，不自动撤销）
                logger.warning(f'[{symbol}] {action} 状态仍为 {status}，稍后再确认')
                unfilled_count += 1
            continue

        # ③ 两个来源都找不到
        logger.warning(
            f'[{symbol}] order_id={order_id} 在 IB 中未找到。'
            f'可能原因：① 订单由其他 clientId 提交  ② 历史日期过久已清除  '
            f'③ 订单尚未被 IB Gateway 缓存（太早运行）'
        )
        unfilled_count += 1

    # ── 汇总 ────────────────────────────────────────────────
    logger.info(
        f'确认完毕 — 成交 {filled_count} 笔（其中部分成交补单 {partial_count} 笔）| '
        f'取消 {cancelled_count} 笔 | '
        f'待定/未找到 {unfilled_count} 笔'
    )
    logger.info('=' * 50)

    # 只有订单完整成交且 IB 实际持仓已归零，才允许当日补仓。
    if filled_sell_candidates:
        ib.sleep(1)
    closed_sell_symbols = _flat_sell_symbols(ib, filled_sell_candidates)
    if filled_sell_candidates and not closed_sell_symbols:
        logger.info('[补仓] 卖出订单虽已成交，但实际持仓未确认归零，暂不补仓')

    conn.disconnect()
    db.close()

    _run_same_day_replenish(closed_sell_symbols, trade_date)

    # 发送成交通知（若已配置 NOTIFY_EMAIL_TO）
    try:
        from core.notifier import send_fill_summary
        filled_rows    = [{'symbol': r[1], 'action': r[2], 'qty': r[3]} for r in pending[:filled_count]]
        cancelled_rows = []
        unfilled_rows  = []
        send_fill_summary(filled_rows, cancelled_rows, unfilled_rows, target_date=trade_date)
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description='IB 成交确认')
    parser.add_argument(
        '--date', default=et_today().strftime('%Y-%m-%d'),
        help='确认日期 YYYY-MM-DD（默认美东今日）'
    )
    parser.add_argument(
        '--cancel-unfilled-buys', action='store_true',
        help='撤销当日超期未成交的自动 BUY LMT 挂单（不撤 SELL 单和手工单；历史日期不生效）'
    )
    parser.add_argument(
        '--debug', action='store_true',
        help='打印 IB 原始数据，用于排查成交未识别问题'
    )
    args = parser.parse_args()
    run(args.date, debug=args.debug, cancel_unfilled_buys=args.cancel_unfilled_buys)


if __name__ == '__main__':
    main()
