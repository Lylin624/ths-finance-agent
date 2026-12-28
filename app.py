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
from calibration import run_calibration_stats  # noqa: E402
from strategy import build_playbook  # noqa: E402
import llm_agent  # noqa: E402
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
    fetch_official_index_kline,
    fetch_official_valuation,
)

WEB_DIR = BASE_DIR / "web"
WATCHLIST_FILE = BASE_DIR / "watchlist.json"
_WL_LOCK = threading.Lock()
PROFILE_FILE = BASE_DIR / "data" / "profile.json"
_PROFILE_LOCK = threading.Lock()
DEFAULT_PROFILE = {"risk_preference": "平衡", "max_position_pct": 10, "holdings": []}
BENCHMARK_INDEX = "000300.SH"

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
        "llm": llm_agent.public_status(),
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


def load_profile() -> Dict[str, Any]:
    profile = json.loads(json.dumps(DEFAULT_PROFILE))
    if not PROFILE_FILE.exists():
        return profile
    try:
        data = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return profile
    if isinstance(data, dict):
        if isinstance(data.get("risk_preference"), str) and data["risk_preference"].strip():
            profile["risk_preference"] = data["risk_preference"].strip()
        try:
            cap = float(data.get("max_position_pct"))
            if 0 < cap <= 100:
                profile["max_position_pct"] = cap
        except (TypeError, ValueError):
            pass
        if isinstance(data.get("holdings"), list):
            profile["holdings"] = [h for h in data["holdings"] if isinstance(h, dict) and h.get("code")]
    return profile


def save_profile(profile: Dict[str, Any]) -> None:
    PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROFILE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(PROFILE_FILE)


def set_holding(symbol: str, shares: Any, cost: Any, stop_loss: Any = None) -> Dict[str, Any]:
    code = _resolve_symbol(str(symbol)) or (normalize_symbol(str(symbol).strip())["symbol"] if re.fullmatch(r"[0-9]{6}", str(symbol).strip()) else None)
    if not code:
        raise ValueError(f"没找到这只 A 股：{symbol}")
    try:
        shares_f = float(shares)
        cost_f = float(cost)
    except (TypeError, ValueError) as exc:
        raise ValueError("shares 和 cost 必须是数字") from exc
    if shares_f <= 0 or cost_f <= 0:
        raise ValueError("持股数量和成本必须大于 0")
    stop_f = None
    if stop_loss is not None and str(stop_loss).strip() != "":
        try:
            stop_f = float(stop_loss)
        except (TypeError, ValueError) as exc:
            raise ValueError("stop_loss 必须是数字") from exc
        if stop_f <= 0:
            raise ValueError("止损价必须大于 0")
    item = {"code": code, "name": _watchlist_name_for(code), "shares": shares_f, "cost": cost_f, "stop_loss": stop_f, "updated": datetime.now().strftime("%Y-%m-%d")}
    with _PROFILE_LOCK:
        profile = load_profile()
        holdings = [h for h in profile["holdings"] if h.get("code") != code]
        holdings.append(item)
        profile["holdings"] = holdings
        save_profile(profile)
    return {"holding": item, "profile": profile}


def remove_holding(symbol: str) -> Dict[str, Any]:
    code = _resolve_symbol(str(symbol))
    with _PROFILE_LOCK:
        profile = load_profile()
        target = None
        if code:
            target = next((h for h in profile["holdings"] if h.get("code") == code), None)
        if target is None:
            key = _extract_keyword(str(symbol)) or str(symbol)
            target = next((h for h in profile["holdings"] if key and key in (h.get("name") or "")), None)
        if target is None:
            raise ValueError(f"持仓里没有找到「{symbol}」")
        profile["holdings"] = [h for h in profile["holdings"] if h.get("code") != target.get("code")]
        save_profile(profile)
    return {"removed": target, "profile": profile}


