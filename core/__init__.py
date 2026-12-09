"""核心基础设施包（延迟导入 IBKR 模块，避免 Web 进程加载 ib_insync）。"""

_LAZY_EXPORTS = {
    'IBConnection': ('.connection', 'IBConnection'),
    'Account': ('.account', 'Account'),
    'Trading': ('.trading', 'Trading'),
    'Database': ('.database', 'Database'),
    'MarketData': ('.market_data', 'MarketData'),
    'HistoricalData': ('.historical_data', 'HistoricalData'),
    'get_sp500_tickers': ('.universe', 'get_sp500_tickers'),
}


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        import importlib
        mod_path, attr = _LAZY_EXPORTS[name]
        mod = importlib.import_module(mod_path, __name__)
        return getattr(mod, attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
