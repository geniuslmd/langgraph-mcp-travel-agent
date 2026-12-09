# Evaluation results

## Part A — planner scenarios (deterministic)
- [PASS] A1-budget-drop: total <= budget
- [PASS] A1-budget-drop: most expensive dropped first
- [PASS] A1-budget-drop: free spots survive
- [PASS] A2-rain-indoor: rain mode on
- [PASS] A2-rain-indoor: all selected indoor
- [PASS] A2-rain-indoor: at least one spot
- [PASS] A3-no-rain-outdoor-ok: outdoor spots allowed
- [PASS] A3-no-rain-outdoor-ok: route minutes sane (<60 per leg)
- [PASS] A4-zero-budget-free-only: total == 0
- [PASS] A4-zero-budget-free-only: only free spots remain
- [PASS] A5-two-people-budget: group total <= budget
- [PASS] A5-two-people-budget: group total is per-person x2

## Part B — chat agent (Ollama qwen2.5:3b-instruct, live)
- [PASS] B1-route: expected tool find_rail_route, used ['find_rail_route'] (92s)
  - [PASS] answer mentions '23'
  - [PASS] answer mentions '大江戸'
- [PASS] B2-spots: expected tool search_spots, used ['search_spots'] (148s)
  - [PASS] answer mentions '国立博物'
- [PASS] B3-weather: expected tool get_weather, used ['get_weather'] (18s)

**Score: 18/18 checks passed.**

> Note (2026-12-09): Part B is a 3B local model and varies by run —
> previous full runs scored 16/18 and 15/18 (B1 answered from memory
> without calling a tool). This run scored 18/18. The stable figure is
> Part A (deterministic planner): 12/12 in every run. An earlier
> same-day run showed Part B failing with ConnectError because the
> Ollama server was down after a VM restart; that was infrastructure,
> not a model result, and was superseded by this run.
