"""向后兼容入口：美股回测引擎已迁移至 core.us_backtest。"""
import sys
import core.us_backtest as _us_backtest

if __name__ == '__main__':
    _us_backtest.run()
else:
    sys.modules[__name__] = _us_backtest