def _market_context(payload: Dict[str, Any]) -> Dict[str, Any]:
    """用沪深 300 做基准：指数所处趋势 + 个股相对基准的 5 日/20 日超额。"""
    idx = fetch_official_index_kline(BENCHMARK_INDEX, bars=120)
    closes = [r["close"] for r in idx["rows"]]
    if len(closes) < 21:
        raise ThsError("基准指数日 K 数量不足")
    last = closes[-1]
    idx_chg = (last / closes[-2] - 1) * 100
    idx_chg5 = (last / closes[-6] - 1) * 100
    idx_chg20 = (last / closes[-21] - 1) * 100
    ma20 = sum(closes[-20:]) / 20
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None
    if last > ma20 and (ma60 is None or last > ma60):
        regime = "指数在 MA20 与 MA60 上方，市场环境偏强"
    elif last > ma20:
        regime = "指数站上 MA20，但仍在 MA60 下方，属于修复中"
    elif ma60 is not None and last > ma60:
        regime = "指数跌破 MA20，中期均线仍在上方，属于震荡调整"
    else:
        regime = "指数在 MA20 与 MA60 下方，市场环境偏弱"
    excess5 = round(payload["chg5"] - idx_chg5, 2) if payload.get("chg5") is not None else None
    excess20 = round(payload["chg20"] - idx_chg20, 2) if payload.get("chg20") is not None else None
    return {
        "benchmark": idx.get("name") or "沪深300", "thscode": BENCHMARK_INDEX, "date": idx["rows"][-1]["date"],
        "close": round(last, 2), "chg_pct": round(idx_chg, 2), "chg5": round(idx_chg5, 2), "chg20": round(idx_chg20, 2),
        "ma20": round(ma20, 2), "ma60": round(ma60, 2) if ma60 is not None else None,
        "regime": regime, "excess5": excess5, "excess20": excess20,
    }


def holding_view(payload: Dict[str, Any]) -> Dict[str, Any] | None:
    profile = load_profile()
    h = next((x for x in profile["holdings"] if x.get("code") == payload.get("code")), None)
    if not h:
        return None
    close = payload["latest"]["close"]
    try:
        shares = float(h.get("shares") or 0)
        cost = float(h.get("cost") or 0)
    except (TypeError, ValueError):
        return None
    out: Dict[str, Any] = {"shares": shares, "cost": cost, "stop_loss": h.get("stop_loss"), "updated": h.get("updated")}
    if cost > 0:
        out["pnl_pct"] = round((close / cost - 1) * 100, 2)
        out["market_value"] = round(shares * close, 2)
    if h.get("stop_loss"):
        try:
            stop = float(h["stop_loss"])
            out["stop_distance_pct"] = round((close / stop - 1) * 100, 2)
            out["stop_triggered"] = bool(close <= stop)
        except (TypeError, ValueError):
            pass
    return out


def _enrich_stock_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    payload.setdefault("valuation", None)
    payload.setdefault("valuation_note", None)
    payload.setdefault("market", None)
    payload.setdefault("market_note", None)
    if payload.get("provider") == "official":
        try:
            payload["valuation"] = fetch_official_valuation(payload["thscode"])
        except Exception as exc:
            payload["valuation_note"] = f"估值快照获取失败：{str(exc)[:100]}"
        try:
            payload["market"] = _market_context(payload)
        except Exception as exc:
            payload["market_note"] = f"基准指数获取失败：{str(exc)[:100]}"
    else:
        payload["valuation_note"] = "仅官方 Financial-API 可用（当前为公开接口）"
        payload["market_note"] = "仅官方 Financial-API 可用（当前为公开接口）"
    profile = load_profile()
    payload["playbook"] = build_playbook(payload["eval"], profile.get("max_position_pct"))
    payload["holding"] = holding_view(payload)
    payload["profile_cap"] = profile.get("max_position_pct")
    return payload


