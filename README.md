# QuanTrading

个人量化研究、回测与模拟盘平台，覆盖 **美股（S&P 500 / NASDAQ 100 / Russell 2000）** 与 **A 股分板块（沪深主板 / 创业板 / 科创板）** 日线波段策略。
Web UI **零券商依赖**，基于本地 Parquet 行情缓存 + SQLite 运行；根目录另保留可选 IB Gateway 命令行执行脚本。

---

## 环境要求

- Python 3.12（由 `uv` 管理，环境位于 `.venv/`）
- Node.js 18+ & `pnpm`（前端构建）

---

## 安装与启动

```bash
# 1. 同步 Python 依赖
uv sync

# 2. 创建 .env 文件（已加入 .gitignore）
cat > .env << EOF
DB_PATH=data/quantrading.db
EOF

# 3. 首次运行构建前端
cd web/frontend && pnpm install --frozen-lockfile && pnpm run build && cd ../..

# 4. 启动或平滑重启 Web UI（生产模式，推荐；已在运行会自动先停再启）：http://localhost:3001
./start_web.sh

# 开发模式（FastAPI 热重载 + Vite 快速刷新，同样支持自动重启）：http://localhost:5178
./start_web.sh --dev

# 停止 Web UI
./stop_web.sh
```

> 数据库为 SQLite（默认 `data/quantrading.db`），首次运行自动建表；美股策略与风控参数在 Web UI「系统配置」页实时修改并持久化到 `config_store` 表。

---

## Web UI 功能模块（零券商依赖）

| 页面 | URL | 说明 |
|------|-----|------|
| 策略实验室（多组合模拟盘） | `/` | 统一策略实验室 SQLite 账本（`lab_*` 表），支持美股/A 股多策略模拟组合并行对照（RS 动量 / A 股 RS / 周期轮动）、10% 恐慌子弹与弱市轻仓插件、历史预热与实盘收益隔离、持仓/止损监控、下日候选信号与成交 CSV 导出 |
| 回测 | `/backtest` | 3 个 Tab：**策略回测**（含 Walk-Forward、恐慌子弹插件与历史记录）/ **单股回测**（纯现金 1x EMA21 补仓 vs RSMomentum / B&H）/ **股票对比**（多只正股或宽基指数收益、回撤与相关性对比） |
| 市场扫描 | `/scanner` | 纯本地美股多池（SP500+NDX / SP500 / NDX / Russell2000 / 三池合并）因子扫描，秒开，点击代码弹出共享 K 线与基本面详情 |
| A股量化 | `/cn` | 沪深主板（±10%）、创业板（±20%）、科创板（±20%，200 股起步）三板块严格隔离的**策略回测**与**选股扫描**（RS 趋势动量 + 周期动能轮动 + 板块大盘温度） |
| 风险监控 | `/risk` | 风险总览 / 市场与组合（VIX 期限结构 + 模拟盘持仓相关性）/ 杠杆压力监控 |
| 任务调度 | `/scheduler` | **统一的行情补齐与调度中心**：集中展示美股与 A 股三板块本地行情状态，一键补齐缺失交易日与中间空洞，管理定时任务并查看实时日志 |
| 系统配置 | `/config` | 美股风控、止损、熔断、过滤、策略与 MSS 自适应参数实时编辑与数据库重载 |

---

## 任务调度预设任务（全部按北京时间）

所有美股与 A 股 K 线数据的增量更新与停服补齐均统一收口在「任务调度」页（业务页面仅读本地 Parquet 缓存，不重复联网）：

| Task ID | 说明 | 默认 Cron（北京） |
|---------|------|-------------------|
| `log_cleanup` | 清理 3 天前过期日志、过期执行记录及已下线任务孤儿记录（保护 `trading.log` / `server.log`） | `0 5 * * *`（每天 05:00） |
| `data_update` | 美股行情补齐（`SP500+NDX` + 宽基/11 行业 ETF，支持停服多日补齐与 SPY 对照空洞修复） | `15 6 * * 2-6`（周二至六 06:15） |
| `risk_snapshot` | 风险快照预热（风险温度计 + 美股杠杆压力落盘，FINRA 月度数据 7 天缓存，保障「风险监控」秒开） | `25 6 * * 2-6`（周二至六 06:25） |
| `paper_trader` | 美股策略实验室所有运行中组合收盘后批量推进（`lab_svc --step --market us --no-update`，复用本地行情） | `30 6 * * 2-6`（周二至六 06:30） |
| `cn_data_update` | A 股三板块行情补齐（主板/创业板/科创板 + 基准指数，自动记忆历史停牌日与当期停牌豁免） | `35 15 * * 1-5`（周一至五 15:35） |
| `cn_paper_trader` | A 股策略实验室所有运行中组合收盘后批量推进（`lab_svc --step --market cn --no-update`，复用本地行情） | `50 15 * * 1-5`（周一至五 15:50） |
| `data_health_check` | 美股全库深度健康检查与自动修复（历史缺口、价格偏移、数据空洞） | `30 7 * * 6`（每周六 07:30） |

