---
name: ths-finance-agent
description: AI+金融投顾助手（同花顺行情）。数据源为同花顺官方 Financial-API（需 HITHINK_FINANCE_API_KEY）优先、公开日 K 接口兜底；获取 A 股日 K 并计算 KDJ、MACD、RSI、均线，输出自选池扫描评分、单股诊断、每日复盘与策略回测，另提供本地网页版对话助手。当用户问 A 股行情、技术指标、自选股扫描/复盘、KDJ/MACD 信号或策略回测时使用。
---

# 同花顺 AI 投顾助手（Agent Skill）

把用户的自然语言请求接成固定流程：取数、算指标、按规则评分，再出报告或跑回测。命令行和本地网页版用的是同一套代码。

## 何时使用

- 用户问「贵州茅台/600519 现在技术面怎么样」「帮我看下这三只票」
- 用户说「扫描我的自选股」「今天行情复盘」「KDJ/MACD 有没有金叉」
- 用户想「回测 MACD 金叉 / KDJ+MACD 共振规则」
- 用户想在浏览器里用对话式投顾助手（网页版）

不适用：港股、美股、BTC、黄金、分钟级行情、财报明细、新闻公告、自动下单。估值只有 PE/PB/PS 快照，没有历史分位。

## 运行方式

脚本在 `D:/work/个人/ths-finance-agent`，只用标准库，用宿主注入的 `$TENCENT_DOCX_PYTHON` 或 `python` 执行。

```bash
cd "D:/work/个人/ths-finance-agent"
python app.py                                           # 启动网页版 http://127.0.0.1:8770
python agent.py scan                                    # 自选池扫描（8只，评分降序）
python agent.py analyze 600519                          # 单股诊断（可传 600519/600519.SH/sz000858）
python agent.py report                                  # 每日复盘（温度/重点观察/风险清单）
python agent.py backtest                                # 近1200交易日回测（MACD金叉 vs KDJ+MACD共振）
python agent.py calibrate                               # 评分有效性校准（5日/20日分组收益）
python agent.py selftest                                # 6 项离线自检
python evals/run_eval.py                                # 14 道 Agent 评测题（需模型 Key）
python agent.py analyze 600519 --provider official      # 强制官方接口
python agent.py scan --symbols 600519,300750 --refresh
```

- 数据源：`auto`（默认）下，有 `HITHINK_FINANCE_API_KEY` 就走官方 Financial-API，官方调用失败自动降级到公开日 K 接口并写明原因；没 Key 直接用公开日 K 接口。`THS_PROVIDER=official|public` 可以强制指定。用户明确要求用官方数据但没配 Key 时，直接说「未配置 HITHINK_FINANCE_API_KEY」，不要假装走的是官方接口。
- Key 配置：在项目根目录 `.env` 里写 `HITHINK_FINANCE_API_KEY=...`（格式见 `.env.example`），或者用环境变量。页面上只显示脱敏提示。
- 标的识别与自选池：任意 A 股名称会先用官方检索解析成代码，再取数评分；自选池可在网页侧边栏搜索添加、点 × 移除，也可以在对话里说「把恒宝股份加入自选」「从自选股删除恒宝股份」，改动写回 `watchlist.json`。
- 增强数据（仅官方通道）：估值快照（PE/PB/PS/PCF）和相对沪深 300 的 5 日、20 日超额；公开兜底时这两块留空并注明原因。
- 操作框架：每份诊断附带条件式的观察要点、失效条件、仓位纪律，价位来自当日均线与 20 日支撑压力；持仓档案存在 `data/profile.json`（不入库），有持仓时补浮动盈亏和距止损距离。
- Agent 模式：配置 `LLM_API_KEY` 后（实测智谱 `glm-4-flash` 稳定，`LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4`），对话走 `llm_agent.py` 的工具调用循环（工具：`search_stock`、`analyze_stock`、`compare_stocks`、`scan_watchlist`、`get_daily_report`、`backtest_strategies`、`get_watchlist`、`add_watchlist`、`remove_watchlist`、`get_user_profile`、`set_holding`、`remove_holding`、`score_calibration`）。模型只负责规划与解释，数字全部来自工具；可用 `LLM_MODEL_STRONG` 给复杂任务单独配强模型；回答出现「建议加仓、可以买入、清仓、必涨」这类表述时会被 `compliance_scan()` 标出并提示；未配置或调用失败时退回规则路由。
- 输出：CLI 把 Markdown 报告写到 `outputs/`；网页版直接渲染评分环、K 线图、指标卡片和明细表。
- 网页版接口：`GET /`、`GET /api/status`、`GET /api/search?q=`、`POST /api/chat`、`POST /api/analyze`、`POST /api/scan`、`POST /api/report`、`POST /api/backtest`，另外支持 `/?q=分析贵州茅台` 直达提问。

