"""基于规则的技术指标回测（仅做多、次日开盘成交、无前视偏差）。

用途：检验 KDJ/MACD 规则在真实历史数据上的表现与局限，不作为收益预测。
成本假设：单边费率 0.06%（含佣金与滑点简化），买卖双侧收取；未考虑涨跌停无法成交、
停牌、税费细节与流动性冲击。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

START_INDEX = 60
TRADING_DAYS_PER_YEAR = 242


def signal_at(bars: List[Dict[str, Any]], i: int, strategy: str) -> Tuple[bool, bool]:
    """使用截至第 i 根 K 线的数据判断；仅可传给 i+1 执行。"""
    r, p = bars[i], bars[i - 1]
    if strategy == "macd_cross":
        entry = p["dif"] <= p["dea"] and r["dif"] > r["dea"]
        exit_ = p["dif"] >= p["dea"] and r["dif"] < r["dea"]
        return entry, exit_
    if strategy == "resonance":
        entry = r["dif"] > r["dea"] and r["k"] > r["d"] and p["k"] <= p["d"]
        exit_ = r["dif"] < r["dea"] or (p["k"] >= p["d"] and r["k"] < r["d"])
        return entry, exit_
    raise ValueError(f"未知策略: {strategy}")


def run_backtest(
    bars: List[Dict[str, Any]],
    strategy: str = "resonance",
    *,
    fee_rate: float = 0.0006,
    initial_cash: float = 100_000.0,
) -> Dict[str, Any]:
    if len(bars) <= START_INDEX + 5:
        raise ValueError("数据不足，无法回测")
    cash = initial_cash
    shares = 0.0
    entry_info: Dict[str, Any] | None = None
    trades: List[Dict[str, Any]] = []
    equity: List[float] = []

    for i in range(START_INDEX, len(bars)):
        if i > START_INDEX:
            entry_sig, exit_sig = signal_at(bars, i - 1, strategy)
            px = bars[i]["open"]
            if shares == 0 and entry_sig and px > 0:
                shares = cash / (px * (1 + fee_rate))
                cost = shares * px * (1 + fee_rate)
                cash -= cost
                entry_info = {"date": bars[i]["date"], "price": px, "cost": cost, "idx": i}
            elif shares > 0 and exit_sig and px > 0:
                proceeds = shares * px * (1 - fee_rate)
                cash += proceeds
                if entry_info is not None:
                    trades.append(
                        {
                            "entry_date": entry_info["date"],
                            "entry_price": round(entry_info["price"], 2),
                            "exit_date": bars[i]["date"],
                            "exit_price": round(px, 2),
                            "ret_pct": round(proceeds / entry_info["cost"] * 100 - 100, 2),
                            "hold_days": i - entry_info["idx"],
                        }
                    )
                shares = 0.0
                entry_info = None
        equity.append(cash + shares * bars[i]["close"])

    final_close = bars[-1]["close"]
    final_equity = equity[-1]
    if shares > 0:
        proceeds = shares * final_close * (1 - fee_rate)
        final_equity = cash + proceeds
        if entry_info is not None:
            trades.append(
                {
                    "entry_date": entry_info["date"],
                    "entry_price": round(entry_info["price"], 2),
                    "exit_date": bars[-1]["date"],
                    "exit_price": round(final_close, 2),
                    "ret_pct": round(proceeds / entry_info["cost"] * 100 - 100, 2),
                    "hold_days": len(bars) - 1 - entry_info["idx"],
                }
            )
        shares = 0.0

    total_return = final_equity / initial_cash - 1
    years = max(0.25, (len(equity) - 1) / TRADING_DAYS_PER_YEAR)
    annualized = (1 + total_return) ** (1 / years) - 1 if final_equity > 0 else -1.0

    peak = equity[0]
    max_dd = 0.0
    for v in equity:
        peak = max(peak, v)
        max_dd = min(max_dd, v / peak - 1)

    start_open = bars[START_INDEX]["open"]
    bh_total = final_close / start_open - 1
    bh_annual = (1 + bh_total) ** (1 / years) - 1 if bh_total > -1 else -1.0
    wins = sum(1 for t in trades if t["ret_pct"] > 0)
    win_rate = wins / len(trades) if trades else 0.0

    return {
        "strategy": strategy,
        "period": {"start": bars[START_INDEX]["date"], "end": bars[-1]["date"], "bars": len(equity) - 1},
        "trades": len(trades),
        "win_rate": round(win_rate * 100, 1),
        "avg_trade_ret": round(sum(t["ret_pct"] for t in trades) / len(trades), 2) if trades else 0.0,
        "total_return": round(total_return * 100, 2),
        "annualized_return": round(annualized * 100, 2),
        "max_drawdown": round(max_dd * 100, 2),
        "buy_hold_return": round(bh_total * 100, 2),
        "buy_hold_annualized": round(bh_annual * 100, 2),
        "excess_vs_buy_hold_annual": round((annualized - bh_annual) * 100, 2),
        "trade_log": trades,
        "fee_rate_single_side": fee_rate,
    }