> 盘中手动执行时会自动按最近已收盘交易日截断（美股 16:15 ET / A 股 15:05 北京时间），绝不写入未收盘 K 线。

---

## 常用 CLI 命令

```bash
# 美股行情手动补齐（含关键指数/行业 ETF 与空洞检测）
uv run python -m core.data_store --universe sp500+ndx --include-key-etfs --check-gaps

# A 股三板块行情手动补齐（含空洞检测）
uv run python -m core.cn_data_store --board all --check-gaps

# 美股数据健康检查与自动修复
uv run python -m tools.data_health --fix --no-volume

# 清理 3 天前日志与执行记录（支持 --dry-run 预览）
uv run python -m tools.clean_logs --days 3

# 美股组合回测 / A 股分板块回测
uv run python -m tests.backtest_rs --start 2024-01-01 --end 2024-12-31
uv run python -m tests.backtest_cn --board main --strategy cn_rs_momentum

# 离线单元测试
uv run pytest
```

---

## 项目结构

```text
QuanTrading/
├── config.py                 # 统一配置（.env + SQLite config_store）
├── start_web.sh              # Web UI 一键启动脚本
├── sp500_scanner.py          # 可选 CLI：美股 RS 收盘扫描
├── auto_trader.py            # 可选 CLI：IB Gateway 自动下单
├── confirm_fills.py          # 可选 CLI：IB 成交回报核对
│
├── core/                     # 核心基础设施
│   ├── engine/               # 统一日线组合推进引擎（runner / plugins / market_rules / types）
│   ├── lab_db.py             # 策略实验室 SQLite 账本（lab_* 四张表与旧账本幂等迁移）
│   ├── data_store.py         # 美股 Parquet 本地存储（yfinance，增量+空洞修复+防盘中污染）
│   ├── cn_data_store.py      # A 股 Parquet 本地存储（akshare，前复权+空洞记忆+防盘中污染）
│   ├── universe.py           # 美股成分股池（sp500 / nasdaq100 / russell2000）与基本面缓存
│   ├── cn_universe.py        # A 股主板/创业板/科创板成分池与名称缓存
│   ├── market_calendar.py    # 美股交易日历与已收盘日判定
│   ├── cn_market.py          # A 股三板块交易制度（涨跌停/手数/税费）与收盘判定
│   ├── cn_regime.py          # A 股板块大盘温度与急跌熔断
│   ├── cn_backtest.py        # A 股分板块日线回测引擎
│   ├── market_regime.py      # 美股 MSS 市场强度评分
│   ├── pool_policy.py        # 客观策略股票池规范策略
│   ├── database.py           # SQLite（scheduled_tasks / task_runs / config_store / orders）
│   ├── earnings.py           # 美股财报日历与回避过滤
│   ├── stock_news.py         # 个股公告、分析师评级与新闻
│   └── logger.py             # 日志系统（logs/trading.log & logs/server.log）
│
├── strategies/               # 策略与因子层
│   ├── registry.py           # 策略与插件注册中心（StrategyPlugin / EngineBundle）
│   ├── rs_momentum.py        # 美股主策略（RS 动量 5 条件）
│   ├── ema_pullback.py       # 美股单股回测引擎（纯现金 1x EMA21 补仓）
│   ├── dynamic_factor.py     # 动态因子组合策略
│   ├── cn_rs_momentum.py     # A 股 RS 趋势动量策略
│   ├── cn_rotation.py        # A 股周期动能轮动策略
│   └── factors/              # 生产技术因子库（8 个核心因子）
│
├── tools/                    # 运维与数据工具
│   ├── data_health.py        # 美股缓存健康检查与自动修复
│   ├── clean_logs.py         # 过期日志、执行记录与孤儿记录清理
│   ├── check_cache.py        # 本地缓存快速校验
│   └── compare_data.py       # yfinance vs IBKR 数据比对
│
├── web/                      # Web UI（FastAPI + React + Vite + ECharts + Tailwind）
│   ├── server.py             # FastAPI 入口（端口 3001，零 ib_insync 加载）
│   ├── api/                  # 路由：lab / factors / backtest / single_backtest / comparison / cn / risk / leverage / scheduler / config
│   ├── services/             # 业务服务层
│   └── frontend/             # React + TypeScript 前端（dist/ 由 FastAPI 静态托管）
│
├── data/                     # 本地数据（gitignore）
│   ├── stocks/               # 美股日线 Parquet
│   ├── stocks_a/             # A 股日线与指数 Parquet
│   └── quantrading.db        # SQLite 数据库
│
└── logs/                     # 运行日志（trading.log / server.log）
```

---

## 免责声明

本项目为个人量化研究与模拟测试工具，不构成任何投资建议。