def run_calibration(refresh: bool = False) -> Dict[str, Any]:
    watch = load_watchlist()
    stocks, errors = [], []
    for item in watch:
        try:
            stocks.append(prepare(item["code"], refresh=refresh, name=item.get("name", "")))
        except Exception as exc:
            errors.append({"code": item["code"], "name": item.get("name", ""), "error": str(exc)})
    stats = run_calibration_stats(stocks)
    stats["generated_at"] = datetime.now().isoformat(timespec="seconds")
    stats["errors"] = errors
    stats["watchlist"] = [{"code": x["code"], "name": x["name"]} for x in stocks]
    return stats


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
    return _enrich_stock_payload(_stock_payload(it))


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

    if any(k in text for k in ("校准", "评分有效", "评分有没有用", "评分准不准", "评分准吗", "评分有区分度")):
        return {"intent": "calibration", "title": "评分有效性校准", "data": run_calibration(refresh=refresh)}
    if any(k in text for k in ("我的持仓", "我的仓位", "持仓情况", "我的成本", "我的止损")):
        prof = load_profile()
        return {"intent": "profile", "title": "我的持仓档案", "data": prof}
    if any(k in text for k in ("回测", "胜率", "年化", "最大回撤", "跑赢", "策略表现", "策略回测")):
        data = run_backtest(refresh=refresh)
        return {"intent": "backtest", "title": "策略回测", "data": data}

    if any(k in text for k in ("复盘", "日报", "温度", "今天行情", "今日行情", "盘后")):
        data = run_report(refresh=refresh)
        return {"intent": "report", "title": "每日复盘", "data": data}

    if any(k in text for k in ("扫描", "自选", "关注列表", "自选池", "哪些强", "哪只强", "强弱", "排名", "排序", "全部")):
        data = run_scan(refresh=refresh)
        return {"intent": "scan", "title": "自选池扫描", "data": data}

    if any(k in text for k in ("对比", "比较", "谁更强", "谁更强", "谁强", "哪个更强", "哪只更强", "谁表现更好", "哪个好", "跑赢")):
        found: List[str] = []
        for m in re.finditer(r"(?<!\d)([0-9]{6})(?!\d)", text):
            if m.group(1)[0] in "036" and m.group(1) not in found:
                found.append(m.group(1))
        for name, code in list(COMMON_STOCKS.items()) + [(w.get("name") or "", w["code"]) for w in load_watchlist()]:
            if name and name in text and code not in found:
                found.append(code)
        if len(found) >= 2:
            payload = run_compare(found[:5], refresh=refresh)
            if payload["rows"]:
                return {"intent": "compare", "title": "多股对比", "data": payload}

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
    if intent == "agent":
        return d.get("answer", "")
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
    if intent == "calibration":
        sp = d.get("spread_20")
        sp_txt = f"{sp:+.2f} 个百分点" if sp is not None else "无法计算"
        return f"评分校准样本 {d['samples']} 个交易日：强势关注组与弱势回避组的 20 日平均收益差为 {sp_txt}。{d['verdict']}"
    if intent == "profile":
        hs = d.get("holdings") or []
        if not hs:
            return f"当前风险偏好 {d.get('risk_preference', '平衡')}，单只仓位上限 {d.get('max_position_pct', 10)}%，还没有登记持仓。"
        parts = [f"{h.get('name', '')}（{h.get('code', '')}）{h.get('shares')} 股，成本 {h.get('cost')}" + (f"，止损 {h.get('stop_loss')}" if h.get("stop_loss") else "") for h in hs]
        return f"当前风险偏好 {d.get('risk_preference', '平衡')}，单只仓位上限 {d.get('max_position_pct', 10)}%；持仓 {len(hs)} 只：" + "；".join(parts) + "。"
    if intent == "compare":
        rows = d.get("rows") or []
        if not rows:
            return "没有取到可对比的标的。"
        best = max(rows, key=lambda r: r["score"])
        parts = [f"{r['name']} {r['close']:.2f}（{r['chg_pct']:+.2f}%），评分 {r['score']}（{r['rating']}）" for r in rows]
        return f"数据截至 {rows[0]['date']} 收盘：" + "；".join(parts) + f"。按规则评分看 {best['name']} 相对更强；评分只反映当前趋势与动量，不是涨跌预测。"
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
# LLM Agent：模型规划 + 确定性工具
# --------------------------------------------------------------------------

