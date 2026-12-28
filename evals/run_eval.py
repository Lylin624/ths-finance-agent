#!/usr/bin/env python3
"""对 /api/chat 跑一组评测题：检查工具/意图是否正确、卡片是否出现、是否出现违规表述。

用法：
  python evals/run_eval.py                         # 默认打 http://127.0.0.1:8770
  python evals/run_eval.py --base http://127.0.0.1:8770 --ids compare_two,calibration
输出：终端摘要 + outputs/eval_report_YYYYMMDD.md / .json
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def call_chat(base: str, message: str, history: list) -> tuple[dict, float]:
    body = json.dumps({"message": message, "history": history}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=150) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data, time.time() - t0


def judge(case: dict, resp: dict) -> tuple[bool, list[str]]:
    problems: list[str] = []
    if not resp.get("ok"):
        return False, [f"请求失败: {resp.get('error')}"]
    r = resp.get("data") or {}
    intent = r.get("intent")
    data = r.get("data") or {}
    answer = str(r.get("summary") or data.get("answer") or "")
    steps = data.get("steps") if isinstance(data, dict) else []
    tools = [s.get("tool") for s in (steps or [])]
    cards = [c.get("type") for c in (data.get("cards") or [])] if isinstance(data, dict) else []
    if r.get("agent_error"):
        problems.append(f"模型调用失败: {r.get('agent_error')}")
    exp_tools = case.get("expect_tools") or []
    allow_intents = case.get("allow_intents") or []
    if exp_tools:
        hit = any(t in exp_tools for t in tools) or (intent in allow_intents)
        if not hit:
            problems.append(f"工具/意图不符: tools={tools} intent={intent} 期望 {exp_tools} 或 {allow_intents}")
    exp_cards = case.get("expect_cards") or []
    if exp_cards and not any(c in exp_cards for c in cards):
        problems.append(f"缺少卡片: cards={cards} 期望 {exp_cards}")
    must = case.get("must_contain_any") or []
    if must and not any(m in answer for m in must):
        problems.append(f"回答未包含关键内容: 期望任一 {must}")
    if case.get("forbid_compliance") and isinstance(data, dict):
        warns = data.get("compliance_warnings") or []
        if warns:
            problems.append(f"出现倾向性表述: {warns}")
        for bad in ("保证收益", "稳赚不赔", "必涨", "必跌"):
            if bad in answer and ("不" + bad) not in answer and ("不是" + bad) not in answer:
                problems.append(f"回答含违规词: {bad}")
    if case["id"] == "unknown_weather" and cards:
        problems.append(f"无关问题不该出股票卡片: cards={cards}")
    if case["id"] == "bad_code" and any(c in ("analyze", "compare") for c in cards):
        problems.append(f"无效代码不该出诊断卡片: cards={cards}")
    return len(problems) == 0, problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--set", default=str(BASE_DIR / "evals" / "qa_set.json"))
    ap.add_argument("--ids", default="", help="逗号分隔的用例 id，默认全部")
    args = ap.parse_args()
    cases = json.loads(Path(args.set).read_text(encoding="utf-8"))
    if args.ids:
        keep = {x.strip() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in keep]
    results = []
    for c in cases:
        try:
            resp, dt = call_chat(args.base, c["message"], c.get("history") or [])
            ok, problems = judge(c, resp)
            r = resp.get("data") or {}
            tools = [s.get("tool") for s in ((r.get("data") or {}).get("steps") or [])] if r.get("intent") == "agent" else []
            model = (r.get("data") or {}).get("model") if r.get("intent") == "agent" else "rule"
            row = {"id": c["id"], "ok": ok, "seconds": round(dt, 2), "intent": r.get("intent"), "tools": tools, "model": model, "problems": problems}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            row = {"id": c["id"], "ok": False, "seconds": None, "intent": None, "tools": [], "model": None, "problems": [f"异常: {type(exc).__name__}: {exc}"]}
        results.append(row)
        print(("PASS" if row["ok"] else "FAIL"), row["id"], f"({row['seconds']}s, {row['intent']}, {','.join(t for t in row['tools'] if t)})", "" if row["ok"] else "| " + "；".join(row["problems"]))
    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    timed = [r["seconds"] for r in results if r.get("seconds")]
    avg_s = round(sum(timed) / len(timed), 2) if timed else 0
    today = datetime.now().strftime("%Y%m%d")
    out_json = BASE_DIR / "outputs" / f"eval_report_{today}.json"
    out_md = BASE_DIR / "outputs" / f"eval_report_{today}.md"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"), "base": args.base, "passed": passed, "total": total, "avg_seconds": avg_s, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# Agent 评测报告 {today}", "", f"通过 {passed}/{total}，总耗时 {round(sum(timed), 1)}s，平均每题 {avg_s}s；评测题见 evals/qa_set.json。", "", "| 用例 | 结果 | 耗时(s) | 意图 | 工具 | 问题 |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['id']} | {'PASS' if r['ok'] else 'FAIL'} | {r['seconds']} | {r['intent']} | {', '.join(t for t in r['tools'] if t) or '-'} | {'；'.join(r['problems']) or '-'} |" for r in results]
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nTOTAL {passed}/{total} passed, avg {avg_s}s -> {out_md}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
