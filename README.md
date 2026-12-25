# 同花顺 AI 投顾助手

一个可复现的 **AI + 金融** 个人项目：把看盘、复盘里的取数、算指标、筛信号、写报告，收敛成一条「自然语言 → 确定性计算 → 可解释报告」的工作流。

两种交付形态共用同一套引擎：

- **网页版投顾助手**（`app.py` + `web/index.html`）：浏览器打开即用，对话式完成单股诊断 / 自选池扫描 / 每日复盘 / 策略回测，输出评分环、K 线图、指标卡片、风险清单与回测表。
- **命令行 + Agent Skill**（`agent.py` + `SKILL.md`）：同一套能力以 CLI 命令和 WorkBuddy 用户级 Skill 提供，报告落盘到 `outputs/`。

> 仅用于个人学习与研究，不构成投资建议，不提供自动交易；评分是规则计算结果，不是涨跌预测。

**在线演示（云端部署）**：<https://ths-ai-advisor.app.workbuddy.host/?sharecode=5PEVWEZASX>
云端沙箱访问同花顺公开接口会被拦截（HTTP 403），实时取数失败时会自动回退到项目内的缓存快照并在页面明确标注「历史缓存快照（非实时）」；需要完整实时取数请在本地运行，或配置官方 API Key 后重新部署。

## 核心能力

| 模块 | 说明 |
|---|---|
| 数据适配层 `ths_client.py` | 官方 Financial-API 优先（需 `HITHINK_FINANCE_API_KEY`），未配置或调用失败时降级公开日 K 接口；代码规整（600519 / 600519.SH / sh600519）；当日缓存；失败退避重试；盘中自动剔除未收盘 K 线 |
| 官方接口接入 | `GET /api/a-share/prices/historical`（日 K，前复权）、`GET /api/a-share/prices/snapshot`（快照）、`GET /api/meta/tickers/search`（标的检索） |
| 指标引擎 `indicators.py` | MA5/10/20/60、EMA、MACD(12,26,9)、KDJ(9,3,3)、RSI14、5 日均量 |
| 评分策略 `strategy.py` | 趋势 30 + MACD 25 + KDJ 20 + RSI 10 + 量能 15 = 0–100 分；输出加减分理由、信号（金叉/死叉/均线排列/放量）与风险（超买/超卖/跌破 MA20） |
| 回测 `backtest.py` | 只用截至信号日收盘的数据、**次日开盘成交**（无前视）；仅做多；单边费率 0.06%；输出胜率/累计/年化/最大回撤/买入持有对比 |
| 网页服务 `app.py` | 纯 Python 标准库 HTTP 服务 + 自然语言路由（`/api/chat`、`/api/analyze`、`/api/scan`、`/api/report`、`/api/backtest`、`/api/search`、`/api/status`） |
| 网页前端 `web/index.html` | 单页应用，零外部依赖；纯 SVG 绘制日 K 线（MA5/MA20/成交量/20 日支撑压力）；支持 `?q=分析贵州茅台` 直达提问 |
| 命令行 `agent.py` | `scan` / `analyze` / `report` / `backtest` / `selftest`；`--provider auto\|official\|public` |
| 自检 `selftest.py` | 4 项离线校验：指标窗口与恒等式、JSONP 解析、信号次日成交无前视、官方 K 线映射到指标评分的全链路 |

## 架构

```
用户（网页对话 / CLI / Agent Skill）
              │  自然语言路由（app.py route_message / SKILL.md）
              ▼
        app.py  /  agent.py
              │
   ┌──────────┼──────────────┬──────────────┐
   ▼          ▼              ▼              ▼
ths_client.py  indicators.py  strategy.py  backtest.py
   │               MA/MACD     0–100 评分    次日开盘成交
   │               KDJ/RSI     信号/风险     基准对比
   ├── official：同花顺官方 Financial-API（fuyao.aicubes.cn，需 API Key）
   └── public  ：同花顺公开日 K 接口（d.10jqka.com.cn，免 Key，兜底）
              ▼
   web 页面渲染  /  outputs/*.md + *.json
```

## 快速开始

纯 Python 标准库，无第三方依赖（Python 3.10+，实测环境 Python 3.13）。

### 1. 配置官方 API Key（可选但推荐）

在 `https://fuyao.aicubes.cn/admin/` 获取 API Key，写入项目根目录的 `.env`（参考 `.env.example`，已被 `.gitignore` 忽略）：

```ini
HITHINK_FINANCE_API_KEY=你的Key
THS_PROVIDER=auto
```

- `auto`（默认）：配置了 Key → 走官方接口；官方失败 → 自动降级公开接口并在页面/报告标注原因。未配置 Key → 直接走公开接口。
- `official` / `public`：强制指定数据源。也可用同名环境变量覆盖。
- 也支持写入 `data/credentials.json`：`{"api_key": "..."}`。
- Key 不会写入代码、日志或页面；页面只显示脱敏提示（前 3 位 + 后 3 位）。

