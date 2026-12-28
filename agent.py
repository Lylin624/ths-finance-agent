#!/usr/bin/env python3
"""同花顺 AI 投研 Agent Skill（命令行入口）。

用法：
  python agent.py scan                 # 扫描自选股，输出评分表 + 风险信号
  python agent.py analyze 600519       # 单股诊断（KDJ/MACD/RSI/均线）
  python agent.py report               # 生成当日 AI+金融复盘报告
  python agent.py backtest             # 真实历史数据回测（MACD 金叉 vs KDJ+MACD 共振）
  python agent.py selftest             # 指标与回测无前视自检

数据：同花顺公开日 K 线接口（本地缓存 + 退避重试）。
声明：仅用于个人学习与研究，不构成任何投资建议，不提供自动交易。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backtest import run_backtest  # noqa: E402
from indicators import compute_indicators  # noqa: E402
from strategy import evaluate  # noqa: E402
from ths_client import ThsError, fetch_kline, normalize_symbol  # noqa: E402

OUT_DIR = BASE_DIR / "outputs"
WATCHLIST_FILE = BASE_DIR / "watchlist.json"
DISCLAIMER = "> 数据来源：同花顺行情接口（官方 Financial-API 优先，未配置 Key 时用公开日 K 接口）；本报告仅用于个人学习与研究，不构成投资建议，据此操作风险自担。"


def load_watchlist() -> List[Dict[str, str]]:
    if not WATCHLIST_FILE.exists():
        return [{"code": c, "name": ""} for c in ("600519", "300750", "600036", "601318", "002594", "000333", "300059")]
    data = json.loads(WATCHLIST_FILE.read_text(encoding="utf-8"))
    return data["watchlist"]


def prepare(code: str, refresh: bool = False, provider: str | None = None, name: str = "") -> Dict[str, Any]:
    info = normalize_symbol(code)
    payload = fetch_kline(info["symbol"], 1200, refresh=refresh, provider=provider, name=name)
    rows = payload["rows"]
    # 盘中抓取时接口可能带上当日未收盘的半截K线；15:05 前剔除，收盘后保留当日已完成的K线
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if rows and rows[-1]["date"] == today and now.strftime("%H:%M") < "15:05":
        rows = rows[:-1]
    bars = compute_indicators(rows)
    ev = evaluate(bars)
    return {
        "code": info["symbol"],
        "thscode": info["thscode"],
        "name": payload["name"] or info["symbol"],
        "bars": bars,
        "eval": ev,
        "fetched_at": payload["fetched_at"],
        "cached": payload.get("cached", False),
        "provider": payload.get("provider", "public"),
        "source": payload.get("source", ""),
        "fallback_reason": payload.get("fallback_reason"),
        "stale": bool(payload.get("stale")),
        "stale_note": payload.get("stale_note"),
        "notes": [payload["stale_note"]] if payload.get("stale_note") else [],
        "adjust": payload.get("adjust"),
    }


def round_pct(v: float) -> str:
    return f"{v:+.2f}%"


def md_table(headers: List[str], rows: List[List[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    out += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    return "\n".join(out)


def save_text(name: str, text: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    path.write_text(text, encoding="utf-8")
    return path


def save_json(name: str, obj: Any) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def cmd_scan(args: argparse.Namespace) -> int:
    watch = load_watchlist()
    if args.symbols:
        watch = [{"code": c, "name": ""} for c in [s.strip() for s in args.symbols.split(",") if s.strip()]]
    results, errors = [], []
    for item in watch:
        try:
            results.append(prepare(item["code"], refresh=args.refresh, provider=getattr(args, "provider", None), name=item.get("name", "")))
        except Exception as exc:
            errors.append({"code": item["code"], "error": str(exc)})
    results.sort(key=lambda x: x["eval"]["score"], reverse=True)
    rows, payload = [], []
    for it in results:
        e, lt = it["eval"], it["eval"]["latest"]
        tags = e["signals"] + [r.split("，")[0] for r in e["risks"][:1]]
        rows.append([
            it["code"], it["name"], f"{lt['close']:.2f}", round_pct(lt["chg_pct"]),
            str(e["score"]), e["rating"],
            f"{lt['k']:.0f}/{lt['d']:.0f}/{lt['j']:.0f}",
            f"{lt['dif']:.2f}/{lt['dea']:.2f}",
            f"{lt['rsi14']:.0f}",
            "、".join(tags[:3]) if tags else "—",
        ])
        payload.append({"code": it["code"], "name": it["name"], "latest": lt, "score": e["score"], "rating": e["rating"], "signals": e["signals"], "risks": e["risks"], "reasons": e["reasons"]})
    today = datetime.now().strftime("%Y%m%d")
    latest_date = results[0]["eval"]["latest"]["date"] if results else today
    lines = [
        f"# 同花顺 A 股扫描｜{latest_date}",
        "",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}｜标的数：{len(results)}｜排序：综合评分降序｜数据源：{results[0]['source'] if results else '—'}",
        "",
        md_table(["代码", "名称", "收盘", "涨跌", "评分", "评级", "KDJ(K/D/J)", "MACD(DIF/DEA)", "RSI14", "信号 / 风险"], rows),
        "",
        "**口径**：评分 0–100 由均线趋势、MACD、KDJ、RSI、量能五部分规则加总，仅用于横向比较与复盘提示，不是收益预测。",
        "",
        DISCLAIMER,
    ]
    if errors:
        lines += ["", "## 抓取失败", "", *[f"- {e['code']}：{e['error']}" for e in errors]]
    text = "\n".join(lines) + "\n"
    md_path = save_text(f"scan_{today}.md", text)
    save_json(f"scan_{today}.json", {"generated_at": datetime.now().isoformat(timespec="seconds"), "latest_date": latest_date, "results": payload, "errors": errors})
    print(text)
    print(f"[saved] {md_path}")
    return 0 if results else 1


def analyze_block(it: Dict[str, Any]) -> str:
    e, lt = it["eval"], it["eval"]["latest"]
    bb = it["bars"]
    chg5 = (bb[-1]["close"] / bb[-6]["close"] - 1) * 100
    chg20 = (bb[-1]["close"] / bb[-21]["close"] - 1) * 100
    turnover_txt = f"{lt['turnover']:.2f}%" if lt.get("turnover") is not None else "—（接口未提供）"
    amount_txt = f"{lt['amount'] / 1e8:.2f} 亿元" if lt.get("amount") is not None else "—（接口未提供）"
    lines = [
        f"## {it['name']}（{it['thscode']}）｜{lt['date']}｜评分 {e['score']} · {e['rating']}",
        "",
        "| 项目 | 数值 | 项目 | 数值 |",
        "|---|---|---|---|",
        f"| 收盘价 | {lt['close']:.2f}（{round_pct(lt['chg_pct'])}） | 换手率 | {turnover_txt} |",
        f"| 今日开/高/低 | {lt['open']:.2f} / {lt['high']:.2f} / {lt['low']:.2f} | 成交额 | {amount_txt} |",
        f"| MA5/10/20/60 | {lt['ma5']} / {lt['ma10']} / {lt['ma20']} / {lt['ma60']} | 近5日/近20日 | {chg5:+.2f}% / {chg20:+.2f}% |",
        f"| MACD DIF/DEA/柱 | {lt['dif']:.3f} / {lt['dea']:.3f} / {lt['macd_hist']:.3f} | KDJ K/D/J | {lt['k']} / {lt['d']} / {lt['j']} |",
        f"| RSI14 | {lt['rsi14']} | 20日支撑 / 压力 | {lt['support20']:.2f} / {lt['resistance20']:.2f} |",
        "",
        f"- **评分依据（{e['score']}/100）**：" + "；".join(e["reasons"]) if e["reasons"] else "- **评分依据**：暂无正向加分项",
        "- **触发信号**：" + ("；".join(e["signals"]) if e["signals"] else "暂无明确交叉/突破信号"),
        "- **风险提示**：" + ("；".join(e["risks"]) if e["risks"] else "规则层面未触发明显超买/死叉风险，仍需结合基本面与仓位管理"),
    ]
    return "\n".join(lines)


def cmd_analyze(args: argparse.Namespace) -> int:
    it = prepare(args.symbol, refresh=args.refresh, provider=getattr(args, "provider", None))
    text = "\n".join([
        f"# 个股诊断｜{it['name']}（{it['thscode']}）",
        "",
        f"数据抓取时间：{it['fetched_at']}｜最新交易日：{it['eval']['latest']['date']}｜数据源：{it['source']}",
        "",
        analyze_block(it),
        "",
        DISCLAIMER,
    ]) + "\n"
    md_path = save_text(f"analyze_{it['code']}_{it['eval']['latest']['date']}.md", text)
    print(text)
    print(f"[saved] {md_path}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    watch = load_watchlist()
    if args.symbols:
        watch = [{"code": c, "name": ""} for c in [s.strip() for s in args.symbols.split(",") if s.strip()]]
    items, errors = [], []
    for item in watch:
        try:
            items.append(prepare(item["code"], refresh=args.refresh, provider=getattr(args, "provider", None), name=item.get("name", "")))
        except Exception as exc:
            errors.append(f"{item['code']}：{exc}")
    items.sort(key=lambda x: x["eval"]["score"], reverse=True)
    today = datetime.now().strftime("%Y%m%d")
    latest_date = items[0]["eval"]["latest"]["date"] if items else today
    ups = sum(1 for x in items if x["eval"]["latest"]["chg_pct"] > 0)
    downs = sum(1 for x in items if x["eval"]["latest"]["chg_pct"] < 0)
    rows = [[x["code"], x["name"], f"{x['eval']['latest']['close']:.2f}", round_pct(x["eval"]["latest"]["chg_pct"]), str(x["eval"]["score"]), x["eval"]["rating"]] for x in items]
    lines = [
        f"# AI+金融投研日报｜{latest_date}",
        "",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}｜数据源：{items[0]['source'] if items else '—'}｜自选池：{len(items)} 只（上涨 {ups} / 下跌 {downs}）",
        "",
        "## 一、自选池温度",
        "",
        md_table(["代码", "名称", "收盘", "涨跌", "评分", "评级"], rows),
        "",
        "## 二、重点观察（评分前 2）",
        "",
    ]
    for x in items[:2]:
        lines.append(analyze_block(x))
    risky = [(x["name"], x["eval"]["latest"]["date"], r) for x in items for r in x["eval"]["risks"]]
    lines += ["", "## 三、风险清单（规则触发）", ""]
    lines += [f"- **{n}（{d}）**：{r}" for n, d, r in risky] if risky else ["- 自选池规则层面暂无集中超买/死叉风险"]
    lines += [
        "",
        "## 四、复盘要点",
        "",
        "- 评分靠前不等于未来上涨：评分只描述“当前趋势与动量的相对强度”，需结合大盘环境、行业与仓位管理。",
        "- 历史回测显示单一技术指标策略存在显著回撤与跑输基准的可能，应将工具定位为“观察与纪律辅助”，而不是收益预测或荐股。",
        "",
        DISCLAIMER,
    ]
    if errors:
        lines += ["", "> 抓取失败：" + "；".join(errors)]
    text = "\n".join(lines) + "\n"
    md_path = save_text(f"daily_report_{today}.md", text)
    print(text)
    print(f"[saved] {md_path}")
    return 0 if items else 1


def cmd_backtest(args: argparse.Namespace) -> int:
    watch = load_watchlist()
    if args.symbols:
        watch = [{"code": c, "name": ""} for c in [s.strip() for s in args.symbols.split(",") if s.strip()]]
    strategies = ["macd_cross", "resonance"]
    all_rows, raw = [], []
    for item in watch:
        try:
            it = prepare(item["code"], refresh=args.refresh, provider=getattr(args, "provider", None), name=item.get("name", ""))
        except Exception as exc:
            print(f"[skip] {item['code']}: {exc}", file=sys.stderr)
            continue
        for strat in strategies:
            res = run_backtest(it["bars"], strat)
            all_rows.append([
                it["name"], it["code"], strat, str(res["trades"]), f"{res['win_rate']:.1f}%",
                f"{res['total_return']:+.2f}%", f"{res['annualized_return']:+.2f}%",
                f"{res['max_drawdown']:.2f}%", f"{res['buy_hold_annualized']:+.2f}%",
                f"{res['excess_vs_buy_hold_annual']:+.2f}%",
            ])
            raw.append({"name": it["name"], **res})
    today = datetime.now().strftime("%Y%m%d")
    lines = [
        f"# 真实历史数据回测｜规则：MACD金叉 / KDJ+MACD共振｜{today}",
        "",
        "口径：自选池全部标的，近 1200 个交易日（约 5 年）；信号按当日收盘计算、**次日开盘成交**；"
        "单边费率 0.06%（佣金+滑点简化）；仅做多、满仓单标的；不含涨跌停无法成交、停牌与税费细节。",
        "",
        md_table(["名称", "代码", "策略", "交易数", "胜率", "累计收益", "年化", "最大回撤", "买入持有年化", "超额年化"], all_rows),
        "",
        "**策略名**：`macd_cross` = DIF 上穿 DEA 买入、下穿卖出；`resonance` = MACD 多头（DIF>DEA）且 KDJ 金叉买入，MACD 转空或 KDJ 死叉卖出。",
        "",
        "**结论提示**：请直接看“超额年化”与“最大回撤”。若多数为负，说明规则只适合作为观察与风控提示，不能作为收益承诺。",
        "",
        DISCLAIMER,
    ]
    # aggregate stats
    if raw:
        avg = lambda k: sum(r[k] for r in raw) / len(raw)
        beat = sum(1 for r in raw if r["excess_vs_buy_hold_annual"] > 0)
        lines[3:3] = [f"样本：{len(raw)} 组（{len(raw)//len(strategies)} 只标的 × {len(strategies)} 策略）；平均年化 {avg('annualized_return'):+.2f}%，平均最大回撤 {avg('max_drawdown'):.2f}%，跑赢买入持有的样本 {beat}/{len(raw)}。", ""]
    text = "\n".join(lines) + "\n"
    md_path = save_text(f"backtest_{today}.md", text)
    save_json(f"backtest_{today}.json", {"generated_at": datetime.now().isoformat(timespec="seconds"), "results": raw})
    print(text)
    print(f"[saved] {md_path}")
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    from app import run_calibration
    d = run_calibration(refresh=args.refresh)
    today = datetime.now().strftime("%Y%m%d")
    lines = [
        f"# 评分有效性校准｜{today}",
        "",
        f"样本：{d['stocks']} 只自选股，{d['samples']} 个交易日；口径：当日收盘评分 → 之后 5 / 20 个交易日收盘收益（未扣成本）",
        "",
        md_table(["评分档位", "分数", "样本数", "5日平均", "5日胜率", "20日平均", "20日胜率"], [
            [b["rating"], b["score_range"], str(b["samples"]), f"{b['avg_ret_5']:+.2f}%" if b["avg_ret_5"] is not None else "—", f"{b['win_rate_5']:.1f}%" if b["win_rate_5"] is not None else "—", f"{b['avg_ret_20']:+.2f}%" if b["avg_ret_20"] is not None else "—", f"{b['win_rate_20']:.1f}%" if b["win_rate_20"] is not None else "—"]
            for b in d["buckets"]
        ]),
        "",
        f"**结论**：{d['verdict']}",
        "",
        f"> {d['note']}",
    ]
    text = "\n".join(lines) + "\n"
    md_path = save_text(f"calibration_{today}.md", text)
    save_json(f"calibration_{today}.json", d)
    print(text)
    print(f"[saved] {md_path}")
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    from selftest import run_all
    ok, lines = run_all()
    print("\n".join(lines))
    print("SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="同花顺 AI 投研 Agent Skill（个人研究用途）")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in [("scan", cmd_scan), ("report", cmd_report), ("backtest", cmd_backtest)]:
        sp = sub.add_parser(name)
        sp.add_argument("--symbols", help="逗号分隔的 6 位代码，覆盖默认自选池")
        sp.add_argument("--refresh", action="store_true", help="忽略当日缓存重新抓取")
        sp.add_argument("--provider", choices=["auto", "official", "public"], default=None, help="数据源：auto 官方优先/未配 Key 用公开接口")
        sp.set_defaults(func=fn)
    sp = sub.add_parser("analyze")
    sp.add_argument("symbol")
    sp.add_argument("--refresh", action="store_true")
    sp.add_argument("--provider", choices=["auto", "official", "public"], default=None, help="数据源：auto 官方优先/未配 Key 用公开接口")
    sp.set_defaults(func=cmd_analyze)
    sp = sub.add_parser("calibrate")
    sp.add_argument("--refresh", action="store_true")
    sp.set_defaults(func=cmd_calibrate)
    sp = sub.add_parser("selftest")
    sp.set_defaults(func=cmd_selftest)
    return p


def main(argv: List[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ThsError as exc:
        print(f"[数据错误] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
