"""评分有效性校准：按评分分组统计未来 5 日 / 20 日收益与胜率。

用途：回答「这套规则评分到底有没有区分度」。输入是 prepare() 产出的带指标日 K 列表，
对每个交易日计算当日评分，再统计之后 5、20 个交易日的收盘到收盘收益。
仅用于个人学习研究，不构成投资建议。
"""
from __future__ import annotations

from typing import Any, Dict, List

from strategy import evaluate

BUCKETS = [
    ("强势关注", 75, 100),
    ("偏多观察", 60, 74),
    ("中性", 45, 59),
    ("偏弱", 30, 44),
    ("弱势回避", 0, 29),
]


def _bucket_of(score: int) -> str:
    for name, lo, hi in BUCKETS:
        if lo <= score <= hi:
            return name
    return "弱势回避"


def run_calibration_stats(stocks: List[Dict[str, Any]], horizons=(5, 20)) -> Dict[str, Any]:
    """stocks: [{name, code, bars}]，bars 为 compute_indicators 之后的日 K。"""
    acc: Dict[str, Dict[int, List[float]]] = {b[0]: {h: [] for h in horizons} for b in BUCKETS}
    all_fwd: Dict[int, List[float]] = {h: [] for h in horizons}
    samples = 0
    skipped_short = 0
    per_stock: List[Dict[str, Any]] = []
    for st in stocks:
        bars = st.get("bars") or []
        n = len(bars)
        if n < 70:
            skipped_short += 1
            continue
        count = 0
        for i in range(59, n - 1):
            try:
                ev = evaluate(bars[: i + 1])
            except Exception:
                continue
            score = int(ev["score"])
            bucket = _bucket_of(score)
            close_now = bars[i]["close"]
            if not close_now:
                continue
            for h in horizons:
                j = i + h
                if j < n:
                    ret = (bars[j]["close"] / close_now - 1) * 100
                    acc[bucket][h].append(ret)
                    all_fwd[h].append(ret)
            count += 1
        samples += count
        per_stock.append({"name": st.get("name", ""), "code": st.get("code", ""), "days": count, "first": bars[0]["date"], "last": bars[-1]["date"]})

    rows: List[Dict[str, Any]] = []
    for name, lo, hi in BUCKETS:
        row: Dict[str, Any] = {"rating": name, "score_range": f"{lo}-{hi}", "samples": len(acc[name][horizons[0]])}
        for h in horizons:
            vals = acc[name][h]
            if vals:
                row[f"avg_ret_{h}"] = round(sum(vals) / len(vals), 2)
                row[f"win_rate_{h}"] = round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1)
            else:
                row[f"avg_ret_{h}"] = None
                row[f"win_rate_{h}"] = None
        rows.append(row)

    overall = {}
    for h in horizons:
        vals = all_fwd[h]
        overall[f"avg_ret_{h}"] = round(sum(vals) / len(vals), 2) if vals else None
        overall[f"win_rate_{h}"] = round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1) if vals else None

    strong = next((r for r in rows if r["rating"] == "强势关注"), None)
    weak = next((r for r in rows if r["rating"] == "弱势回避"), None)
    spread20 = None
    if strong and weak and strong.get("avg_ret_20") is not None and weak.get("avg_ret_20") is not None:
        spread20 = round(strong["avg_ret_20"] - weak["avg_ret_20"], 2)

    if spread20 is None:
        verdict = "样本不足，暂时无法判断评分是否具有区分度。"
    elif spread20 > 1.0:
        verdict = f"20 日维度上，强势关注组平均收益比弱势回避组高 {spread20:.2f} 个百分点，评分有一定区分度，但仍需看样本量与稳定性。"
    elif spread20 < -1.0:
        verdict = f"20 日维度上，强势关注组平均收益反而比弱势回避组低 {abs(spread20):.2f} 个百分点，说明这套评分在这段样本里没有正向区分度，只能当观察工具。"
    else:
        verdict = f"两组 20 日平均收益只差 {spread20:.2f} 个百分点，评分几乎没有区分度，只能当观察工具，不能当收益依据。"

    return {
        "stocks": len(per_stock),
        "skipped_short": skipped_short,
        "samples": samples,
        "horizons": list(horizons),
        "buckets": rows,
        "overall": overall,
        "spread_20": spread20,
        "verdict": verdict,
        "per_stock": per_stock,
        "note": "统计口径：每个交易日收盘按当日评分分组，分别看之后 5、20 个交易日收盘收益；未扣交易成本；仅覆盖自选池股票与现存样本区间，历史规律不代表未来。",
    }
