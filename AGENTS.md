# AGENTS.md

This file provides guidance to coding agents when working with code in this repository.

---

## Language

Always respond in Chinese (中文). Do not mix Korean or other languages into responses.

---

## 决策与执行边界

- 当用户明确说“先不要执行”时，只进行分析、检查或方案设计；不要修改文件、运行会改变状态的命令，或执行外部写操作。
- 对低风险、可逆，且不涉及架构、技术路线或产品偏好的实现细节，可以自主完成。
- 如果存在多种合理方案，且选择会实质影响以下任一事项，必须先停下来让用户选择：
  - architecture 或 technology stack；
  - API compatibility，尤其是 breaking changes；
  - destructive / irreversible operations；
  - 用户尚未明确指定的 UI 风格或产品行为；
  - 三种以上同等合理、且会产生实质差异的实现路径。
- 需要用户选择时，先给出 2–3 个互斥选项，说明各自的优缺点、影响和 trade-offs，并明确给出 recommended option；等待用户选择后再继续。
- 不要自行替用户决定架构、技术路线或产品偏好。如果用户已经明确选择或授权，则直接遵循，无需重复询问；除非出现新的重大风险、冲突或不可逆影响。

---

## Git 提交与同步

- 用户明确要求拉取最新代码、提交或推送时，普通改动默认直接在当前 `main` 分支完成并推送到 `main`，不要自行新建分支。
- 只有用户明确要求创建分支/PR，或 `main` 受到保护规则阻止直接推送、且无法在不扩大范围的情况下处理时，才使用独立分支；遇到这种例外先说明原因。
- 执行同步前仍需检查工作区、远端领先/落后关系并保留本地改动；禁止用 `git reset --hard` 或无确认的清理操作覆盖用户工作。

---

## Data Safety

- NEVER mass-delete parquet/cache files based on transient API failures (e.g., yfinance/akshare timeouts).
- Before blacklisting a ticker as delisted/invalid, verify against an authoritative source (Wikipedia S&P 500 list, Vanguard VTWO holdings, NASDAQ listing) — do not rely on a single failed fetch. Note: iShares CSV endpoints (IVV/IWM) are bot-blocked since 2026-07, no longer usable programmatically.
- Any denylist/filter that removes data must be reversible and logged.
- Before any code that blacklists, filters out, or deletes tickers/data files: (1) show a dry-run list of what would be removed, (2) cross-check each against an authoritative source, (3) only proceed after user confirms. Never act on a single failed API call.
- 盘中拉取行情必须按市场最近已收盘交易日严格截断（美股 16:15 ET / A 股 15:05 北京时间），绝不写入未收盘当日 K 线。

---

## Debugging Discipline

- Do not jump to conclusions on root cause; read the relevant code path first.
- For IB/IBKR connection issues, check event loop context and `reqAccountUpdates` usage before hypothesizing about threading, pooling, or cooldowns.
- When a fix doesn't work the first time, re-read the code rather than iterating on similar hypotheses.
- Before proposing any fix for IB connection or async bugs: read the full call stack from entry point to failure, identify the exact event-loop/thread context at each await/sync boundary, and show the trace. Do not guess at threading or pooling causes.

---

## 前端共享组件规范

- **日期选择器**：统一使用 `web/frontend/src/components/DatePicker.tsx`，禁止用原生 `<input type="date">`。
  - 用法：`import DatePicker from '../components/DatePicker'`，props：`value: string`、`onChange: (v: string) => void`、`label?: string`
  - 工具函数 `dateToStr(d: Date): string` 和 `strToDate(s: string): Date | undefined` 也从该文件导出，可按需导入

- **股票代码显示（弹 K 线 modal）**：所有页面任何显示股票代码的位置都必须用 `<SymbolLink symbol="NVDA" />`，**不要**直接渲染 `{symbol}` 纯文本。
  - 用法：`import SymbolLink from '../components/SymbolLink'`
  - Props：`symbol: string`（必填）、`className?: string`（覆盖默认样式）、`children?: ReactNode`（自定义显示内容）、`title?: string`
  - 默认行为：点击 `stopPropagation` + 调用 `useStockChart().openChart(symbol)`，弹出全局共享 K 线 modal（同时支持美股与 A 股 6 位代码）
  - 全局 modal 由 `<StockChartProvider>` 在 `App.tsx` 注入，无需在子组件再包一层
  - 不要再写本地 StockDetailPanel / K 线弹窗组件，统一复用 `components/StockChartModal.tsx`

