"""
股票池策略抽象（PoolPolicy）+ 客观入场得分 + 统一槽位分配器（PoolAllocator）。

已去除所有主观选股池与「AI 优先池特权」：全市场按统一严格技术条件扫描、
统一按客观得分排序，并统一受全局仓位上限与 MAX_PER_SECTOR 行业上限约束。
"""
from __future__ import annotations

from dataclasses import dataclass

import config


# ══════════════════════════════════════════════════════════════════
#  PoolPolicy
# ══════════════════════════════════════════════════════════════════

@dataclass
class PoolPolicy:
    """单个股票池的策略配置。"""
    name: str                       # 'index_base'
    members: set[str] | None        # 成员集合（大写）；None = 全池通用
    signal_params: dict             # 传给 RSMomentum 的覆盖参数
    rank_tier: int                  # 排序层级（越小越靠前）
    max_positions: int | None       # 本池持仓配额；None = 不限制
    sector_cap_exempt: bool         # True = 豁免 MAX_PER_SECTOR 且不计入行业计数
    stop_overrides: dict | None = None

    def contains(self, symbol: str) -> bool:
        return self.members is not None and symbol.upper() in self.members


# ══════════════════════════════════════════════════════════════════
#  策略池构建（纯客观单一严格池）
# ══════════════════════════════════════════════════════════════════

def build_pool_policies() -> list[PoolPolicy]:
    """构建全市场统一客观策略池：标准严格扫描，受 MAX_PER_SECTOR 行业上限约束。"""
    return [
        PoolPolicy(
            name='index_base',
            members=None,
            signal_params={},
            rank_tier=0,
            max_positions=None,
            sector_cap_exempt=False,
        )
    ]


def classify(symbol: str, policies: list[PoolPolicy]) -> PoolPolicy:
    """给 symbol 找归属池：先匹配有成员名单的池，否则落到兜底池（members=None）。"""
    sym = symbol.upper()
    for p in policies:
        if p.members is not None and sym in p.members:
            return p
    for p in policies:
        if p.members is None:
            return p
    return policies[-1]


# ══════════════════════════════════════════════════════════════════
#  入场得分（共享：auto_trader.scan_signals + backtest_rs + paper_portfolio）
# ══════════════════════════════════════════════════════════════════

def entry_score(
    sig: dict,
    *,
    vol_boost_max: float = 0.15,
    proximity_boost_max: float = 0.10,
    insider_boost_max: float = 0.10,
) -> float:
    """
    客观入场得分：rs × (1 + 量比加成 + 近高点加成 + 内幕加成)。

    买入候选恒满足 rs > 0（RSMomentum 硬条件），故乘法 boost 恒正向放大，无负值放大隐患。
    权重 vol/proximity/insider 从 config 读取（DB 可调）。
    """
    rs       = sig.get('rs_score', 0) or 0
    vol      = sig.get('vol_ratio', 1.0) or 1.0
    drawdown = sig.get('drawdown_from_high', -0.15)
    if drawdown is None:
        drawdown = -0.15
    insider  = sig.get('insider_score', 0) or 0

    vol_boost       = min(vol / 3.0, 1.0) * vol_boost_max
    proximity_boost = max(0.0, (drawdown + 0.30) / 0.30) * proximity_boost_max
    insider_boost   = min(insider / 10.0, 1.0) * insider_boost_max
    return rs * (1 + vol_boost + proximity_boost + insider_boost)


def entry_score_from_config(sig: dict) -> float:
    """从 config 读权重的便捷包装（DB config_store 改动即时生效）。"""
    return entry_score(
        sig,
        vol_boost_max=getattr(config, 'ENTRY_VOL_BOOST_MAX', 0.15),
        proximity_boost_max=getattr(config, 'ENTRY_PROXIMITY_BOOST_MAX', 0.10),
        insider_boost_max=getattr(config, 'ENTRY_INSIDER_BOOST_MAX', 0.10),
    )


def sort_key(sig: dict) -> tuple:
    """排序 key：(rank_tier 升序, entry_score 降序)。配合 sorted(...) 默认升序使用。"""
    return (sig.get('rank_tier', 99), -entry_score_from_config(sig))


# ══════════════════════════════════════════════════════════════════
#  统一槽位分配器
# ══════════════════════════════════════════════════════════════════

class PoolAllocator:
    """
    统一槽位分配：池配额 + 全局上限 + 行业上限（MAX_PER_SECTOR）。

    用法（在已按 sort_key 排好序的候选上逐一处理）：
        alloc = PoolAllocator(policies, global_slots=slots, global_cap=eff_max_pos,
                              real_held_count=real_held, sector_cap=MAX_PER_SECTOR,
                              sector_counts=sector_counts)
    """

    def __init__(
        self,
        policies: list[PoolPolicy],
        *,
        global_slots: int,
        global_cap: int,
        real_held_count: int,
        sector_cap: int,
        sector_counts: dict[str, int] | None = None,
        pool_counts: dict[str, int] | None = None,
    ):
        self.policies      = {p.name: p for p in policies}
        self._policy_list  = policies
        self.global_slots  = global_slots
        self.global_cap    = global_cap
        self.real_held     = real_held_count
        self.sector_cap    = sector_cap
        self.sector_counts = dict(sector_counts or {})
        self.pool_counts   = dict(pool_counts or {})
        self.executed      = 0

    def _policy_of(self, sig: dict) -> PoolPolicy:
        name = sig.get('pool')
        if name and name in self.policies:
            return self.policies[name]
        return classify(sig['symbol'], self._policy_list)

    def should_stop(self) -> bool:
        """全局槽位用尽，或实仓硬闸触发（真实持仓 + 本轮已买 ≥ 上限）。"""
        if self.executed >= self.global_slots:
            return True
        if self.real_held + self.executed >= self.global_cap:
            return True
        return False

    def stop_reason(self) -> str:
        if self.real_held + self.executed >= self.global_cap:
            return (f"[实仓硬闸] IB 实际持仓 {self.real_held} + 本轮已买 {self.executed} "
                    f"已达上限 {self.global_cap} → 停止买入（预期卖出未成交不腾槽，防超仓）")
        return f"仓位已满（已买 {self.executed} / 槽位 {self.global_slots}）"

    def structural_skip(self, sig: dict) -> str | None:
        """行业上限 + 池配额检查；通过返回 None，否则返回可打印的跳过原因。"""
        pol = self._policy_of(sig)
        sec = sig.get('sector') or 'Unknown'
        if not pol.sector_cap_exempt and self.sector_counts.get(sec, 0) >= self.sector_cap:
            return (f"行业[{sec}]已持有 {self.sector_counts[sec]} 只"
                    f"（上限 {self.sector_cap}），跳过")
        if pol.max_positions is not None and self.pool_counts.get(pol.name, 0) >= pol.max_positions:
            return f"策略池({pol.name})已达配额 {pol.max_positions} 只，跳过"
        return None

    def commit(self, sig: dict):
        """真正下单后调用：占用一个全局槽，并计入行业与池计数。"""
        pol = self._policy_of(sig)
        self.executed += 1
        if not pol.sector_cap_exempt:
            sec = sig.get('sector') or 'Unknown'
            self.sector_counts[sec] = self.sector_counts.get(sec, 0) + 1
            self.pool_counts[pol.name] = self.pool_counts.get(pol.name, 0) + 1
