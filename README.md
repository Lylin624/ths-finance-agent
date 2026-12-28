# 同花顺 AI 投顾助手

个人做的一个 A 股技术面研究工具。说一句话或者点一下，就能拿到单股诊断、自选池扫描、每日复盘和策略回测。行情从同花顺接口取，指标和评分由脚本现算，报告里每个数字都能对上口径。

两种用法，共用同一套取数、指标、评分和回测代码：

- **网页版**（`app.py` + `web/index.html`）：在浏览器里对话，产出评分环、日 K 图、指标卡片、风险清单和回测表。
- **命令行 + Agent Skill**（`agent.py` + `SKILL.md`）：在终端里跑同样的四个任务，Markdown 报告存到 `outputs/`；也可以作为 WorkBuddy 用户级 Skill，用自然语言触发。

> 只用于个人学习研究，不构成投资建议，不接自动交易。评分是规则算出来的，不代表涨跌预测。

**在线演示**：<https://ths-ai-advisor.app.workbuddy.host/?sharecode=5PEVWEZASX>
演示环境跑在云端沙箱里，访问同花顺公开接口会被拦（HTTP 403）。实时取数失败时，工具会退回到项目自带的缓存快照，页面上也会标「历史缓存快照（非实时）」。想看实时数据，在本机运行，或者配好官方 API Key 后重新部署。

## 核心能力

