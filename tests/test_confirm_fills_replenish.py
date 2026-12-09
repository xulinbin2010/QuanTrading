"""成交确认后的当日补仓安全闸测试。"""

from types import SimpleNamespace
from unittest.mock import patch

import confirm_fills


def _position(symbol: str, qty: float, sec_type: str = 'STK'):
    return SimpleNamespace(
        contract=SimpleNamespace(symbol=symbol, secType=sec_type),
        position=qty,
    )


class _FakeIB:
    def __init__(self, positions):
        self._positions = positions

    def positions(self):
        return list(self._positions)

    def sleep(self, _seconds):
        pass


def test_only_flat_full_sell_candidates_are_released():
    ib = _FakeIB([
        _position('DELL', 0),
        _position('AEHR', 12),
        _position('DELL', 0, sec_type='OPT'),
    ])

    assert confirm_fills._flat_sell_symbols(ib, {'DELL', 'AEHR'}) == {'DELL'}


def test_replenish_runs_only_for_today_and_uses_entries_only():
    with patch('confirm_fills.subprocess.run') as run:
        confirm_fills._run_same_day_replenish(
            {'DELL'}, confirm_fills.date.today().strftime('%Y-%m-%d'))
        command = run.call_args.args[0]
        assert command[-2:] == ['--run', '--entries-only']

        run.reset_mock()
        confirm_fills._run_same_day_replenish({'DELL'}, '2000-01-01')
        run.assert_not_called()
