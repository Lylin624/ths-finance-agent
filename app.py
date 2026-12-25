#!/usr/bin/env python3
"""同花顺 AI 投顾助手 · 本地网页服务（纯 Python 标准库）。

启动：
  python app.py                # 默认 http://127.0.0.1:8770
  python app.py --port 8780

能力：
  GET  /                     网页界面
  GET  /api/status           数据源状态、自选池、免责声明
  GET  /api/search?q=        标的检索（官方检索 / 本地名称匹配）
  POST /api/chat             自然语言路由 → analyze / scan / report / backtest
  POST /api/analyze          单股诊断
  POST /api/scan             自选池扫描
  POST /api/report           每日复盘
  POST /api/backtest         策略回测

数据源：官方 Financial-API 优先（需 HITHINK_FINANCE_API_KEY），未配置或失败时降级公开日K接口。
声明：仅用于个人学习与研究，不构成投资建议，不提供自动交易。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from agent import analyze_block, load_watchlist, prepare  # noqa: E402
from backtest import run_backtest as run_strategy_backtest  # noqa: E402
from ths_client import (  # noqa: E402
    SOURCE_OFFICIAL,
    SOURCE_PUBLIC,
    ThsError,
    load_api_key,
    mask_key,
    normalize_symbol,
    official_configured,
    official_search,
    provider_mode,
)

WEB_DIR = BASE_DIR / "web"
WATCHLIST_FILE = BASE_DIR / "watchlist.json"
_WL_LOCK = threading.Lock()

# 自然语言关键词清洗：用于从一句话里抠出股票名称或代码
NL_STOPWORDS = [
    "帮我分析一下", "帮我看看", "分析一下", "查一下", "看一下", "怎么样", "能不能买", "可以买吗", "能买吗", "值得买吗",
    "加入自选股", "加入自选池", "加入观察池", "添加到自选股", "添加到自选", "添加自选股", "添加自选", "加到自选股", "加到自选",
    "加进自选", "放进自选", "放入自选", "加入自选", "加入观察", "加自选", "移出自选股", "移出自选池", "移出自选",
    "删除自选股", "删除自选", "删掉自选", "移除自选", "取消自选", "从自选股", "从自选池", "从自选", "取消关注",
    "自选观察池", "自选股池", "自选池", "自选股", "关注列表", "关注池", "自选",
    "技术面分析", "技术面", "基本面", "今天的走势", "今日走势", "走势", "行情", "评价", "表现", "表现如何", "诊断", "分析",
    "今天", "今日", "最新", "目前", "现在", "情况", "如何", "怎样", "怎样了", "能买", "买吗", "持有", "持股", "股票", "个股",
    "这只票", "这个票", "帮忙", "请问", "帮我", "我想", "想看", "想看下", "看看", "看下", "说说", "聊聊", "值得", "投资", "建议",
    "删除", "移除", "去掉", "删掉", "取消", "添加", "加入", "加到", "请", "把", "将", "的", "了", "吗", "呢", "啊", "吧", "一下", "里", "我", "想", "查", "看",
]
_CONJ = "和与及跟、,"


def _extract_keyword(text: str) -> str:
    t = text or ""
    for w in sorted(NL_STOPWORDS, key=len, reverse=True):
        t = t.replace(w, "")
    t = re.sub(r"[，。！？、,.!?;；:：\s\"'“”‘’（）()]+", "", t)
    return t.strip(_CONJ)


def _watchlist_name_for(code: str) -> str:
    for n, c in COMMON_STOCKS.items():
        if c == code:
            return n
    for it in load_watchlist():
        if it["code"] == code and it.get("name"):
            return it["name"]
    try:
        for h in official_search(code, limit=3):
            if h["code"] == code and h["name"]:
                return h["name"]
    except ThsError:
        pass
    return code


def _save_watchlist(items: List[Dict[str, str]]) -> None:
    name = "AI+金融自选观察池（可自行增删）"
    if WATCHLIST_FILE.exists():
        try:
            name = json.loads(WATCHLIST_FILE.read_text(encoding="utf-8")).get("name", name)
        except ValueError:
            pass
    data = {"name": name, "updated": datetime.now().strftime("%Y-%m-%d"), "watchlist": items}
    tmp = WATCHLIST_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(WATCHLIST_FILE)


def _watchlist_item_from_text(text: str) -> Dict[str, str]:
    code = _resolve_symbol(text)
    if not code:
        raise ValueError(f"没找到这只 A 股：{text.strip()}。可以换成 6 位代码或完整简称试试。")
    return {"code": code, "name": _watchlist_name_for(code)}


def watchlist_add(symbol_text: str) -> Dict[str, Any]:
    item = _watchlist_item_from_text(symbol_text)
    with _WL_LOCK:
        wl = load_watchlist()
        exist = next((x for x in wl if x["code"] == item["code"]), None)
        if exist:
            return {"action": "add", "added": False, "item": {"code": exist["code"], "name": exist.get("name") or item["name"]}, "watchlist": wl}
        wl.append(item)
        _save_watchlist(wl)
        return {"action": "add", "added": True, "item": item, "watchlist": wl}


def watchlist_remove(symbol_text: str) -> Dict[str, Any]:
    kw = str(symbol_text).strip()
    with _WL_LOCK:
        wl = load_watchlist()
        target = None
        code = _resolve_symbol(kw)
        if code:
            target = next((x for x in wl if x["code"] == code), None)
        if target is None:
            key = _extract_keyword(kw) or kw
            target = next((x for x in wl if key and (key in (x.get("name") or "") or (x.get("name") or "") in key)), None)
        if target is None:
            raise ValueError(f"自选观察池里没有找到「{kw}」。")
        new = [x for x in wl if x["code"] != target["code"]]
        _save_watchlist(new)
        return {"action": "remove", "removed": target, "item": target, "watchlist": new}


DISCLAIMER = "数据来源：同花顺行情接口（官方 Financial-API 优先，未配置 Key 或调用失败时降级公开日K接口）。本工具仅用于个人学习与研究，不构成投资建议，不提供自动交易；评分是规则计算结果，不是涨跌预测。"
STRATEGIES = ["macd_cross", "resonance"]
STRATEGY_LABELS = {"macd_cross": "MACD 金叉", "resonance": "KDJ+MACD 共振"}

# 本地名称表（未配置官方 Key 时用于自然语言识别；官方检索可用时以官方结果为准）
COMMON_STOCKS = {
    "贵州茅台": "600519", "五粮液": "000858", "宁德时代": "300750", "招商银行": "600036",
    "中国平安": "601318", "比亚迪": "002594", "美的集团": "000333", "东方财富": "300059",
    "工商银行": "601398", "建设银行": "601939", "农业银行": "601288", "中国银行": "601988",
    "中国石油": "601857", "中国石化": "600028", "长江电力": "600900", "中信证券": "600030",
    "海康威视": "002415", "京东方A": "000725", "格力电器": "000651", "伊利股份": "600887",
    "紫金矿业": "601899", "恒瑞医药": "600276", "迈瑞医疗": "300760", "立讯精密": "002475",
    "隆基绿能": "601012", "药明康德": "603259", "万科A": "000002", "中国神华": "601088",
    "中国移动": "600941", "中国电信": "601728", "中国联通": "600050", "三一重工": "600031",
    "兴业银行": "601166", "江苏银行": "600919", "交通银行": "601328", "邮储银行": "601658",
}


# --------------------------------------------------------------------------
# 业务函数
# --------------------------------------------------------------------------

def _provider_status() -> Dict[str, Any]:
    mode = provider_mode()
    key = load_api_key()
    configured = bool(key)
    if mode == "public":
        active = "public"
    elif configured:
        active = "official"
    else:
        active = "public"
    return {
        "provider_mode": mode,
        "official_configured": configured,
        "active_provider": active,
        "needs_key": mode != "public" and not configured,
        "key_hint": mask_key(key),
        "source_labels": {"official": SOURCE_OFFICIAL, "public": SOURCE_PUBLIC},
    }


def _stock_payload(it: Dict[str, Any], chart_bars: int = 120) -> Dict[str, Any]:
    bb, ev = it["bars"], it["eval"]
    lt = ev["latest"]
    chg5 = round((bb[-1]["close"] / bb[-6]["close"] - 1) * 100, 2) if len(bb) > 5 else None
    chg20 = round((bb[-1]["close"] / bb[-21]["close"] - 1) * 100, 2) if len(bb) > 20 else None
    chart = []
    for b in bb[-chart_bars:]:
        chart.append({
            "date": b["date"],
            "open": round(b["open"], 2), "high": round(b["high"], 2),
            "low": round(b["low"], 2), "close": round(b["close"], 2),
            "volume": b["volume"],
            "ma5": round(b["ma5"], 2) if b.get("ma5") is not None else None,
            "ma20": round(b["ma20"], 2) if b.get("ma20") is not None else None,
        })
    return {
        "code": it["code"], "thscode": it["thscode"], "name": it["name"],
        "provider": it.get("provider", "public"), "source": it.get("source", ""),
        "fallback_reason": it.get("fallback_reason"), "adjust": it.get("adjust"),
        "fetched_at": it.get("fetched_at"), "cached": it.get("cached", False),
        "stale": bool(it.get("stale")), "notes": it.get("notes", []),
        "latest": lt, "eval": {"score": ev["score"], "rating": ev["rating"], "reasons": ev["reasons"], "signals": ev["signals"], "risks": ev["risks"], "latest": lt},
        "chg5": chg5, "chg20": chg20, "chart": chart,
        "bars_count": len(bb), "first_date": bb[0]["date"], "last_date": bb[-1]["date"],
    }


def _resolve_symbol(text: str) -> str | None:
    """从自然语言里解析 6 位代码或股票名称 → 代码。

    先查内置名称表和自选池，查不到再把句子清洗成关键词，调官方检索接口兜底，
    这样「恒宝股份今天的走势」这类任意 A 股名称也能识别。
    """
    m = re.search(r"(?<!\d)([0-9]{6})(?!\d)", text)
    if m and m.group(1)[0] in "036":
        return m.group(1)
    for name, code in COMMON_STOCKS.items():
        if name in text:
            return code
    for item in load_watchlist():
        if item.get("name") and item["name"] in text:
            return item["code"]
    kw = _extract_keyword(text)
    if 2 <= len(kw) <= 10 and _provider_status()["active_provider"] == "official":
        try:
            hits = official_search(kw, limit=5)
        except ThsError:
            hits = []
        for h in hits:
            n = h.get("name") or ""
            if kw in n or (n and n in kw):
                return h["code"]
    return None


def _search_symbols(keyword: str) -> Dict[str, Any]:
    keyword = (keyword or "").strip()
    if not keyword:
        return {"items": [], "mode": "local"}
    st = _provider_status()
    if st["active_provider"] == "official":
        try:
            return {"items": official_search(keyword, limit=10), "mode": "official"}
        except ThsError as exc:
            local = _local_search(keyword)
            local["note"] = f"官方检索失败，已回退本地名称表：{exc}"
            return local
    return _local_search(keyword)


def _local_search(keyword: str) -> Dict[str, Any]:
    items: List[Dict[str, str]] = []
    for name, code in COMMON_STOCKS.items():
        if keyword in name or keyword == code or keyword in code:
            info = normalize_symbol(code)
            items.append({"thscode": info["thscode"], "code": code, "name": name})
    for it in load_watchlist():
        if keyword in it.get("name", "") or keyword == it["code"]:
            info = normalize_symbol(it["code"])
            if not any(x["thscode"] == info["thscode"] for x in items):
                items.append({"thscode": info["thscode"], "code": it["code"], "name": it.get("name") or it["code"]})
    return {"items": items[:10], "mode": "local"}


def _symbols_from_body(body: Dict[str, Any]) -> List[Dict[str, str]] | None:
    raw = body.get("symbols")
    if raw is None:
        return None
    if isinstance(raw, str):
        codes = [s.strip() for s in re.split(r"[,，\s]+", raw) if s.strip()]
    elif isinstance(raw, list):
        codes = [str(s).strip() for s in raw if str(s).strip()]
    else:
        return None
    return [{"code": c, "name": ""} for c in codes]


def run_analyze(symbol: str, refresh: bool = False) -> Dict[str, Any]:
    it = prepare(symbol, refresh=refresh)
    return _stock_payload(it)


def run_scan(symbols: List[Dict[str, str]] | None = None, refresh: bool = False) -> Dict[str, Any]:
    watch = symbols or load_watchlist()
    results, errors = [], []
    for item in watch:
        try:
            it = prepare(item["code"], refresh=refresh, name=item.get("name", ""))
            payload = _stock_payload(it, chart_bars=0)
            results.append({
                "code": payload["code"], "thscode": payload["thscode"], "name": payload["name"],
                "latest": payload["latest"], "score": payload["eval"]["score"], "rating": payload["eval"]["rating"],
                "signals": payload["eval"]["signals"], "risks": payload["eval"]["risks"], "reasons": payload["eval"]["reasons"],
                "provider": payload["provider"], "source": payload["source"], "fallback_reason": payload["fallback_reason"],
                "stale": payload["stale"], "notes": payload["notes"],
            })
        except Exception as exc:  # 单只失败不影响整体扫描
            errors.append({"code": item["code"], "name": item.get("name", ""), "error": str(exc)})
    results.sort(key=lambda x: x["score"], reverse=True)
    latest_date = results[0]["latest"]["date"] if results else datetime.now().strftime("%Y%m%d")
    providers = sorted({r["provider"] for r in results})
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "latest_date": latest_date, "count": len(results),
        "ups": sum(1 for r in results if r["latest"]["chg_pct"] > 0),
        "downs": sum(1 for r in results if r["latest"]["chg_pct"] < 0),
        "avg_score": round(sum(r["score"] for r in results) / len(results), 1) if results else 0,
        "results": results, "errors": errors,
        "providers": providers,
        "sources": sorted({r["source"] for r in results}),
        "fallback_reasons": sorted({r["fallback_reason"] for r in results if r["fallback_reason"]}),
        "notes": sorted({n for r in results for n in (r.get("notes") or [])}),
        "stale_count": sum(1 for r in results if r.get("stale")),
    }


def run_report(symbols: List[Dict[str, str]] | None = None, refresh: bool = False) -> Dict[str, Any]:
    watch = symbols or load_watchlist()
    items, errors = [], []
    for item in watch:
        try:
            items.append(prepare(item["code"], refresh=refresh, name=item.get("name", "")))
        except Exception as exc:
            errors.append({"code": item["code"], "error": str(exc)})
    items.sort(key=lambda x: x["eval"]["score"], reverse=True)
    summaries = [_stock_payload(x, chart_bars=0) for x in items]
    top = [_stock_payload(x, chart_bars=120) for x in items[:2]]
    risks = [
        {"code": x["code"], "name": x["name"], "date": x["eval"]["latest"]["date"], "risk": r}
        for x in items for r in x["eval"]["risks"]
    ]
    latest_date = items[0]["eval"]["latest"]["date"] if items else datetime.now().strftime("%Y%m%d")
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "latest_date": latest_date, "count": len(items),
        "ups": sum(1 for x in items if x["eval"]["latest"]["chg_pct"] > 0),
        "downs": sum(1 for x in items if x["eval"]["latest"]["chg_pct"] < 0),
        "avg_score": round(sum(x["eval"]["score"] for x in items) / len(items), 1) if items else 0,
        "results": [{"code": s["code"], "name": s["name"], "latest": s["latest"], "score": s["eval"]["score"], "rating": s["eval"]["rating"], "signals": s["eval"]["signals"], "risks": s["eval"]["risks"]} for s in summaries],
        "top": top, "risks": risks, "errors": errors,
        "providers": sorted({x.get("provider", "public") for x in items}),
        "sources": sorted({x.get("source", "") for x in items}),
        "fallback_reasons": sorted({x["fallback_reason"] for x in items if x.get("fallback_reason")}),
        "notes": sorted({n for x in items for n in (x.get("notes") or [])}),
        "stale_count": sum(1 for x in items if x.get("stale")),
    }


def run_backtest(symbols: List[Dict[str, str]] | None = None, refresh: bool = False, strategies: List[str] | None = None) -> Dict[str, Any]:
    watch = symbols or load_watchlist()
    strats = [s for s in (strategies or STRATEGIES) if s in STRATEGIES] or STRATEGIES
    rows, raw, errors = [], [], []
    for item in watch:
        try:
            it = prepare(item["code"], refresh=refresh, name=item.get("name", ""))
        except Exception as exc:
            errors.append({"code": item["code"], "error": str(exc)})
            continue
        for strat in strats:
            res = run_strategy_backtest(it["bars"], strat)
            rows.append({
                "name": it["name"], "code": it["code"], "thscode": it["thscode"], "strategy": strat,
                "strategy_label": STRATEGY_LABELS.get(strat, strat),
                "provider": it.get("provider", "public"), "source": it.get("source", ""),
                "fallback_reason": it.get("fallback_reason"), "stale": bool(it.get("stale")), "notes": it.get("notes", []),
                "trades": res["trades"], "win_rate": res["win_rate"],
                "total_return": res["total_return"], "annualized_return": res["annualized_return"],
                "max_drawdown": res["max_drawdown"], "buy_hold_annualized": res["buy_hold_annualized"],
                "excess_vs_buy_hold_annual": res["excess_vs_buy_hold_annual"],
                "period": res["period"],
            })
            raw.append(res)
    n = len(raw)
    agg = {
        "groups": n,
        "avg_annualized": round(sum(r["annualized_return"] for r in raw) / n, 2) if n else None,
        "avg_max_drawdown": round(sum(r["max_drawdown"] for r in raw) / n, 2) if n else None,
        "avg_buy_hold": round(sum(r["buy_hold_annualized"] for r in raw) / n, 2) if n else None,
        "beat_count": sum(1 for r in raw if r["excess_vs_buy_hold_annual"] > 0),
        "total_groups": n,
    }
    if n == 0:
        verdict = "没有可用的回测样本。"
    elif agg["beat_count"] * 2 > n:
        verdict = (
            f"样本分化明显：{agg['beat_count']}/{n} 组跑赢买入持有，但平均最大回撤 {abs(agg['avg_max_drawdown']):.2f}%、"
            "组间差异大，单一技术指标规则不能稳定战胜基准，应定位为观察与纪律辅助，而非收益预测。"
        )
    else:
        verdict = (
            f"多数样本未能跑赢买入持有（{agg['beat_count']}/{n}），平均最大回撤 {abs(agg['avg_max_drawdown']):.2f}%，"
            "纯技术指标规则不足以支撑收益预测，应定位为观察与纪律辅助。"
        )
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "strategies": strats, "rows": rows, "agg": agg, "verdict": verdict, "errors": errors,
        "providers": sorted({r["provider"] for r in rows}),
        "sources": sorted({r["source"] for r in rows}),
        "fallback_reasons": sorted({r["fallback_reason"] for r in rows if r.get("fallback_reason")}),
        "notes": sorted({n for r in rows for n in (r.get("notes") or [])}),
        "stale_count": sum(1 for r in rows if r.get("stale")),
        "assumptions": "近 1200 个交易日；信号日收盘计算、次日开盘成交；单边费率 0.06%；仅做多、满仓单标的；未建模涨跌停无法成交、停牌、税费与流动性冲击。",
    }


# --------------------------------------------------------------------------
# 自然语言路由
# --------------------------------------------------------------------------

def route_message(message: str, refresh: bool = False) -> Dict[str, Any]:
    text = re.sub(r"\s+", "", message or "")
    if not text:
        raise ValueError("请输入你的问题，例如：分析贵州茅台")

    add_kws = ("加入自选", "加到自选", "添加自选", "加自选", "加入观察", "加进自选", "放进自选", "放入自选", "添加到自选")
    del_kws = ("移出自选", "移出自选股", "删除自选", "删掉自选", "移除自选", "取消自选", "从自选股", "从自选池", "从自选", "取消关注")
    if any(k in text for k in add_kws):
        try:
            data = watchlist_add(text)
            return {"intent": "watchlist", "title": "自选观察池", "data": data}
        except ValueError as exc:
            return {"intent": "help", "title": "没有找到这只股票", "data": {"message": str(exc), "examples": ["分析恒宝股份", "扫描我的自选股"]}}
    if any(k in text for k in del_kws):
        try:
            data = watchlist_remove(text)
            return {"intent": "watchlist", "title": "自选观察池", "data": data}
        except ValueError as exc:
            return {"intent": "help", "title": "没有在自选池里找到", "data": {"message": str(exc), "examples": ["扫描我的自选股"]}}

    if any(k in text for k in ("回测", "胜率", "年化", "最大回撤", "跑赢", "策略表现", "策略回测")):
        data = run_backtest(refresh=refresh)
        return {"intent": "backtest", "title": "策略回测", "data": data}

    if any(k in text for k in ("复盘", "日报", "温度", "今天行情", "今日行情", "盘后")):
        data = run_report(refresh=refresh)
        return {"intent": "report", "title": "每日复盘", "data": data}

    if any(k in text for k in ("扫描", "自选", "关注列表", "自选池", "哪些强", "哪只强", "强弱", "排名", "排序", "全部")):
        data = run_scan(refresh=refresh)
        return {"intent": "scan", "title": "自选池扫描", "data": data}

    symbol = _resolve_symbol(text)
    if symbol:
        try:
            data = run_analyze(symbol, refresh=refresh)
            return {"intent": "analyze", "title": f"单股诊断 · {data['name']}", "data": data}
        except ThsError as exc:
            raise ThsError(str(exc)) from exc

    return {
        "intent": "help", "title": "我可以帮你做什么",
        "data": {
            "examples": ["分析贵州茅台", "扫描我的自选股", "今天行情复盘", "回测 MACD 金叉策略"],
            "message": "没识别到这个标的或任务。可以直接说股票名称或 6 位代码（比如 恒宝股份、600519），也可以说「把恒宝股份加入自选」「扫描我的自选股」「今天行情复盘」「回测策略」。",
        },
    }


def chat_summary(resp: Dict[str, Any]) -> str:
    intent, d = resp["intent"], resp["data"]
    if intent == "analyze":
        lt, ev = d["latest"], d["eval"]
        sig = "；".join(ev["signals"]) if ev["signals"] else "暂无明确交叉/突破信号"
        risk = "；".join(ev["risks"]) if ev["risks"] else "规则层面未触发明显超买/死叉风险"
        extra = ""
        if d["chg5"] is not None and d["chg20"] is not None:
            extra = f" 近5日 {d['chg5']:+.2f}%、近20日 {d['chg20']:+.2f}%。"
        return f"{d['name']}（{d['thscode']}）{lt['date']} 收盘 {lt['close']:.2f}（{lt['chg_pct']:+.2f}%），规则评分 {ev['score']} 分 · {ev['rating']}。{extra}触发信号：{sig}；风险提示：{risk}。"
    if intent == "scan":
        if not d["results"]:
            return "没有取到任何标的的行情数据。"
        top, low = d["results"][0], d["results"][-1]
        return f"已扫描 {d['count']} 只自选股（数据截至 {d['latest_date']} 收盘），上涨 {d['ups']} 只 / 下跌 {d['downs']} 只，平均 {d['avg_score']} 分。评分最高 {top['name']} {top['score']} 分（{top['rating']}），最低 {low['name']} {low['score']} 分（{low['rating']}）。评分只描述当前趋势与动量的相对强度，不是涨跌预测。"
    if intent == "report":
        return f"复盘数据截至 {d['latest_date']} 收盘：自选池 {d['count']} 只，上涨 {d['ups']} 只 / 下跌 {d['downs']} 只，平均 {d['avg_score']} 分；规则共触发 {len(d['risks'])} 条风险提示。"
    if intent == "watchlist":
        it = d.get("item") or {}
        name, code = it.get("name", ""), it.get("code", "")
        if d.get("action") == "add":
            if d.get("added"):
                return f"已把 {name}（{code}）加入自选观察池，现在共 {len(d['watchlist'])} 只。"
            return f"{name}（{code}）已经在自选观察池里了，当前共 {len(d['watchlist'])} 只。"
        return f"已把 {name}（{code}）移出自选观察池，现在共 {len(d['watchlist'])} 只。"
    if intent == "backtest":
        a = d["agg"]
        if not a["groups"]:
            return "没有可用的回测样本。"
        return f"共 {a['groups']} 组回测（信号次日开盘成交，单边费率 0.06%）：平均年化 {a['avg_annualized']:+.2f}%，平均最大回撤 {a['avg_max_drawdown']:.2f}%，跑赢买入持有 {a['beat_count']}/{a['total_groups']}。{d['verdict']}"
    return d.get("message", "")


# --------------------------------------------------------------------------
# HTTP 服务
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "THS-Advisor/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.path.startswith("/api/"):
            sys.stderr.write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 1_000_000))
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except ValueError as exc:
            raise ValueError("请求体不是合法 JSON") from exc

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                html = (WEB_DIR / "index.html").read_bytes()
                self._send(200, html, "text/html; charset=utf-8")
                return
            if path == "/api/status":
                st = _provider_status()
                st.update({
                    "watchlist": load_watchlist(),
                    "today": datetime.now().strftime("%Y-%m-%d"),
                    "disclaimer": DISCLAIMER,
                    "strategies": [{"key": k, "label": STRATEGY_LABELS[k]} for k in STRATEGIES],
                    "portfolio": {"name": (json.loads((BASE_DIR / "watchlist.json").read_text(encoding="utf-8")).get("name", "自选观察池") if (BASE_DIR / "watchlist.json").exists() else "自选观察池")},
                })
                self._json({"ok": True, "data": st})
                return
            if path == "/api/search":
                q = (parse_qs(parsed.query).get("q") or [""])[0]
                self._json({"ok": True, "data": _search_symbols(q)})
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            self._json({"ok": False, "error": "未知接口"}, 404)
        except ThsError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            self._json({"ok": False, "error": f"服务端异常：{exc}"}, 500)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            body = self._read_json()
            refresh = bool(body.get("refresh"))
            if path == "/api/chat":
                message = str(body.get("message", ""))
                resp = route_message(message, refresh=refresh)
                resp["summary"] = chat_summary(resp)
                self._json({"ok": True, "data": resp, "meta": self._meta(resp.get("data"))})
                return
            if path == "/api/analyze":
                symbol = str(body.get("symbol") or body.get("code") or "").strip()
                if not symbol:
                    raise ValueError("缺少 symbol 参数")
                data = run_analyze(symbol, refresh=refresh)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/watchlist/add":
                sym = str(body.get("symbol") or body.get("code") or body.get("name") or "").strip()
                if not sym:
                    raise ValueError("缺少 symbol 参数")
                data = watchlist_add(sym)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/watchlist/remove":
                sym = str(body.get("code") or body.get("symbol") or body.get("name") or "").strip()
                if not sym:
                    raise ValueError("缺少 code 参数")
                data = watchlist_remove(sym)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/scan":
                data = run_scan(_symbols_from_body(body), refresh=refresh)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/report":
                data = run_report(_symbols_from_body(body), refresh=refresh)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/backtest":
                strats = body.get("strategies")
                if isinstance(strats, str):
                    strats = [s.strip() for s in strats.split(",") if s.strip()]
                data = run_backtest(_symbols_from_body(body), refresh=refresh, strategies=strats)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            self._json({"ok": False, "error": "未知接口"}, 404)
        except (ThsError, ValueError) as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            self._json({"ok": False, "error": f"服务端异常：{exc}"}, 500)

    def _meta(self, data: Any) -> Dict[str, Any]:
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "disclaimer": DISCLAIMER,
            "provider_status": _provider_status(),
        }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同花顺 AI 投顾助手 · 本地网页服务")
    # 云托管环境通过环境变量 PORT 注入端口，需绑定 0.0.0.0；本地默认 127.0.0.1:8770
    default_host = os.environ.get("HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    parser.add_argument("--host", default=default_host)
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 8770))
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    st = _provider_status()
    active = "官方 Financial-API" if st["active_provider"] == "official" else "公开日K接口"
    print(f"同花顺 AI 投顾助手已启动：http://{args.host}:{args.port}")
    print(f"当前数据源：{active}（provider={st['provider_mode']}，官方Key已配置={st['official_configured']}）")
    if st["needs_key"]:
        print("提示：provider=official 但未检测到 HITHINK_FINANCE_API_KEY。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
