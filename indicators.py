"""技术指标引擎：MA / EMA / MACD / KDJ / RSI14（纯标准库，无前视）。

口径：
- MACD(12,26,9)：EMA12-EMA26=DIF；DEA=EMA(DIF,9)；柱=2*(DIF-DEA)（A 股常用口径）。
- KDJ(9,3,3)：RSV=(C-LLV9)/(HHV9-LLV9)*100；K=2/3*Kprev+1/3*RSV；D=2/3*Dprev+1/3*K；J=3K-2D。
- RSI14：近 14 日平均涨幅/平均跌幅的简化口径（SMA）。
所有指标在第 i 根 K 线只使用 <= i 的收盘价，用于回测时按次日开盘执行。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence


def sma(values: Sequence[float], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    acc = 0.0
    for i, v in enumerate(values):
        acc += v
        if i >= window:
            acc -= values[i - window]
        out.append(acc / window if i >= window - 1 else None)
    return out


def ema(values: Sequence[float], period: int) -> List[float]:
    k = 2.0 / (period + 1)
    out: List[float] = []
    prev: Optional[float] = None
    for v in values:
        prev = v if prev is None else v * k + prev * (1 - k)
        out.append(prev)
    return out


def compute_indicators(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """在日 K 列表上就地生成带指标的副本，不修改入参。"""
    if not rows:
        return []
    bars = [dict(r) for r in rows]
    n = len(bars)
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    volumes = [b["volume"] for b in bars]

    for w in (5, 10, 20, 60):
        for i, v in enumerate(sma(closes, w)):
            bars[i][f"ma{w}"] = v
    vol_ma5 = sma(volumes, 5)
    for i, v in enumerate(vol_ma5):
        bars[i]["vol_ma5"] = v

    e12, e26 = ema(closes, 12), ema(closes, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = ema(dif, 9)
    hist = [2 * (a - b) for a, b in zip(dif, dea)]
    for i in range(n):
        bars[i]["dif"] = dif[i]
        bars[i]["dea"] = dea[i]
        bars[i]["macd_hist"] = hist[i]

    k_val = d_val = 50.0
    for i in range(n):
        lo = min(lows[max(0, i - 8) : i + 1])
        hi = max(highs[max(0, i - 8) : i + 1])
        rsv = 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100.0
        k_val = 2 / 3 * k_val + 1 / 3 * rsv
        d_val = 2 / 3 * d_val + 1 / 3 * k_val
        bars[i]["k"] = k_val
        bars[i]["d"] = d_val
        bars[i]["j"] = 3 * k_val - 2 * d_val

    gains = [0.0] + [max(closes[i] - closes[i - 1], 0.0) for i in range(1, n)]
    losses = [0.0] + [max(closes[i - 1] - closes[i], 0.0) for i in range(1, n)]
    for i in range(n):
        if i < 14:
            bars[i]["rsi14"] = 50.0
        else:
            ag = sum(gains[i - 13 : i + 1]) / 14
            al = sum(losses[i - 13 : i + 1]) / 14
            bars[i]["rsi14"] = 100.0 if al == 0 else 100.0 - 100.0 / (1 + ag / al)
    return bars


def cross_up(a_now: float, a_prev: float, b_now: float, b_prev: float) -> bool:
    return a_prev <= b_prev and a_now > b_now


def cross_down(a_now: float, a_prev: float, b_now: float, b_prev: float) -> bool:
    return a_prev >= b_prev and a_now < b_now
