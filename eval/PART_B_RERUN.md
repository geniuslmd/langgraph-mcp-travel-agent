# Re-running Part B (chat agent with a local LLM)

Part B of `eval/run_eval.py` asks the chat agent three fixed questions and
checks which MCP tool it called and whether the answer contains the values
the tools return. It needs a local [Ollama](https://ollama.com/) server with
`qwen2.5:3b-instruct`. The development machine has no Ollama, so Part B has
not been run since 2026-12-09 and no current Part B score is claimed. These
are the exact steps for a machine that has it.

## 1. Model

```bash
ollama pull qwen2.5:3b-instruct
ollama serve            # if it is not already running as a service
curl -s http://127.0.0.1:11434/api/tags | grep -o '"qwen2.5:3b-instruct"'
```

The last command must print `"qwen2.5:3b-instruct"`.

## 2. Code and dependencies

```bash
git clone <this repository> langgraph-mcp-travel-agent
cd langgraph-mcp-travel-agent
git checkout <commit to evaluate>
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -c constraints.txt
.venv/bin/pip install --no-deps -e .
.venv/bin/pytest -q -m "not live"      # must pass before the eval means anything
```

## 3. Run

```bash
.venv/bin/python eval/run_eval.py
```

No `--skip-llm`. The agent reaches Ollama on 127.0.0.1:11434; the script
narrows `NO_PROXY` to `localhost,127.0.0.1` for that client only
(`travel_agent.agent.local_ollama_no_proxy`). The weather question (B3)
calls Open-Meteo through the live MCP server, so the machine needs internet
access; behind a proxy, set `HTTPS_PROXY` (the agent forwards proxy
variables to the MCP server processes). Each question has a 420 s limit; a
3B model on CPU takes one to three minutes per question.

## 4. plan_day agent trace

```bash
.venv/bin/python eval/agent_trace.py
```

This asks the agent one planning question (a day out from 八王子 on foot
in nature, ¥3,000, one person) and writes
`eval/traces/plan_day_<date>_<commit>.json`: the model, the commit, the
time, every tool call with its arguments, each tool result (the first
4,000 characters) and the answer, plus `called_plan_day`. The script checks
the format before it writes (`validate`; `tests/test_agent.py` runs the same
recorder on a scripted fake model). It does not score the answer and does
not retry: whatever the model did is the trace. Commit the file as written.
Use `--question "..."` for another question, and keep every trace you
record, not only the good ones.

## 5. Record

`eval/results.md` is rewritten with the commit, the date and every check.
Keep it as written; do not edit it by hand.

```bash
git add eval/results.md eval/traces/
git commit -m "eval: Part B run on <date> with qwen2.5:3b-instruct"
```

Then update the Part B paragraph in README.md with the date, the commit and
the `Part B: n/m` line from `eval/results.md`. Part B varies from run to
run (a 3B model sometimes answers from memory without a tool); to report a
rate rather than one draw, run step 3 several times and quote every result,
not the best one.