- **悬停解释浮窗与页面规则（`HoverTip` / `PageRuleTip`）**：统一使用 `web/frontend/src/components/HoverTip.tsx`，**不要**在页面底部堆砌多行 `{/* 说明 */}` 文本块，保持页面干净简洁。
  - 用法：`import { HoverTip, PageRuleTip, TipHintIcon } from '../components/HoverTip'`
  - **分层提示约定**：
    - 页面标题旁放 `<PageRuleTip title="..." items={[...]} />`（「`ⓘ 规则`」胶囊），承接整页级制度与边界说明；
    - 策略/模式按钮直接包 `<HoverTip>` 悬停触发，不额外加 `?` 角标；
    - 专业量化参数标签、风控开关、量化表头和专业指标卡配 `<HoverTip>` + `<TipHintIcon />`（淡色小 `?`）；代码、名称、价格、日期、总收益等常识字段不加浮窗；
    - `HoverTip` 内置 React Portal 与视口自动翻转/防溢出定位，避免表格滚动区或边缘裁切，并原生适配 `dark` / `day` / `night` 三主题。

- **K 线图均线**：系统内所有 K 线图（含 StockChartModal / SingleBacktest）的均线统一使用 **EMA7 / EMA21**，禁止再用 MA10 / MA20。
  - 后端在 stock detail 的 `factors[].ma_fast`（=EMA7）/ `ma_slow`（=EMA21）字段输出，前端图例与线名显示为 `EMA7` / `EMA21`
  - 注意：EMA 仅用于 K 线图展示；策略信号的趋势过滤（`trend_filter` 因子）是独立逻辑，不要混用

---

## UI/Theme Conventions

- Match existing button styles (e.g., `bg-blue-600 hover:bg-blue-500 text-white`, mapped to orange in `index.css`) rather than introducing ad-hoc colors.
- Keep theme options minimal — do not over-engineer with multiple theme variants unless explicitly requested.
- **所有 UI 新增或修改都必须把 `dark`、`day`、`night` 视为同等验收目标。** 不得只在当前主题下检查；本项目的 `day` 和 `night` 都属于浅色背景主题。
- 新增或修改 warning / success / danger / info 等语义色时，必须同时检查文字、背景、边框及透明度组合，不能仅凭 Tailwind token 名称判断可读性。浅色背景上的普通文字目标为 WCAG AA 对比度 `>= 4.5:1`，大号或粗体文字至少 `>= 3:1`。
- 使用新的 Tailwind 色阶前，先确认 `web/frontend/src/index.css` 是否为 `day` / `night` 提供了完整、可读的 theme override；若缺失，应补全共享 palette，不得只在单个组件写临时颜色补丁。
- UI 交付前必须在真实浏览器中切换并检查深色、浅色白天、浅色夜晚三种实际样式，至少覆盖 normal / hover / active / disabled，以及 alert、badge、table 等本次受影响状态；同时检查 browser console。
- When fixing theme colors, audit ALL color mappings in one pass before applying changes as one focused patch.

---

## 项目简介与产品原则

个人量化研究、回测与模拟盘平台，覆盖 **美股（S&P 500 / NASDAQ 100 / Russell 2000）** 与 **A 股分板块（沪深主板 / 创业板 / 科创板）** 日线波段策略。

- **Python 版本：3.12**（由 `uv` 管理，环境位于 `.venv/`）
- **Web 零券商依赖**：`web/server.py` 零 `ib_insync` 加载，100% 基于本地 Parquet 行情与 SQLite 账本运行。
- **不涉及期权，补数与回测严格去杠杆 ETF / 融资杠杆**：
  - 全系统不引入期权数据或逻辑；
  - 美股行情补齐与健康检查仅包含宽基指数（`SPY/QQQ/IWM/^VIX`）与 11 个行业 ETF，不包含 2X/3X 杠杆 ETF；
  - 回测「股票对比」仅做纯正股/宽基指数对比；「单股回测」严格纯现金 1x 正股（不含融资杠杆与逢跌加仓杠杆策略）；
  - 仅「风险监控 → 杠杆压力」保留作为全市场流动性/去杠杆观测面板。