| 模块 | 说明 |
|---|---|
| 数据适配层 `ths_client.py` | 官方 Financial-API 优先（需 `HITHINK_FINANCE_API_KEY`），没配 Key 或调用失败时降级到公开日 K 接口；规整 600519 / 600519.SH / sh600519 这几种写法；当日缓存；失败退避重试；盘中自动剔除未收盘 K 线 |
| 官方接口接入 | `GET /api/a-share/prices/historical`（日 K，前复权）、`GET /api/a-share/prices/snapshot`（快照）、`GET /api/meta/tickers/search`（标的检索） |
| 指标引擎 `indicators.py` | MA5/10/20/60、EMA、MACD(12,26,9)、KDJ(9,3,3)、RSI14、5 日均量 |
| 评分策略 `strategy.py` | 趋势 30 + MACD 25 + KDJ 20 + RSI 10 + 量能 15 = 0 到 100 分；输出加减分理由、信号（金叉/死叉/均线排列/放量）和风险（超买/超卖/跌破 MA20） |
| 回测 `backtest.py` | 只用截至信号日收盘的数据，**次日开盘成交**，避免前视；只做多；单边费率 0.06%；输出胜率、累计收益、年化、最大回撤和买入持有对比 |
| 网页服务 `app.py` | 纯 Python 标准库 HTTP 服务，加一层自然语言路由（`/api/chat`、`/api/analyze`、`/api/scan`、`/api/report`、`/api/backtest`、`/api/search`、`/api/status`） |
| 网页前端 `web/index.html` | 单页应用，不依赖外部资源；日 K 线、MA5/MA20、成交量和 20 日支撑压力都用 SVG 画；支持 `?q=分析贵州茅台` 直达提问 |
| 自选池管理 | 网页侧边栏可搜索代码或名称添加、鼠标悬停点 × 移除；也可以对话说「把恒宝股份加入自选」「从自选股删除恒宝股份」，改动写回 `watchlist.json`，下一轮扫描和复盘直接生效 |
| LLM Agent `llm_agent.py` | OpenAI 兼容的 chat completions 工具调用循环。配置 `LLM_API_KEY` 后，对话先由模型规划要调哪些工具（检索标的、单股诊断、多股对比、扫描、复盘、回测、增删自选），再把工具返回的真实数据写成回答；没配 Key 或模型报错时退回规则路由 |
| 命令行 `agent.py` | `scan` / `analyze` / `report` / `backtest` / `selftest`；`--provider auto\|official\|public` |
| 自检 `selftest.py` | 5 项离线校验：指标窗口与恒等式、JSONP 解析、信号次日成交无前视、官方 K 线映射到指标评分的全链路、自然语言抠出股票名 |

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
   │               MA/MACD     0 到 100 评分 次日开盘成交
   │               KDJ/RSI     信号/风险     基准对比
   ├── official：同花顺官方 Financial-API（fuyao.aicubes.cn，需 API Key）
   └── public  ：同花顺公开日 K 接口（d.10jqka.com.cn，免 Key，兜底）
              ▼
   web 页面渲染  /  outputs/*.md + *.json
```

## 快速开始

只用 Python 标准库，不用装第三方包（Python 3.10 以上，本机跑的是 3.13）。

### 1. 配置官方 API Key（可选）

去 `https://fuyao.aicubes.cn/admin/` 申请 API Key，写进项目根目录的 `.env`（格式见 `.env.example`，`.gitignore` 已经忽略了 `.env`）：

```ini
HITHINK_FINANCE_API_KEY=你的Key
THS_PROVIDER=auto
```

- `auto`（默认）：配了 Key 就走官方接口，官方调用失败自动降级到公开接口，并在页面或报告里写明原因；没配 Key 直接用公开接口。
- `official` / `public`：强制指定数据源。也可以用同名环境变量覆盖。
- 还支持写进 `data/credentials.json`：`{"api_key": "..."}`。
- Key 不会写进代码、日志或页面，页面上只显示脱敏提示（前 3 位加后 3 位）。

### 2. 启动网页版

```bash
cd D:/work/个人/ths-finance-agent
python app.py                 # 默认 http://127.0.0.1:8770
python app.py --port 8780     # 换端口
```

打开浏览器访问 `http://127.0.0.1:8770`：

- 左侧边栏是数据源状态、功能入口和自选观察池。点个股直接诊断，点「刷新」会忽略当日缓存重新取数；自选池下方的输入框可以搜代码或名称添加，鼠标移到条目上点 × 移除。
- 主区域可以打字提问，也可以点快捷指令或能力卡片。`http://127.0.0.1:8770/?q=扫描我的自选股` 这类链接能直接触发对应任务。
- 能识别的说法：`分析贵州茅台`、`恒宝股份今天的走势怎么样`（任意 A 股名称会先走官方检索解析成代码）、`600519 技术面怎么样`、`把恒宝股份加入自选`、`从自选股删除恒宝股份`、`扫描我的自选股`、`今天行情复盘`、`回测 MACD 金叉策略`。

### 3. 命令行 / Skill

```bash
python agent.py selftest                         # 5 项离线自检
python agent.py analyze 600519                   # 单股诊断
python agent.py scan                             # 自选池扫描
python agent.py report                           # 每日复盘
python agent.py backtest                         # 16 组历史回测
python agent.py analyze 600519 --provider official   # 强制官方接口（缺 Key 会明确报错）
```

自选池在 `watchlist.json` 里改；`--symbols 600519,300750` 可以临时覆盖；`--refresh` 忽略当日缓存。Markdown 报告写到 `outputs/`。

### 4. 接入 LLM Agent（可选）

在 `.env` 里补上 OpenAI 兼容的模型配置（默认按 DeepSeek 填，换其他家只改 `LLM_BASE_URL` 和 `LLM_MODEL`）：

```ini
LLM_API_KEY=你的模型Key
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
```

配好后刷新页面，左侧「模型」一行会显示模型名，对话交给 Agent：模型负责理解意图、决定调哪个工具和组织语言，价格、指标、评分、回测这些数字全部由 `agent_tool_exec()` 里的确定性工具算出来。可以问「恒宝股份和比亚迪今天谁更强」「把恒宝股份加入自选后再看看它最近走势」这类需要多步工具调用的问题。没配 `LLM_API_KEY` 或模型请求失败时，会自动退回规则路由，并在回复开头说明原因。

实测智谱 BigModel 时，`glm-4.7-flash` 在晚上高峰会超时或返回 429，换成 `glm-4-flash` 后稳定可用（单轮 3 到 9 秒）。所以用智谱的话建议 `LLM_MODEL=glm-4-flash`，`LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4`。

## 数据源说明

| | 官方 Financial-API（优先） | 公开日 K 接口（兜底） |
|---|---|---|
| 鉴权 | `X-api-key`，需要 Key | 免 Key |
| 日 K | `/api/a-share/prices/historical`，`interval=1d`、`adjust=forward`，单次窗口不超过 10 年 | `d.10jqka.com.cn/v6/line/.../last1200.js`（JSONP） |
| 字段 | 日期、开高低收、成交量（股）、成交额；**不返回换手率** | 日期、开高低收、成交量、成交额、**换手率**、名称 |
| 名称 | 走 `/api/meta/tickers/search` 解析并缓存 | 随日 K 返回 |
| 快照 | `/api/a-share/prices/snapshot`（`official_snapshot()` 可调用） | 无 |
| 错误处理 | 按业务码给出提示（2003 Key 无效、2004 未授权、4001 限流、5xx 退避重试） | 最多 5 次退避重试；全失败时回退到该标的最新本地缓存快照，并标成非实时 |

- 两套数据各有当日缓存：`data/cache/official_*.json` 和 `data/cache/{SH|SZ}*_*.json`，互不覆盖。
- 统一的处理口径：15:05 前抓取时，如果接口带回了当日未收盘的 K 线，就把它剔掉，按上一交易日收盘价计算；15:05 之后保留当日的完整 K 线。
- 官方历史 K 线没有换手率，页面和报告里写「接口未提供」，不补零。

## 验证记录（2026-12-25）

- 自检：`python selftest.py` 5 项全过。`test_official_mapping` 覆盖官方 `historical` 返回 → 内部日 K → 指标 → 评分整条链路，换手率缺失不会报错；`test_nl_keyword` 校验从整句里正确抠出股票名。
- 官方通道：配好 `.env` 后实测通过。600519 用官方 `historical`（前复权）取回 1199 根日 K（2022-01-13 至 2026-12-24），收盘 1526.75、评分 54，和公开接口一致；8 只自选池官方取数 8/8 成功，评分与公开接口完全相同；16 组回测平均年化 +5.04%，平均最大回撤 -29.45%，跑赢 10/16（公开接口是 +5.13%、-29.35%、10/16，差别来自两边复权口径不同）。官方接口不返回换手率，页面显示「接口未提供」。
- 任意名称识别：输入「恒宝股份今天的走势怎么样」，官方检索解析为 002104.SZ，取到 2026-12-25 收盘 13.43（+9.99%），评分 81（强势关注），同时提示 KDJ 超买（J=110.2）风险；对话里把恒宝股份加入自选后共 9 只并扫描成功，删除后恢复 8 只。
- LLM Agent：2026-12-28 用智谱 `glm-4-flash` 真模型实测通过。多股对比「恒宝股份和比亚迪今天谁更强」走了 3 次工具调用（检索恒宝股份、检索比亚迪、多股对比），回答与对比卡片一致（2026-12-28 收盘：恒宝股份 12.45、-7.30%、评分 58 中性；比亚迪 73.35、-1.81%、评分 20 弱势回避）；单股诊断走了检索加诊断两步；对话里加入、删除恒宝股份都正确改写了 `watchlist.json`，人数按工具返回的 `count` 字段回答（9 只、8 只）。
- 公开兜底通道真实运行（数据截至 2026-12-24 收盘，盘中 12-25 的未收盘 K 线已剔除）：
  - 扫描：8 只全部取到，评分 4 到 61 分，平均 32.1。招商银行 61 分（偏多观察），贵州茅台 54 分，美的集团 49 分，宁德时代 26 分，中国平安 23 分，五粮液 20 分，比亚迪 20 分，东方财富 4 分（弱势回避）。
  - 回测：8 只 × 2 个策略共 16 组，近 1200 个交易日，单边费率 0.06%，信号次日开盘成交。平均年化 +5.13%，平均最大回撤 -29.35%，跑赢买入持有 10/16。结果分化明显、回撤偏大，不能稳定跑赢基准，所以我把它定位成观察和纪律辅助工具。

## 局限与下一步

- 只看沪深 A 股日线。港股、美股、BTC、黄金、分钟级行情、财务估值和新闻公告都没做，也不接自动交易。
- 评分是固定参数的可解释规则，没有做参数敏感性分析、滚动样本外验证和评测集。
- 回测按单标的满仓、只做多，没有考虑涨跌停买不进卖不出、停牌、税费和流动性冲击。
- 接下来想做三件事：配好官方 Key 后把官方通道实测一遍，并和公开接口交叉核对；加上估值、基本面过滤；补一套自然语言路由的评测集。

## 数据与合规

- 仓库里没有账号 Cookie、API Key 或个人信息。别把 Key 写进代码或提交到 Git，`.env` 和 `data/credentials.json` 已经在 `.gitignore` 里。
- 用官方接口要遵守同花顺金融数据服务的账号权限、频率和额度限制。公开接口只做低频、本地缓存和个人研究，可能被限流或改版，不保证一直可用。
- 不荐股、不代客理财、不自动下单。回测没算进去的成本、滑点、停牌、涨跌停等限制一样存在，历史成绩不代表未来。
