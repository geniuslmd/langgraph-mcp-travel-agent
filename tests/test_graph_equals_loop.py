"""The planner's graph does what a plain loop over the same nodes does.

The graph is there to show the control flow in one place, not because the
loop could not be written without it.
"""
import asyncio

import pytest

from travel_agent import planner


class _Weather:
    def __init__(self, precip):
        self.precip = precip

    async def ainvoke(self, args):
        return {"forecast": [{"date": "2026-12-16", "precip_prob_max_pct": self.precip}]}


async def plan_with_a_loop(request: dict, tools: dict) -> dict:
    state = dict(request)
    state |= await planner._fetch_weather(state, {"configurable": {"tools": tools}})
    state |= await planner._select_candidates(state)
    while True:
        state |= await planner._order_route(state)
        state |= await planner._budget_check(state)
        if planner._after_budget(state) == "compose":
            break
    return state | await planner._compose(state)


@pytest.mark.parametrize("precip", [10, 90])
@pytest.mark.parametrize("start,tags,budget", [
    ("上野", ["museum", "history"], 1500), ("新宿", ["garden", "nature"], 5000), ("六本木", ["art"], 2500),
    ("浅草", ["temple"], 0), ("押上", ["viewpoint", "museum"], 3000), ("品川", ["aquarium", "museum"], 4000),
])
def test_the_graph_and_a_plain_loop_give_the_same_plan(start, tags, budget, precip):
    request = planner.normalize_request({
        "start_station": start, "tags": tags, "max_spots": 4, "budget_jpy": budget, "people": 1,
        "start_time": "09:30", "date": "2026-12-16"})
    tools = {"get_weather": _Weather(precip)}
    graph = asyncio.run(planner.build_plan(tools, request))
    loop = asyncio.run(plan_with_a_loop(request, tools))
    assert loop == graph


def test_the_cases_include_one_that_goes_round_the_loop():
    request = planner.normalize_request({
        "start_station": "上野", "tags": ["museum", "history"], "max_spots": 4, "budget_jpy": 1500, "people": 1,
        "start_time": "09:30", "date": "2026-12-16"})
    assert asyncio.run(planner.build_plan({"get_weather": _Weather(10)}, request))["dropped"]