- **`^VIX` 等波动率指数仅用于风险监控与风控熔断，严禁作为股票或交易标的**：
  - `^VIX`（含 `^VIX3M` 等 `^` 开头波动率指数）不可直接交易，不要当作股票或 ETF 处理；
  - 仅允许用于风险监控（风险温度计 / VIX 期限结构）、大盘熔断判定（`VIX_BRAKE_LEVEL`）及基础行情缓存维护；
  - **严禁**在任何回测（策略回测 / 单股回测）、选股扫描、模拟盘或实盘交易中将 `^VIX` 作为候选标的、买卖信号对象或下单标的。
- **行情补齐统一收口至「任务调度」页**：
  - 市场扫描、A 股选股、模拟持仓等业务页面仅读取本地 Parquet 缓存，不内嵌重复的联网补齐按钮，仅展示只读状态与跳转「任务调度」引导。

---

## 安装与启动

```bash
uv sync
cd web/frontend && pnpm install --frozen-lockfile && pnpm run build && cd ../..

# 生产模式（推荐）：FastAPI 托管前端 + API，http://localhost:3001（已在运行会自动先停再启）
./start_web.sh

# 开发模式：API 热重载 + Vite（代理 /api → 3001），http://localhost:5178
./start_web.sh --dev

# 停止服务
./stop_web.sh
```

`.env`（已加入 `.gitignore`）：
```ini
DB_PATH=data/quantrading.db
```

---

## Web UI 功能模块

