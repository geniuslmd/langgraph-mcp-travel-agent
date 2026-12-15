"""Travel agent built with LangGraph's create_agent + MCP tools.

The agent defines NO tools itself. Two independent MCP servers provide them:

- live_server.py  — live external APIs (weather, walking routes)
- local_server.py — offline local knowledge (spots, stations, rail
  routes, budget)

Both are launched as subprocesses and loaded at runtime through
langchain-mcp-adapters (MultiServerMCPClient, stdio transport) — the
multi-server composition MCP is designed for.

Usage:
    # scripted demo, no LLM needed (for CI / README)
    python -m travel_agent.agent --demo

    # local LLM (Ollama)
    ollama serve &
    python -m travel_agent.agent --ollama "新宿から浅草まで電車でどう行けばいい？"

    # any OpenAI-compatible endpoint (set env first)
    export LLM_API_KEY=... LLM_BASE_URL=https://... LLM_MODEL=...
    python -m travel_agent.agent --hosted "東京の明日の天気は？"
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import TYPE_CHECKING

from langchain.agents import create_agent
from langchain_mcp_adapters.client import MultiServerMCPClient

if TYPE_CHECKING:
    from langchain_core.language_models.chat_models import BaseChatModel

# httpx (used by the Ollama client) parses NO_PROXY at client creation and
# crashes on entries like "[::1]"; worse, the narrowed value must include
# 127.0.0.1 explicitly or the egress proxy (ALL_PROXY) eats Ollama calls.
# Narrow at import time so every importer (eval harness, tests) is safe.
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"

SYSTEM_PROMPT = (
    "You are a travel-planning assistant for trips in Tokyo. "
    "Use the available tools for weather, spot search, station lines, rail "
    "routes, walking routes and budget estimates instead of guessing. "
    "Answer in the user's language, cite the numbers the tools returned, "
    "and say plainly when a tool has no data for a request."
)

# The stdio MCP client only forwards a whitelist of environment variables
# to the server subprocesses. Proxy settings are not on that whitelist, so
# in sandboxed environments the servers silently lose network access
# (HTTPS fails with SSL WRONG_VERSION_NUMBER). Forward them explicitly.
_PROXY_KEYS = [
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "all_proxy",
    "NO_PROXY", "no_proxy",
]


def _server_params(module: str) -> dict:
    env = {k: os.environ[k] for k in _PROXY_KEYS if k in os.environ}
    params: dict = {
        "command": sys.executable,
        "args": ["-m", module],
        "transport": "stdio",
    }
    if env:
        params["env"] = env
    return params


async def load_tools():
    client = MultiServerMCPClient(
        {
            "travel-live": _server_params("travel_agent.live_server"),
            "travel-local": _server_params("travel_agent.local_server"),
        }
    )
    return await client.get_tools()


async def build_agent(model: BaseChatModel):
    """Create the LangGraph agent wired to tools from both MCP servers."""
    tools = await load_tools()
    return create_agent(model, tools, system_prompt=SYSTEM_PROMPT)


async def run_demo() -> None:
    """Deterministic no-LLM demo: exercises all six tools across both servers."""
    tools = {t.name: t for t in await load_tools()}
    print("== tools loaded from 2 MCP servers:", sorted(tools))
    print("\n-- [live] get_weather(Tokyo, 3 days)")
    print(await tools["get_weather"].ainvoke({"city": "Tokyo", "days": 3}))
    print("\n-- [live] plan_walk(浅草寺 -> 东京晴空塔)")
    print(await tools["plan_walk"].ainvoke({"from_spot": "浅草寺", "to_spot": "东京晴空塔"}))
    print("\n-- [local] search_spots(tag=室内)")
    print(await tools["search_spots"].ainvoke({"tag": "indoor"}))
    print("\n-- [local] find_rail_route(新宿 -> 浅草)")
    print(await tools["find_rail_route"].ainvoke({"from_station": "新宿", "to_station": "浅草"}))
    print("\n-- [local] station_lines(新宿)")
    print(await tools["station_lines"].ainvoke({"station": "新宿"}))
    print("\n-- [local] estimate_budget(2 items, 2 people)")
    print(
        await tools["estimate_budget"].ainvoke(
            {
                "items": [
                    {"name": "东京晴空塔", "cost_jpy": 2100},
                    {"name": "东京国立博物馆", "cost_jpy": 1000},
                ],
                "people": 2,
            }
        )
    )


def _print_run(result) -> None:
    for msg in result["messages"]:
        kind = type(msg).__name__
        calls = getattr(msg, "tool_calls", None)
        if calls:
            print(f"[{kind}] tool_calls: {[(c['name'], c['args']) for c in calls]}")
        elif msg.content and kind == "AIMessage":
            print(f"[{kind}] {msg.content}")


async def run_ollama(question: str) -> None:
    # httpx (used by the Ollama client) parses NO_PROXY at client creation
    # and crashes on entries like "[::1]" found in some sandboxes
    # (InvalidURL: Invalid port: ':1]'). The Ollama server is local, so
    # narrow NO_PROXY to plain localhost entries before importing it.
    os.environ["NO_PROXY"] = "localhost,127.0.0.1"
    os.environ["no_proxy"] = "localhost,127.0.0.1"
    from langchain_ollama import ChatOllama

    model = ChatOllama(model="qwen2.5:3b-instruct", temperature=0)
    agent = await build_agent(model)
    _print_run(await agent.ainvoke({"messages": [{"role": "user", "content": question}]}))


async def run_hosted(question: str) -> None:
    """Any OpenAI-compatible endpoint, configured purely by env vars."""
    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(
        model=os.environ["LLM_MODEL"],
        base_url=os.environ["LLM_BASE_URL"],
        api_key=os.environ["LLM_API_KEY"],
        temperature=0,
    )
    agent = await build_agent(model)
    _print_run(await agent.ainvoke({"messages": [{"role": "user", "content": question}]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="scripted tool demo, no LLM")
    parser.add_argument("--ollama", metavar="QUESTION", help="ask via local Ollama")
    parser.add_argument("--hosted", metavar="QUESTION",
                        help="ask via OpenAI-compatible endpoint (env: LLM_API_KEY/LLM_BASE_URL/LLM_MODEL)")
    args = parser.parse_args()
    if args.ollama:
        asyncio.run(run_ollama(args.ollama))
    elif args.hosted:
        asyncio.run(run_hosted(args.hosted))
    else:
        asyncio.run(run_demo())