### 2. 启动网页版

```bash
cd D:/work/个人/ths-finance-agent
python app.py                 # 默认 http://127.0.0.1:8770
python app.py --port 8780     # 换端口
```

打开浏览器访问 `http://127.0.0.1:8770`：
- 左侧：数据源状态、功能入口、自选观察池（点击个股直接诊断，「刷新」忽略当日缓存重新取数）。
- 主区：对话输入或点击快捷指令/能力卡片；支持 `http://127.0.0.1:8770/?q=扫描我的自选股` 这类直达链接。
- 可识别的自然语言：`分析贵州茅台`、`600519 技术面怎么样`、`扫描我的自选股`、`今天行情复盘`、`回测 MACD 金叉策略`。

### 3. 命令行 / Skill

```bash
python agent.py selftest                         # 4 项离线自检
python agent.py analyze 600519                   # 单股诊断
python agent.py scan                             # 自选池扫描
python agent.py report                           # 每日复盘
python agent.py backtest                         # 16 组历史回测
python agent.py analyze 600519 --provider official   # 强制官方接口（缺 Key 会明确报错）
```

`watchlist.json` 可自定义自选池；`--symbols 600519,300750` 可临时覆盖；`--refresh` 忽略当日缓存。Markdown 报告写入 `outputs/`。

## 数据源说明

| | 官方 Financial-API（优先） | 公开日 K 接口（兜底） |
|---|---|---|
| 鉴权 | `X-api-key`，需 Key | 免 Key |
| 日 K | `/api/a-share/prices/historical`，`interval=1d`、`adjust=forward`，单次 ≤10 年窗口 | `d.10jqka.com.cn/v6/line/.../last1200.js`（JSONP） |
| 字段 | 日期、开高低收、成交量（股）、成交额；**不返回换手率** | 日期、开高低收、成交量、成交额、**换手率**、名称 |
| 名称 | 走 `/api/meta/tickers/search` 解析并缓存 | 随日 K 返回 |
| 快照 | `/api/a-share/prices/snapshot`（`official_snapshot()` 可调用） | — |
| 错误处理 | 按业务码给出提示（2003 Key 无效、2004 未授权、4001 限流、5xx 退避重试） | 最多 5 次退避重试 |

- 两套数据都带当日缓存：`data/cache/official_*.json` 与 `data/cache/{SH|SZ}*_*.json`，互不覆盖。
- 统一口径：当日 15:00 前抓取时，如接口返回当日未收盘 K 线则剔除，按上一交易日收盘口径计算。
- 官方历史 K 线不含换手率，页面/报告显示「—（接口未提供）」，不补零。

## 验证记录（2026-12-25）

- **自检**：`python selftest.py` 4/4 PASS，含新增 `test_official_mapping`（官方 `historical` item[] → 内部日 K → 指标 → 评分，换手率缺失不报错）。
- **官方通道**：截至本记录时本地未配置 `HITHINK_FINANCE_API_KEY`，官方接口**尚未完成真实取数验证**；已验证的是：离线映射单测通过、无 Key 时 `--provider official` 明确报错、强制无效 Key 时 `auto` 模式自动降级公开接口并记录 `fallback_reason`。
- **公开兜底通道真实运行**（数据截至 2026-12-24 收盘，盘中 12-25 未收盘 K 线已剔除）：
  - 扫描：8/8 取数成功；评分 4–61，平均 32.1；招商银行 61 分（偏多观察）、贵州茅台 54 分、美的集团 49 分、宁德时代 26 分、中国平安 23 分、五粮液 20 分、比亚迪 20 分、东方财富 4 分（弱势回避）。
  - 回测（8 只 × 2 策略 = 16 组，近 1200 个交易日，单边费率 0.06%，次日开盘成交）：平均年化 +5.13%，平均最大回撤 -29.35%，跑赢买入持有 10/16。结论：样本分化明显、回撤大，不能稳定战胜基准，应定位为观察与纪律辅助。

## 局限与下一步

- 仅沪深 A 股日线；不支持港股/美股/BTC/黄金、分钟级行情、财务估值与新闻公告；未接入自动交易。
- 评分是固定参数的可解释规则基线，未做参数敏感性、滚动样本外验证与评测集。
- 回测为单标的满仓、仅做多，未建模涨跌停无法成交、停牌、税费与流动性冲击。
- 下一步：配置官方 Key 后完成官方通道实测与双源交叉校验；补充估值/基本面过滤与自然语言路由评测集。

## 数据与合规

- 本项目不包含任何账号 Cookie、API Key 或个人隐私数据；请勿把 Key 写入代码或提交到 Git（`.env`、`data/credentials.json` 已忽略）。
- 官方接口使用需遵守同花顺金融数据服务的账号权限、频率与额度限制；公开接口仅做低频、本地缓存、个人研究，可能限流或变更，不保证持续可用。
- 不提供荐股、代客理财、自动下单；任何回测均有成本、滑点、停牌、涨跌停等未建模局限，历史表现不代表未来。
