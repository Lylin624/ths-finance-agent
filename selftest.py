"""离线自检：指标计算、JSONP 解析与“信号次日成交”无前视约束。"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backtest import run_backtest
from indicators import compute_indicators, ema, sma
from strategy import evaluate


def test_indicators() -> List[str]:
    rows = []
    for i in range(80):
        px = 10 + i * 0.1 + (2 if i % 9 == 0 else 0)
        rows.append({"date": f"2026{i+1:04d}", "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000 + i, "amount": 10000.0, "turnover": 1.0})
    bars = compute_indicators(rows)
    assert bars[-1]["ma20"] is not None and bars[18]["ma20"] is None and bars[19]["ma20"] is not None
    assert 0 <= bars[-1]["rsi14"] <= 100
    assert bars[-1]["k"] == bars[-1]["k"] and bars[-1]["j"] == 3 * bars[-1]["k"] - 2 * bars[-1]["d"]
    assert abs(sma([1, 2, 3, 4], 2)[-1] - 3.5) < 1e-9
    assert ema([10, 10, 10], 5)[-1] == 10
    return ["test_indicators: PASS"]


def test_no_lookahead() -> List[str]:
    # 手工构造 70 根 bar：第 63 根前一状态、第 64 根触发 KDJ 金叉 + MACD 多头
    bars = []
    for i in range(70):
        bars.append({
            "date": f"D{i:03d}", "open": 50.0, "high": 51.0, "low": 49.0, "close": 40.0,
            "dif": 0.0, "dea": 1.0, "k": 0.0, "d": 1.0, "ma20": 45.0,
        })
    bars[64].update({"dif": 2.0, "dea": 1.0, "k": 2.0, "d": 1.0, "close": 41.0})  # 信号日收盘才可知
    bars[65].update({"open": 50.0, "dif": 2.0, "dea": 1.0, "k": 2.0, "d": 1.0})    # 次日开盘成交
    res = run_backtest(bars, "resonance")
    assert res["trades"] >= 1, "应至少产生一笔交易"
    tr = res["trade_log"][0]
    assert tr["entry_date"] == "D065", f"信号日 D064 只能次日 D065 成交，实际 {tr['entry_date']}"
    assert abs(tr["entry_price"] - 50.0) < 1e-9, f"应按次日开盘价 50 成交，实际 {tr['entry_price']}"
    return ["test_no_lookahead: PASS (信号日 D064 → 次日 D065 开盘 50.0 成交)"]


def test_parse_payload() -> List[str]:
    from ths_client import _parse_kline_payload
    raw = 'quotebridge_v6_line_hs_600519_01_last1200({"name":"贵州茅台","data":"20261218,1490.00,1522.00,1486.60,1516.44,3347004,5044426000.00,0.268,,1300.00,1971372;20261221,1517.17,1526.50,1501.40,1501.44,1490222,2257163600.00,0.119,,,0"})'
    p = _parse_kline_payload(raw)
    assert p["name"] == "贵州茅台" and len(p["rows"]) == 2 and p["rows"][-1]["close"] == 1501.44
    return ["test_parse_payload: PASS"]


def test_official_mapping() -> List[str]:
    """官方 Financial-API historical item[] → 内部日 K 行 → 指标/评分链路。"""
    from ths_client import map_official_bars
    item = [
        {"date_ms": 1716134400000, "open_price": 1611.602, "high_price": 1626.602, "low_price": 1601.722,
         "close_price": 1602.612, "volume": 3142572.0, "turnover": 5401389334.87},
        {"date_ms": 1716220800000, "open_price": 1602.0, "high_price": 1610.0, "low_price": 1590.0,
         "close_price": 1605.5, "volume": None, "turnover": None},
        {"bad": 1},
    ]
    rows = map_official_bars(item)
    assert len(rows) == 2, rows
    assert rows[0]["date"] == "20240520" and rows[0]["close"] == 1602.612
    assert rows[0]["turnover"] is None and rows[1]["volume"] == 0.0
    # 80 根合成日 K（无换手率字段）可直接进入指标与评分
    synth = []
    for i in range(80):
        px = 10 + i * 0.1 + (2 if i % 9 == 0 else 0)
        synth.append({"date_ms": 1716134400000 + i * 86400000, "open_price": px, "high_price": px + 1,
                      "low_price": px - 1, "close_price": px, "volume": 1000 + i, "turnover": 10000.0 + i})
    bars = compute_indicators(map_official_bars(synth))
    ev = evaluate(bars)
    assert 0 <= ev["score"] <= 100 and ev["latest"]["turnover"] is None
    return ["test_official_mapping: PASS (官方K线映射→指标→评分全链路，换手率缺失不报错)"]


def test_nl_keyword() -> List[str]:
    """自然语言清洗：从整句里抠出股票名，供官方检索兜底识别。"""
    from app import _extract_keyword
    cases = {
        "恒宝股份今天的走势怎么样": "恒宝股份",
        "把恒宝股份加入自选股": "恒宝股份",
        "从自选股删除比亚迪": "比亚迪",
    }
    for sentence, want in cases.items():
        got = _extract_keyword(sentence)
        assert got == want, f"{sentence!r} -> {got!r}, expected {want!r}"
    return ["test_nl_keyword: PASS (3 句自然语言均正确抠出股票名)"]


def test_playbook() -> List[str]:
    """操作框架：评分中性的样本应给出条件式观察要点与失效条件，不出现确定性买卖指令。"""
    from strategy import build_playbook
    ev = {
        "score": 54, "rating": "中性", "risks": [], "signals": ["均线多头排列(MA5>MA10>MA20)"],
        "reasons": ["收盘站上MA20(+10)"],
        "latest": {"close": 1526.75, "ma20": 1492.04, "ma60": 1395.83, "support20": 1424.50, "resistance20": 1539.75,
                   "j": 89.2, "rsi14": 59.4, "macd_hist": -1.224},
    }
    pb = build_playbook(ev, 10)
    assert pb["action"] and pb["stance"]
    assert any("MA20" in x for x in pb["conditions"]) and any("MA20" in x or "支撑" in x for x in pb["invalidations"])
    assert "10%" in pb["position_note"] and "不构成买卖建议" in pb["position_note"]
    assert "买入" not in pb["action"] and "卖出" not in pb["action"]
    return ["test_playbook: PASS (中性样本生成触发/失效条件与仓位纪律，无买卖指令)"]


def run_all() -> Tuple[bool, List[str]]:
    lines: List[str] = []
    ok = True
    for fn in (test_indicators, test_parse_payload, test_no_lookahead, test_official_mapping, test_nl_keyword, test_playbook):
        try:
            lines.extend(fn())
        except Exception as exc:
            ok = False
            lines.append(f"{fn.__name__}: FAIL - {type(exc).__name__}: {exc}")
    return ok, lines


if __name__ == "__main__":
    passed, output = run_all()
    print("\n".join(output))
    raise SystemExit(0 if passed else 1)