AGENT_SYSTEM_PROMPT = """你是「同花顺 AI 投顾助手」里的投研 Agent，服务个人投资者做 A 股技术面研究和复盘。当前日期：{today}。

工作方式：
1. 用户提到股票时先确认标的。名字不确定或不在常见列表时，先调用 search_stock 查代码；拿到代码或名称后调用 analyze_stock 取数据。
2. 对比两只或多只股票的强弱用 compare_stocks；扫自选池用 scan_watchlist；每日复盘用 get_daily_report；回测用 backtest_strategies；查看或增删自选池用 get_watchlist / add_watchlist / remove_watchlist。
3. 所有价格、指标、评分、收益数字必须来自工具返回，绝不自己估算或编造；工具报错就如实说明没取到数据及原因。
4. 用中文回答，先给结论再给依据，控制在 150 到 350 字。必须写明数据日期和数据源（例如：数据截至 2026-12-25 收盘，来源同花顺官方 Financial-API，前复权）。官方历史数据没有换手率时不要补数字。
5. 只做技术面观察：不荐股、不承诺收益、不给确定买卖点、不做自动交易。评分是规则计算的结果，不是涨跌预测；要明确提示工具给出的风险（如 KDJ 超买、跌破 MA20、回测回撤大）。自选池只数、涨跌家数、平均分等数字一律使用工具返回的 count、ups、downs、avg_score 字段，不要自己数列表。
6. 回测结论必须和跑赢组数一致，如实说明手续费假设与局限。不要编造基本面、新闻、公告或研报内容。
7. 不要向用户输出 JSON、工具名或调用参数，只输出面向用户的自然语言回答；系统会自动把工具生成的图表卡片展示在回答下方。
8. 涉及「能不能操作、怎么操作、仓位、止损、持有还是卖」时，先调用 get_user_profile 看持仓与仓位上限，再用 analyze_stock 返回的 playbook、valuation、market 字段回答。回答必须覆盖四件事：当前评分与观察级别；至少两条 playbook.conditions（含具体价位）；至少一条 playbook.invalidations；若用户持有该股，写明成本、止损价、当前价相对止损的距离和是否已跌破。严禁出现「建议加仓 / 可以加仓 / 建议减仓 / 可以买入 / 可以卖出 / 抄底 / 清仓」这类操作指令或倾向性建议，也不得说必涨、必跌、保证收益；只陈述条件与失效点，让用户自己决定。
9. 用户告知持仓信息（代码、数量、成本、止损）时调用 set_holding；要求删除持仓时调用 remove_holding。用户问评分准不准、有没有用时调用 score_calibration，并按返回的数字如实说明区分度。
10. 估值、相对沪深300的超额、操作框架都随 analyze_stock 一起返回；换手率缺失就写「接口未提供」。回答结尾加一句简短风险提示：评分与条件仅为规则推导，不构成买卖建议。"""

