"""多指标评分与信号解释（透明的规则打分，非荐股、不预测收益）。"""
from __future__ import annotations

from typing import Any, Dict, List


def _pct(a: float, b: float) -> float:
    return (a / b - 1) * 100 if b else 0.0


def evaluate(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """输入 compute_indicators 后的日 K 列表，输出最新交易日评分与解释。"""
    if len(bars) < 60:
        raise ValueError("至少需要 60 根日 K 才能评分")
    r, p = bars[-1], bars[-2]
    score = 0.0
    reasons: List[str] = []
    signals: List[str] = []
    risks: List[str] = []

    # --- 趋势结构 30 分 ---
    if r["close"] > r["ma20"]:
        score += 10
        reasons.append("收盘站上MA20(+10)")
    else:
        risks.append("收盘价低于MA20，中期趋势偏弱")
    if r["ma5"] > r["ma10"] > r["ma20"]:
        score += 10
        signals.append("均线多头排列(MA5>MA10>MA20)")
        reasons.append("均线多头排列(+10)")
    elif r["ma5"] < r["ma10"] < r["ma20"]:
        signals.append("均线空头排列(MA5<MA10<MA20)")
    if r["close"] > r["ma60"]:
        score += 5
        reasons.append("站上MA60(+5)")
    ma20_prev5 = bars[-6]["ma20"]
    if ma20_prev5 is not None and r["ma20"] > ma20_prev5:
        score += 5
        reasons.append("MA20向上(+5)")

    # --- MACD 动量 25 分 ---
    if r["dif"] > r["dea"]:
        score += 10
        reasons.append("DIF在DEA上方(+10)")
    macd_golden = p["dif"] <= p["dea"] and r["dif"] > r["dea"]
    macd_dead = p["dif"] >= p["dea"] and r["dif"] < r["dea"]
    if macd_golden:
        score += 7
        signals.append("MACD金叉（当日）")
    if r["macd_hist"] > 0 and r["macd_hist"] > p["macd_hist"]:
        score += 8
        reasons.append("红柱放大(+8)")
    if macd_dead:
        signals.append("MACD死叉（当日）")
        risks.append("MACD死叉，动量转弱")

    # --- KDJ 摆动 20 分 ---
    kdj_golden = p["k"] <= p["d"] and r["k"] > r["d"]
    kdj_dead = p["k"] >= p["d"] and r["k"] < r["d"]
    if r["k"] > r["d"]:
        score += 8
        reasons.append("K在D上方(+8)")
    if r["k"] < 25 and r["k"] > r["d"]:
        score += 6
        reasons.append("KDJ低位拐头(+6)")
    if 40 <= r["j"] <= 90:
        score += 6
        reasons.append("J值处于健康区间(+6)")
    if kdj_golden:
        signals.append("KDJ金叉（当日）")
    if kdj_dead:
        signals.append("KDJ死叉（当日）")
    if r["j"] > 100:
        risks.append(f"KDJ超买（J={r['j']:.1f}），追高回撤风险上升")
    if r["j"] < 0:
        risks.append(f"KDJ超卖（J={r['j']:.1f}），关注止跌信号")

    # --- RSI 强弱 10 分 ---
    rsi = r["rsi14"]
    if 45 <= rsi <= 70:
        score += 10
        reasons.append("RSI处于强势健康区(+10)")
    elif 30 <= rsi < 45:
        score += 4
        reasons.append("RSI偏弱(+4)")
    elif rsi < 30:
        score += 2
        risks.append("RSI超卖，弱势中等待确认")
    elif rsi > 80:
        risks.append(f"RSI超买（{rsi:.1f}）")
    else:
        score += 2

    # --- 量能 15 分 ---
    if r["vol_ma5"] and r["volume"] > r["vol_ma5"] * 1.2 and r["close"] >= p["close"]:
        score += 15
        signals.append("放量上涨")
        reasons.append("放量上涨(+15)")
    elif r["vol_ma5"] and r["volume"] > r["vol_ma5"] and r["close"] > p["close"]:
        score += 8
        reasons.append("温和放量(+8)")

    # --- 价格结构 ---
    if p["close"] >= p["ma20"] and r["close"] < r["ma20"]:
        signals.append("跌破MA20")
    if macd_dead and rsi < 45:
        risks.append("MACD死叉与弱RSI共振")

    score = max(0.0, min(100.0, round(score)))
    if score >= 75:
        rating = "强势关注"
    elif score >= 60:
        rating = "偏多观察"
    elif score >= 45:
        rating = "中性"
    elif score >= 30:
        rating = "偏弱"
    else:
        rating = "弱势回避"

    recent = bars[-20:]
    return {
        "score": score,
        "rating": rating,
        "reasons": reasons,
        "signals": signals,
        "risks": sorted(set(risks)),
        "latest": {
            "date": r["date"],
            "close": round(r["close"], 2),
            "chg_pct": round(_pct(r["close"], p["close"]), 2),
            "open": round(r["open"], 2),
            "high": round(r["high"], 2),
            "low": round(r["low"], 2),
            "volume": r["volume"],
            "amount": r.get("amount"),
            "turnover": r.get("turnover"),
            "ma5": round(r["ma5"], 2) if r["ma5"] else None,
            "ma10": round(r["ma10"], 2) if r["ma10"] else None,
            "ma20": round(r["ma20"], 2) if r["ma20"] else None,
            "ma60": round(r["ma60"], 2) if r["ma60"] else None,
            "dif": round(r["dif"], 3),
            "dea": round(r["dea"], 3),
            "macd_hist": round(r["macd_hist"], 3),
            "k": round(r["k"], 1),
            "d": round(r["d"], 1),
            "j": round(r["j"], 1),
            "rsi14": round(r["rsi14"], 1),
            "support20": round(min(x["low"] for x in recent), 2),
            "resistance20": round(max(x["high"] for x in recent), 2),
        },
    }


def build_playbook(ev: Dict[str, Any], max_position_pct: float | None = None) -> Dict[str, Any]:
    """把评分、趋势、支撑压力翻译成条件式的观察/触发/失效框架。

    只做规则推导，不给确定性买卖点；所有价位都来自当日的均线与 20 日支撑压力。
    """
    lt = ev["latest"]
    close, ma20, ma60 = lt["close"], lt["ma20"], lt["ma60"]
    sup, res = lt["support20"], lt["resistance20"]
    j_val, rsi, hist = lt["j"], lt["rsi14"], lt["macd_hist"]
    score, rating = ev["score"], ev["rating"]

    action_map = {
        "强势关注": "重点跟踪，等回踩确认，不追高",
        "偏多观察": "列入观察，等确认信号再加关注",
        "中性": "中性等待，暂不主动出击",
        "偏弱": "偏弱观望，等转强条件出现",
        "弱势回避": "弱势回避，等待趋势修复",
    }
    action = action_map.get(rating, "观察")
    if score >= 60 and hist > 0:
        stance = f"规则评分 {score}（{rating}）：趋势与动量同向，属于观察强度较高的一档；评分不是上涨概率，仍可能回撤。"
    elif score >= 45:
        stance = f"规则评分 {score}（{rating}）：趋势或动量只有一头成立，属于观察窗口，不是买入信号。"
    else:
        stance = f"规则评分 {score}（{rating}）：趋势与动量整体偏弱，优先控制风险而不是找买点。"

    conditions = []
    if close > ma20:
        conditions.append(f"趋势维持：收盘不跌破 MA20（{ma20:.2f}），且均线保持多头排列")
    else:
        conditions.append(f"转强确认：收盘重新站上 MA20（{ma20:.2f}），并伴随成交量放大")
    if res is not None:
        if close >= res:
            conditions.append(f"已贴近 20 日压力（{res:.2f}），放量突破并站稳才算打开空间")
        else:
            conditions.append(f"上行确认：放量突破 20 日压力（{res:.2f}）后再看高一线")
    if j_val > 100 or rsi >= 80:
        conditions.append(f"不追高：KDJ J={j_val:.1f}、RSI={rsi:.1f} 处于超买区，等回落到 J<90 或回踩 MA20 再观察")
    if score >= 60 and hist > 0:
        conditions.append("动量配合：MACD 红柱没有明显缩短前，趋势判断维持")

    invalidations = []
    if close > ma20:
        invalidations.append(f"判断失效：收盘跌破 MA20（{ma20:.2f}）")
    else:
        invalidations.append(f"弱势延续：收盘跌破 20 日支撑（{sup:.2f}）")
        invalidations.append(f"转强前不左侧抄底，评分回到 45 以上且站上 MA20（{ma20:.2f}）再重新评估")
    invalidations.append(f"风险升级：收盘跌破 20 日支撑（{sup:.2f}），或 MACD 出现死叉")
    if ma60 is not None and close > ma60:
        invalidations.append(f"中期防线参考：MA60（{ma60:.2f}），跌破意味着中期趋势也需要重新确认")

    cap = max_position_pct if max_position_pct is not None else "个人设定上限"
    position_note = f"仓位纪律：单只标的不超过总仓位的 {cap}%，分笔而非一次满仓，不融资；上述条件只用于观察与复盘，不构成买卖建议。"

    return {
        "action": action,
        "stance": stance,
        "conditions": conditions,
        "invalidations": invalidations,
        "risk_notes": list(ev.get("risks") or []),
        "position_note": position_note,
    }