| 模块 | URL | 说明 |
|------|-----|------|
| 策略实验室（多组合模拟盘） | `/` | 统一策略实验室 SQLite 账本（`lab_*` 表），支持美股/A 股多策略模拟组合并行对照（RS 动量 / A 股 RS / 周期轮动）、10% 恐慌子弹与弱市轻仓插件、历史预热与实盘收益隔离、持仓/止损监控、下日信号预览与成交 CSV 导出 |
| 回测 | `/backtest` | 3 Tab：**策略回测**（支持多美股池、2y/3y/5y 长周期、多层止损/精简 EMA21 出场模式、恐慌子弹插件、内嵌分年度/分季度稳健性表与历史记录管理）/ **单股回测**（纯现金 1x EMA21 补仓 vs RSMomentum / B&H）/ **股票对比**（多只正股或宽基指数累计收益、回撤与相关性对比） |
| 市场扫描 | `/scanner` | 纯本地美股多池因子扫描（SP500+NDX / SP500 / NDX / Russell2000 / 三池合并），零网络秒开，点击个股弹出共享 K 线与基本面详情 |
| A股量化 | `/cn` | 2 Tab：**策略回测** / **选股扫描**。沪深主板（±10%、100 股、HS300）、创业板（±20%、100 股、CYB）、科创板（±20%、200 股起步/100 股整数倍、KC50）三板块严格隔离，支持 RS 趋势动量、周期动能轮动与板块大盘温度风控，自动剔除 ST/*ST 与北交所 |
| 风险监控 | `/risk` | 3 Tab：风险总览 / 市场与组合（VIX 期限结构 + 本地模拟盘持仓相关性）/ 杠杆压力 |
| 任务调度 | `/scheduler` | **行情补齐与调度中心**：顶部集中展示美股核心池与 A 股三板块新鲜度（区分待补与停牌/退市保留旧档），支持一键补齐、实时日志查看、按进程组安全停止、按任务筛选历史记录与自定义任务增删 |
| 系统配置 | `/config` | 美股风控、止损、熔断、过滤、策略与 MSS 自适应参数实时修改（写入 SQLite `config_store` 并立即 `config.reload()`） |

---

## 任务调度与集中行情补齐机制

### 6 个核心预设任务（全部按北京时间按时间线排列）

| Task ID | 说明 | 默认 Cron（北京） | 命令 |
|---------|------|-------------------|------|
| `log_cleanup` | 清理 3 天前日志、超 3 个自然日执行记录与已下线任务孤儿记录（保护 `trading.log` / `server.log` 与 `running`） | `0 5 * * *` | `uv run --locked --no-dev python -m tools.clean_logs --days 3` |
| `data_update` | 美股行情补齐（SP500+NDX + 关键指数与行业 ETF + SPY 对照空洞检测） | `15 6 * * 2-6` | `uv run --locked --no-dev python -m core.data_store --universe sp500+ndx --include-key-etfs --check-gaps` |
| `risk_snapshot` | 风险快照预热（风险温度计 + 美股杠杆压力落盘，FINRA 月度 7 天缓存，「风险监控」页默认纯缓存秒开） | `25 6 * * 2-6` | `uv run --locked --no-dev python -m web.services.risk_svc --refresh` |
| `paper_trader` | 美股策略实验室所有运行中组合收盘后批量推进（纯本地复用 `06:15` 行情） | `30 6 * * 2-6` | `uv run --locked --no-dev python -m web.services.lab_svc --step --market us --no-update` |
| `cn_data_update` | A 股三板块行情补齐（主板/创业板/科创板 + 基准指数 + 空洞检测） | `35 15 * * 1-5` | `uv run --locked --no-dev python -m core.cn_data_store --board all --check-gaps` |
| `cn_paper_trader` | A 股策略实验室所有运行中组合收盘后批量推进（复用 `15:35` 行情） | `50 15 * * 1-5` | `uv run --locked --no-dev python -m web.services.lab_svc --step --market cn --no-update` |
| `data_health_check` | 美股全库深度健康检查与自动修复（每周巡检） | `30 7 * * 6` | `uv run --locked --no-dev python -m tools.data_health --fix --no-volume` |

### 关键可靠性设计
- **停服多日 & 中间空洞补齐**：
  - 美股（`core/data_store.py`）与 A 股（`core/cn_data_store.py`）均先更新基准指数（SPY / HS300 / CYB / KC50），再对照基准交易日历检测近一年中间缺失交易日空洞，连同尾部落后天数一次增量拉取补齐。
  - A 股历史正常停牌日经验证后记入 `data/.cn_known_gaps.json` 避免每次重复重拉；当日临时停牌的极少数标的记入 `data/.cn_sync_unfillable.json`（次个交易日自动失效），>30 天长期停牌/退市不触发 `needs_sync`。
- **调度器进程安全**：
  - 单实例文件锁 `data/.scheduler.lock` 防止多进程重复调度；
  - 运行期僵尸清理排除仍在运行中的活跃子进程（启动时才清理崩溃遗留记录），彻底避免长耗时补数任务被误标失败；
  - 同任务防重触发；支持按进程组（`start_new_session=True` + `os.killpg`）安全取消；数据类任务结束后自动失效 Web 主进程内存扫描缓存。

---

## 核心策略与架构要点

### 美股 RS 动量策略（客观严格单路）
- 核心文件：`strategies/rs_momentum.py`、`web/services/paper_portfolio_svc.py`、`tests/backtest_rs.py`
- 5 个买入条件：`rs_score`（63 日跑赢 SPY）+ `breakout`（接近/突破 50 日高点）+ `volume_surge`（量能放大）+ `drawdown_filter`（距 52 周高点回撤不超限）+ `trend_filter`（趋势多头）。
- 严格采用 **T 日收盘信号 → T+1 开盘撮合**，杜绝前瞻偏差；支持大盘熔断（SPY / VIX / 市场宽度）、多层止损（固定硬止损 / ATR 自适应 / 分级移动止损 / RS 衰退 / 时间止损 / EMA 破位）与 MSS 市场强度自适应。
- 因子注册表（`strategies/factors/registry.py`）保留 8 个生产技术因子；基本面快照由 `core.universe.get_stock_info` 提供展示与过滤。

### 美股单股回测（纯现金 1x）
- 核心文件：`strategies/ema_pullback.py`、`web/services/single_backtest_svc.py`、`web/frontend/src/pages/SingleBacktest.tsx`
- 对照曲线：`ema_pullback`（EMA21 补仓）/ `rs_only`（RSMomentum）/ `buy_hold_base`（同底仓 B&H）/ `buy_hold`（满仓 B&H）/ SPY，严格纯现金 1x，不支持融资杠杆。

### A 股分板块量化（三池严格隔离）
- 核心文件：`core/cn_market.py`、`core/cn_universe.py`、`core/cn_data_store.py`、`core/cn_regime.py`、`core/cn_backtest.py`、`strategies/cn_rs_momentum.py`、`strategies/cn_rotation.py`
- 三板块独立数据、独立基准、独立参数预设（主板 ±10% / 创业板 ±20% / 科创板 ±20% 且 200 股起步 100 股整数倍），严格模拟 T+1、一字涨跌停拦截、双向佣金与卖出印花税。
- `core/cn_data_store.py` 将国内行情域名追加到 `no_proxy/NO_PROXY`（不影响美股代理），并对 sina 接口使用 `_sina_lock` 串行化防止 `py_mini_racer` 线程竞争。

---

## 项目目录结构

```text
# ── 根目录入口 ────────────────────────────────────────────
config.py                  # 统一配置：.env + SQLite config_store（reload() 热刷新）
start_web.sh               # Web UI 启动脚本
sp500_scanner.py           # 可选 CLI：美股 RS 收盘扫描
auto_trader.py             # 可选 CLI：IB Gateway 自动下单
confirm_fills.py           # 可选 CLI：IB 成交确认与对账

# ── 核心基础设施 core/ ────────────────────────────────────
core/
  engine/                  # 统一日线组合推进引擎（runner / plugins / market_rules / types）
  lab_db.py                # SQLite 策略实验室账本：lab_portfolios / lab_positions / lab_trades / lab_snapshots
  data_store.py            # 美股 Parquet 本地存储（yfinance，增量+空洞补齐+盘中截断）
  cn_data_store.py         # A 股 Parquet 本地存储（akshare，前复权+空洞记忆+盘中截断）
  universe.py              # 美股成分股池与基本面信息缓存
  cn_universe.py           # A 股三板块成分池与名称缓存
  market_calendar.py       # 美股 NYSE 交易日历（2025-2027）与收盘界定
  cn_market.py             # A 股三板块制度、涨跌停/手数/税费与收盘界定
  cn_regime.py             # A 股板块大盘温度与急跌熔断
  cn_backtest.py           # A 股分板块日线回测引擎
  market_regime.py         # 美股 MSS 市场强度评分
  pool_policy.py           # 客观股票池规范
  database.py              # SQLite：scheduled_tasks / task_runs / config_store / orders
  earnings.py              # 美股财报日期查询与回避
  stock_news.py            # SEC 公告 / 分析师数据 / 新闻
  insider.py               # OpenInsider 内幕买入缓存
  connection.py / trading.py / account.py / ibkr_data_store.py  # 仅可选 CLI 使用
  logger.py / fmt.py       # 日志与终端格式化

# ── 策略层 strategies/ ────────────────────────────────────
strategies/
  registry.py              # 策略与插件注册中心（StrategyPlugin / EngineBundle）
  base.py / rs_momentum.py / dynamic_factor.py / ema_pullback.py
  cn_rs_momentum.py / cn_rotation.py
  factors/                 # registry.py + 8 个生产技术因子

# ── 运维与校验 tools/ ─────────────────────────────────────
tools/
  data_health.py           # 美股全库缓存健康检查与自动修复
  clean_logs.py            # 过期日志、超期 task_runs 与孤儿记录清理
  check_cache.py           # 本地缓存快速校验
  compare_data.py          # yfinance vs IBKR 数据比对

# ── Web 层 web/ ───────────────────────────────────────────
web/
  server.py                # FastAPI 入口（端口 3001，零 ib_insync）
  models.py                # Pydantic 模型
  api/                     # lab / factors / backtest / single_backtest / comparison / cn / risk / leverage / scheduler / config
  services/                # 对应业务服务层（lab_svc / scheduler_svc / data_sync_svc / cn_sync_svc / cn_scan_svc / cn_backtest_svc / factor_svc / backtest_svc / single_backtest_svc / comparison_svc / risk_svc / leverage_monitor_svc）
  frontend/                # React + TypeScript + Vite + ECharts + Tailwind
    src/pages/             # StrategyLab / BacktestHub / Backtest / SingleBacktest / Comparison / MarketScan / CNQuantHub / CNBacktest / CNScanner / RiskMonitor / LeverageMonitor / Scheduler / Config
    dist/                  # 生产构建产物（FastAPI 静态托管）
```

---

## 常用测试与验证

```bash
# 运行核心离线单元测试
uv run pytest tests/test_scheduler_data_backfill.py tests/test_data_store_integrity.py tests/test_data_freshness_sync.py tests/test_cn_backtest.py tests/test_paper_portfolio_svc.py tests/test_risk_dashboard.py tests/test_leverage_monitor_svc.py

# 前端类型检查与生产构建
cd web/frontend && pnpm run build
```