AGENT_TOOLS = [
    {"type": "function", "function": {
        "name": "search_stock", "description": "按股票名称、简称或代码检索 A 股，返回候选代码与名称。用户提到的股票名不常见或不确定时先调用。",
        "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "股票名称或代码关键词，如 恒宝股份、002104、茅台"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "analyze_stock", "description": "单股技术面诊断：取最近 1200 个交易日日 K，计算均线、MACD、KDJ、RSI、量能，输出 0 到 100 规则评分、加减分理由、信号与风险。",
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string", "description": "6 位股票代码或股票名称"}}, "required": ["symbol"]}}},
    {"type": "function", "function": {
        "name": "compare_stocks", "description": "对比 2 到 5 只股票同一交易日表现：涨跌幅、近 5 日/近 20 日涨幅、技术面评分与评级、信号与风险。用户问谁更强、对比一下时使用。",
        "parameters": {"type": "object", "properties": {"symbols": {"type": "array", "items": {"type": "string"}, "description": "股票代码或名称列表，2 到 5 只"}}, "required": ["symbols"]}}},
    {"type": "function", "function": {
        "name": "scan_watchlist", "description": "扫描当前自选观察池全部股票：逐只取数评分并按评分降序返回，附上涨下跌家数与风险信号。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_daily_report", "description": "生成自选池每日复盘：温度（上涨/下跌、平均分）、评分前 2 重点观察、规则触发的风险清单。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "backtest_strategies", "description": "用自选池近 1200 个交易日做策略回测：信号日收盘计算、次日开盘成交、单边费率 0.06%，对比买入持有。",
        "parameters": {"type": "object", "properties": {"strategies": {"type": "array", "items": {"type": "string", "enum": ["macd_cross", "resonance"]}, "description": "可选：macd_cross=MACD 金叉；resonance=KDJ+MACD 共振。不传则两个都跑"}}}}},
    {"type": "function", "function": {
        "name": "get_watchlist", "description": "读取当前自选观察池列表。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "add_watchlist", "description": "把一只 A 股加入自选观察池（写回 watchlist.json）。",
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string", "description": "股票代码或名称"}}, "required": ["symbol"]}}},
    {"type": "function", "function": {
        "name": "remove_watchlist", "description": "把一只 A 股从自选观察池移除（写回 watchlist.json）。",
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string", "description": "股票代码或名称"}}, "required": ["symbol"]}}},
    {"type": "function", "function": {
        "name": "get_user_profile", "description": "读取用户档案：风险偏好、单只仓位上限、已登记持仓（代码、数量、成本、止损价）。用户问操作建议、持仓、仓位、止损或要不要卖时先调用。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "set_holding", "description": "记录或更新用户的一笔持仓（数量、成本价、可选止损价）。用户说「我持有 100 股贵州茅台，成本 1400，止损 1300」时调用。",
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string", "description": "股票代码或名称"}, "shares": {"type": "number", "description": "持股数量（股）"}, "cost": {"type": "number", "description": "持仓成本价（元）"}, "stop_loss": {"type": "number", "description": "止损价（元），可选"}}, "required": ["symbol", "shares", "cost"]}}},
    {"type": "function", "function": {
        "name": "remove_holding", "description": "从持仓档案中移除一只股票。",
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string", "description": "股票代码或名称"}}, "required": ["symbol"]}}},
    {"type": "function", "function": {
        "name": "score_calibration", "description": "评分有效性校准：用自选池近 1200 个交易日样本，按评分分组统计未来 5 日、20 日平均收益与胜率，检验评分有没有区分度。用户问评分准不准、有没有用、靠不靠谱时调用。",
        "parameters": {"type": "object", "properties": {}}}},
]


def run_compare(symbols: List[str], refresh: bool = False) -> Dict[str, Any]:
    """多股对比：逐只走单股诊断，汇总同一交易日表现。"""
    rows, errors = [], []
    for raw in symbols[:5]:
        try:
            code = _resolve_symbol(str(raw)) or str(raw)
            d = run_analyze(code, refresh=refresh)
            lt, ev = d["latest"], d["eval"]
            val = d.get("valuation") or {}
            mkt = d.get("market") or {}
            rows.append({"name": d["name"], "code": d["code"], "thscode": d["thscode"], "date": lt["date"], "close": lt["close"], "chg_pct": lt["chg_pct"], "chg5": d["chg5"], "chg20": d["chg20"], "score": ev["score"], "rating": ev["rating"], "rsi14": lt["rsi14"], "turnover": lt["turnover"], "signals": ev["signals"], "risks": ev["risks"], "reasons": ev["reasons"], "provider": d["provider"], "stale": d.get("stale"), "pe_ttm": val.get("pe_ttm"), "pb_mrq": val.get("pb_mrq"), "excess20": mkt.get("excess20"), "market_regime": mkt.get("regime")})
        except Exception as exc:
            errors.append({"symbol": str(raw), "error": str(exc)})
    return {"rows": rows, "errors": errors}


def _condense_stock(d: Dict[str, Any]) -> Dict[str, Any]:
    """给模型看的单股摘要：不含图表序列，控制上下文长度。"""
    lt, ev = d["latest"], d["eval"]
    out = {k: lt.get(k) for k in ("date", "open", "high", "low", "close", "chg_pct", "amount", "turnover", "ma5", "ma10", "ma20", "ma60", "dif", "dea", "macd_hist", "k", "d", "j", "rsi14", "support20", "resistance20")}
    out.update({"name": d["name"], "thscode": d["thscode"], "provider": d["provider"], "adjust": d.get("adjust"), "chg5": d.get("chg5"), "chg20": d.get("chg20"), "score": ev["score"], "rating": ev["rating"], "reasons": ev["reasons"], "signals": ev["signals"], "risks": ev["risks"], "stale": d.get("stale")})
    val, mkt = d.get("valuation"), d.get("market")
    out["valuation"] = {k: val.get(k) for k in ("pe_ttm", "pe_mrq", "pb_mrq", "ps_ttm", "pcf_ttm")} if val else None
    out["market"] = {k: mkt.get(k) for k in ("benchmark", "date", "close", "chg_pct", "chg20", "excess20", "excess5", "regime")} if mkt else None
    out["playbook"] = d.get("playbook")
    out["holding"] = d.get("holding")
    return out


def agent_tool_exec(name: str, args: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    ctx = ctx or {}
    refresh = bool(ctx.get("refresh"))
    if name == "search_stock":
        q = str(args.get("query") or "").strip()
        if not q:
            raise ValueError("query 不能为空")
        items = _search_symbols(q).get("items", [])[:6]
        return {"content": {"items": items}, "cards": [], "brief": f"检索「{q}」命中 {len(items)} 个"}
    if name == "analyze_stock":
        sym = str(args.get("symbol") or "").strip()
        if not sym:
            raise ValueError("symbol 不能为空")
        code = _resolve_symbol(sym) or sym
        d = run_analyze(code, refresh=refresh)
        lt, ev = d["latest"], d["eval"]
        return {"content": _condense_stock(d), "cards": [{"type": "analyze", "data": d}],
                "brief": f"{d['name']} {lt['date']} 收盘 {lt['close']}（{lt['chg_pct']:+.2f}%），评分 {ev['score']}（{ev['rating']}）"}
    if name == "compare_stocks":
        syms = args.get("symbols") or []
        if isinstance(syms, str):
            syms = [x.strip() for x in re.split(r"[,，\s]+", syms) if x.strip()]
        payload = run_compare([str(x) for x in syms], refresh=refresh)
        rows, errors = payload["rows"], payload["errors"]
        brief_rows = [{k: r[k] for k in ("name", "thscode", "date", "close", "chg_pct", "chg5", "chg20", "score", "rating", "rsi14", "signals", "risks", "provider")} for r in rows]
        return {"content": {"stocks": brief_rows, "count": len(rows), "errors": errors},
                "cards": [{"type": "compare", "data": payload}] if rows else [],
                "brief": f"对比 {len(rows)} 只" + (f"，{len(errors)} 只失败" if errors else "")}
    if name == "scan_watchlist":
        d = run_scan(refresh=refresh)
        items = [{"code": r["code"], "name": r["name"], "close": r["latest"]["close"], "chg_pct": r["latest"]["chg_pct"], "score": r["score"], "rating": r["rating"], "signals": r["signals"], "risks": r["risks"], "stale": r.get("stale")} for r in d["results"]]
        return {"content": {"latest_date": d["latest_date"], "count": d["count"], "ups": d["ups"], "downs": d["downs"], "avg_score": d["avg_score"], "items": items, "errors": d["errors"]},
                "cards": [{"type": "scan", "data": d}], "brief": f"{d['count']} 只：涨 {d['ups']} / 跌 {d['downs']}，平均 {d['avg_score']} 分"}
    if name == "get_daily_report":
        d = run_report(refresh=refresh)
        top = [{"name": x["name"], "score": x["eval"]["score"], "rating": x["eval"]["rating"], "signals": x["eval"]["signals"], "risks": x["eval"]["risks"]} for x in d["top"]]
        return {"content": {"latest_date": d["latest_date"], "count": d["count"], "ups": d["ups"], "downs": d["downs"], "avg_score": d["avg_score"], "top": top, "risks": d["risks"][:12], "errors": d["errors"]},
                "cards": [{"type": "report", "data": d}], "brief": f"{d['count']} 只：涨 {d['ups']} / 跌 {d['downs']}，风险提示 {len(d['risks'])} 条"}
    if name == "backtest_strategies":
        strats = args.get("strategies")
        if isinstance(strats, str):
            strats = [x.strip() for x in strats.split(",") if x.strip()]
        d = run_backtest(refresh=refresh, strategies=strats)
        rows = [{k: r[k] for k in ("name", "code", "strategy", "strategy_label", "trades", "win_rate", "total_return", "annualized_return", "max_drawdown", "buy_hold_annualized", "excess_vs_buy_hold_annual")} for r in d["rows"]]
        return {"content": {"agg": d["agg"], "verdict": d["verdict"], "rows": rows, "assumptions": d["assumptions"]},
                "cards": [{"type": "backtest", "data": d}], "brief": f"{d['agg']['groups']} 组：平均年化 {d['agg']['avg_annualized']}%，跑赢 {d['agg']['beat_count']}/{d['agg']['total_groups']}"}
    if name == "get_watchlist":
        wl = load_watchlist()
        return {"content": {"watchlist": wl, "count": len(wl)}, "cards": [], "brief": f"自选池 {len(wl)} 只"}
    if name == "add_watchlist":
        sym = str(args.get("symbol") or "").strip()
        if not sym:
            raise ValueError("symbol 不能为空")
        d = watchlist_add(sym)
        return {"content": {"added": d["added"], "item": d["item"], "count": len(d["watchlist"]), "watchlist": d["watchlist"]},
                "cards": [{"type": "watchlist", "data": d}], "brief": f"{'已加入' if d['added'] else '已在池中'} {d['item']['name']}（{d['item']['code']}），现 {len(d['watchlist'])} 只"}
    if name == "remove_watchlist":
        sym = str(args.get("symbol") or "").strip()
        if not sym:
            raise ValueError("symbol 不能为空")
        d = watchlist_remove(sym)
        return {"content": {"removed": d["removed"], "count": len(d["watchlist"]), "watchlist": d["watchlist"]},
                "cards": [{"type": "watchlist", "data": d}], "brief": f"已移除 {d['removed']['name']}（{d['removed']['code']}），现 {len(d['watchlist'])} 只"}
    if name == "get_user_profile":
        prof = load_profile()
        return {"content": prof, "cards": [{"type": "profile", "data": prof}], "brief": f"持仓 {len(prof['holdings'])} 只，单只上限 {prof['max_position_pct']}%"}
    if name == "set_holding":
        d = set_holding(str(args.get("symbol") or ""), args.get("shares"), args.get("cost"), args.get("stop_loss"))
        h = d["holding"]
        return {"content": {"saved": h, "count": len(d["profile"]["holdings"]), "profile": d["profile"]}, "cards": [{"type": "profile", "data": d["profile"]}],
                "brief": f"已记录 {h['name']}（{h['code']}）{h['shares']:g} 股，成本 {h['cost']}，止损 {h['stop_loss'] if h['stop_loss'] else '未设'}"}
    if name == "remove_holding":
        d = remove_holding(str(args.get("symbol") or ""))
        return {"content": {"removed": d["removed"], "count": len(d["profile"]["holdings"]), "profile": d["profile"]}, "cards": [{"type": "profile", "data": d["profile"]}],
                "brief": f"已移除持仓 {d['removed'].get('name', '')}（{d['removed'].get('code', '')}），现 {len(d['profile']['holdings'])} 只"}
    if name == "score_calibration":
        d = run_calibration(refresh=refresh)
        brief_data = {"samples": d["samples"], "buckets": d["buckets"], "overall": d["overall"], "spread_20": d["spread_20"], "verdict": d["verdict"], "note": d["note"]}
        return {"content": brief_data, "cards": [{"type": "calibration", "data": d}], "brief": f"{d['samples']} 个样本日，20 日强弱价差 {d['spread_20']}"}
    raise ValueError(f"未知工具：{name}")


_COMPLIANCE_PATTERNS = [
    r"(?:建议|可以|不妨|应该|适合)[^。；，\n]{0,6}(?:加仓|减仓|买入|卖出|抄底|清仓|满仓|上车)",
    r"(?:加仓|减仓|买入|卖出|抄底|清仓)[^。；，\n]{0,4}(?:时机|机会|位置)",
    r"必(?:涨|跌)", r"保证[^。；，\n]{0,4}(?:收益|盈利)",
]


def compliance_scan(text: str) -> List[str]:
    """检查模型回答里是否出现倾向性的操作建议或收益承诺，返回命中的短语。"""
    hits: List[str] = []
    for pat in _COMPLIANCE_PATTERNS:
        for m in re.finditer(pat, text or ""):
            frag = m.group(0)
            if frag not in hits:
                hits.append(frag)
    return hits[:5]


def agent_chat(message: str, history: List[Dict[str, Any]] | None = None, refresh: bool = False) -> Dict[str, Any]:
    strong = any(k in message for k in ("对比", "比较", "操作", "建议", "策略", "回测", "为什么", "怎么", "该不该", "能买", "仓位", "持仓", "估值", "风险", "评分", "计划", "止损"))
    cfg = llm_agent.get_config(strong=strong)
    if not cfg["configured"]:
        raise llm_agent.LLMError("未配置 LLM_API_KEY")
    prompt = AGENT_SYSTEM_PROMPT.replace("{today}", datetime.now().strftime("%Y-%m-%d"))
    msgs: List[Dict[str, Any]] = [{"role": "system", "content": prompt}]
    for h in (history or [])[-10:]:
        if not isinstance(h, dict):
            continue
        role, content = h.get("role"), str(h.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content[:1500]})
    msgs.append({"role": "user", "content": message})
    res = llm_agent.run_agent(msgs, AGENT_TOOLS, lambda n, a: agent_tool_exec(n, a, {"refresh": refresh}), cfg, max_steps=6)
    answer = res["answer"] or "（模型没有返回文字回答，请看下方工具结果。）"
    warnings = compliance_scan(answer)
    return {"intent": "agent", "title": "Agent 回答", "data": {"answer": answer, "steps": res["trace"], "cards": res["cards"], "model": cfg["model"], "model_tier": cfg.get("tier", "fast"), "compliance_warnings": warnings}}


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
            if path == "/api/profile":
                self._json({"ok": True, "data": load_profile()})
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
                if not message.strip():
                    raise ValueError("请输入你的问题，例如：分析贵州茅台")
                history = body.get("history") if isinstance(body.get("history"), list) else []
                agent_error = None
                if llm_agent.is_configured():
                    try:
                        resp = agent_chat(message, history, refresh=refresh)
                    except llm_agent.LLMError as exc:
                        agent_error = str(exc)
                        resp = route_message(message, refresh=refresh)
                else:
                    resp = route_message(message, refresh=refresh)
                resp["summary"] = chat_summary(resp)
                if agent_error:
                    resp["agent_error"] = agent_error
                    resp["summary"] = f"（Agent 模型暂时不可用，已退回规则路由：{agent_error}）\n" + resp["summary"]
                self._json({"ok": True, "data": resp, "meta": self._meta(resp.get("data"))})
                return
            if path == "/api/analyze":
                symbol = str(body.get("symbol") or body.get("code") or "").strip()
                if not symbol:
                    raise ValueError("缺少 symbol 参数")
                data = run_analyze(symbol, refresh=refresh)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/calibration":
                data = run_calibration(refresh=refresh)
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/holding/set":
                data = set_holding(str(body.get("symbol") or ""), body.get("shares"), body.get("cost"), body.get("stop_loss"))
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/holding/remove":
                data = remove_holding(str(body.get("symbol") or body.get("code") or ""))
                self._json({"ok": True, "data": data, "meta": self._meta(data)})
                return
            if path == "/api/profile":
                with _PROFILE_LOCK:
                    prof = load_profile()
                    if isinstance(body.get("risk_preference"), str) and body["risk_preference"].strip():
                        prof["risk_preference"] = body["risk_preference"].strip()
                    if body.get("max_position_pct") is not None:
                        try:
                            cap = float(body["max_position_pct"])
                        except (TypeError, ValueError) as exc:
                            raise ValueError("max_position_pct 必须是数字") from exc
                        if not (0 < cap <= 100):
                            raise ValueError("max_position_pct 需在 0 到 100 之间")
                        prof["max_position_pct"] = cap
                    save_profile(prof)
                self._json({"ok": True, "data": prof, "meta": self._meta(prof)})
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