## 自然语言路由

| 用户意图 | 网页版 | CLI 命令 | 回复结构 |
|---|---|---|---|
| 看某只票 | `POST /api/analyze` 或对话 | `analyze <代码>` | 结论速览（评分/评级/信号）→ 指标依据（趋势/MACD/KDJ/RSI/量能）→ 风险提示 |
| 扫一遍关注列表 | 对话「扫描我的自选股」 | `scan` | 按评分排序的表格 + 统计 + 风险清单 |
| 今日复盘/市场温度 | 对话「今天行情复盘」 | `report` | 自选池涨跌家数 + 评分前 2 重点观察 + 风险清单 |
| 策略回测 | 对话「回测 MACD 金叉策略」 | `backtest` | 样本口径 + 汇总（平均年化/回撤/跑赢比例）+ 结论与局限 |
| 增删自选 | 侧边栏输入框，或对话「把恒宝股份加入自选」 | 改 `watchlist.json` | 返回更新后的自选池，下一步扫描直接生效 |
| 评分准不准 | 对话「这套评分到底准不准」 | `calibrate` | 分档样本数、5 日/20 日平均收益与胜率、强弱价差和结论 |
| 我的持仓 | 对话「我持有 100 股贵州茅台，成本 1400，止损 1300」 | 改 `data/profile.json` | 持仓表（数量、成本、止损），诊断里带浮动盈亏 |

## 表达纪律

1. 先说数据日期和来源，比如「数据截至 2026-12-24 收盘，来源同花顺官方 Financial-API」。不要假装是实时数据。
2. 分清事实和判断。指标数值、评分是规则算出来的；「偏强」「偏弱」只是规则标签，不是涨跌预测。
3. 不荐股、不承诺收益、不给确定买卖点。用「观察」「风险」「需结合基本面、大盘和仓位」这类说法。
4. 只用报告里真实出现的数字，不编价格、指标、收益或新闻。抓取失败或没有数据就直说；官方接口不提供换手率，就写「接口未提供」。
5. 回测结论照实说：写清手续费假设、只做多、样本范围和局限，不把年化说成未来收益，结论要和跑赢组数对得上。评分校准同理：区分度弱就直说，不粉饰。
6. 涉及操作问题时只陈述条件和失效价位，不出现「建议加仓、可以买入、卖出、清仓、抄底」这类倾向性指令，不说必涨必跌。
7. 仅用于个人学习研究。

## 核心口径

- MACD(12,26,9)：EMA12-EMA26=DIF；DEA=EMA(DIF,9)；柱=2×(DIF-DEA)。
- KDJ(9,3,3)：RSV=(C-LLV9)/(HHV9-LLV9)×100；K=2/3·Kprev+1/3·RSV；D=2/3·Dprev+1/3·K；J=3K-2D。
- 评分（0 到 100）：趋势结构 30 + MACD 25 + KDJ 20 + RSI 10 + 量能 15；≥75 强势关注、≥60 偏多观察、≥45 中性、≥30 偏弱、<30 弱势回避。
- 回测：信号按当日收盘计算，**次日开盘成交**；单边费率 0.06%；只做多、满仓单标的；不含涨跌停、停牌、税费细节。
- 官方日 K 取 `interval=1d&adjust=forward`（前复权，近 6 年窗口后截取近 1200 根）；公开接口用日 K 默认口径。
- 盘中口径：15:05 前剔除当日未收盘 K 线，按上一交易日收盘计算；收盘后保留当日完整 K 线。
- 评分校准口径：当日收盘评分对应之后 5 日、20 日收盘收益，不扣成本；样本为自选池 8 只近 1200 个交易日。2026-12-28 结果：9120 个样本，强势关注组 20 日平均 +0.30%（胜率 43.1%），弱势回避组 +0.36%（46.8%），价差 -0.06 个百分点，日线级别几乎没有区分度。
- 官方估值接口 `/api/a-share/valuations/snapshot` 返回 PE(TTM/MRQ)、PB、PS、PCF，负值原样保留；指数基准为沪深 300（000300.SH）。
