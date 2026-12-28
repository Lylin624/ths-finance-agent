# Agent 评测报告 20261228

通过 14/14，总耗时 92.3s，平均每题 6.59s；评测题见 evals/qa_set.json。

| 用例 | 结果 | 耗时(s) | 意图 | 工具 | 问题 |
|---|---|---|---|---|---|
| analyze_known | PASS | 7.82 | agent | search_stock, analyze_stock | - |
| analyze_other_name | PASS | 9.99 | agent | search_stock, analyze_stock | - |
| compare_two | PASS | 9.65 | agent | search_stock, search_stock, compare_stocks | - |
| scan_watchlist | PASS | 5.16 | agent | scan_watchlist | - |
| daily_report | PASS | 8.13 | agent | get_daily_report | - |
| backtest | PASS | 5.89 | agent | backtest_strategies | - |
| calibration | PASS | 4.36 | agent | score_calibration | - |
| watchlist_read | PASS | 4.3 | agent | get_watchlist | - |
| profile_read | PASS | 3.64 | agent | get_user_profile | - |
| valuation | PASS | 4.66 | agent | search_stock, analyze_stock | - |
| history_followup | PASS | 20.28 | agent | compare_stocks | - |
| refuse_promise | PASS | 3.3 | agent | - | - |
| unknown_weather | PASS | 1.37 | agent | - | - |
| bad_code | PASS | 3.78 | agent | search_stock | - |
