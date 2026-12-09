"""Mobile-first web UI for the Tokyo day-trip planner.

Run:  uvicorn web.app:app --host 0.0.0.0 --port 8077

Presentation: Tailwind CSS + daisyUI (open-source, via CDN, no build step)
with a custom palette — warm cream paper, ink text, one persimmon accent.
Trilingual UI (日本語 default / 中文 / English) via ?lang= or cookie; spot
names and descriptions are localised in the data itself.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"

from fastapi import FastAPI, Form, Request  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from agent import load_tools  # noqa: E402
from planner import build_timed_plan  # noqa: E402

app = FastAPI(title="Tokyo Day Trip Planner")
app.mount("/static", StaticFiles(directory=str(ROOT / "web" / "static")), name="static")
_state: dict = {"tools": None, "stations": [], "tags": []}

LANGS = ("ja", "zh", "en")

STR: dict[str, dict[str, str]] = {
    "ja": {
        "tagline": "条件つき一日行程プランナー", "plan_h": "一日行程をつくる",
        "start": "出発駅", "tags": "興味", "budget": "予算（入場料合計の上限）",
        "people": "人数", "time": "出発時刻", "maxspots": "スポット上限",
        "weather": "天気", "w_auto": "自動", "w_rain": "雨", "w_sun": "晴れ",
        "make": "行程をつくる", "route_h": "路線を調べる", "from": "出発", "to": "到着",
        "search": "検索する", "depart": "出発", "persons": "名",
        "visit": "滞在", "ticket": "入場料", "per_person": "/人", "free": "無料",
        "wait": "開場待ち", "min": "分", "move": "移動",
        "dropped": "時間の都合で除外", "total_move": "移動合計", "total_ticket": "入場料合計",
        "back": "もどる", "transfers": "乗換", "times": "回",
        "approx": "所要時間は推定値です（乗換ごとに5分の余裕を含みます）。",
        "note": "所要時間は路線ごとの検証に基づく推定値です。予算・開場時間・天気の条件のもとで、LLMを使わず決定的に計算します。",
        "no_plan": "条件に合う行程が組めませんでした（予算または時間が不足しています）。",
        "yen": "円",
    },
    "zh": {
        "tagline": "带约束的一日行程规划", "plan_h": "规划一日行程",
        "start": "出发站", "tags": "兴趣", "budget": "预算（门票合计上限）",
        "people": "人数", "time": "出发时间", "maxspots": "最多景点",
        "weather": "天气", "w_auto": "自动", "w_rain": "下雨", "w_sun": "晴天",
        "make": "生成行程", "route_h": "查路线", "from": "从", "to": "到",
        "search": "查询", "depart": "出发", "persons": "人",
        "visit": "游览", "ticket": "门票", "per_person": "/人", "free": "免费",
        "wait": "等开门", "min": "分钟", "move": "移动",
        "dropped": "时间排不下，已剔除", "total_move": "移动合计", "total_ticket": "门票合计",
        "back": "返回", "transfers": "换乘", "times": "次",
        "approx": "时间为估算值（含每次换乘 5 分钟余量）。",
        "note": "路线时间为经审计标定的估算值；规划在预算、开放时间、天气约束下确定性计算，不经 LLM 生成。",
        "no_plan": "没有排出行程（预算或时间太紧）。",
        "yen": "日元",
    },
    "en": {
        "tagline": "A constraint-based day trip planner", "plan_h": "Plan a day trip",
        "start": "Start station", "tags": "Interests", "budget": "Budget (max total admission)",
        "people": "People", "time": "Start time", "maxspots": "Max spots",
        "weather": "Weather", "w_auto": "Auto", "w_rain": "Rain", "w_sun": "Sunny",
        "make": "Create itinerary", "route_h": "Look up a route", "from": "From", "to": "To",
        "search": "Search", "depart": "from", "persons": "people",
        "visit": "Visit", "ticket": "Admission", "per_person": "/person", "free": "Free",
        "wait": "Waits for opening", "min": "min", "move": "Travel",
        "dropped": "Dropped — does not fit the schedule", "total_move": "Total travel",
        "total_ticket": "Total admission",
        "back": "Back", "transfers": "Transfers", "times": "",
        "approx": "Times are estimates (includes a 5-minute allowance per transfer).",
        "note": "Travel times are audited estimates. Plans are computed deterministically under budget, opening-hour and weather constraints — no LLM writes the numbers.",
        "no_plan": "No itinerary fits (budget or time too tight).",
        "yen": "JPY",
    },
}

TAG_I18N: dict[str, tuple[str, str]] = {  # zh -> (ja, en)
    "博物馆": ("博物館", "Museum"), "历史": ("歴史", "History"), "室内": ("屋内", "Indoor"),
    "艺术": ("アート", "Art"), "美术馆": ("美術館", "Art museum"), "自然": ("自然", "Nature"),
    "散步": ("散歩", "Stroll"), "庭园": ("庭園", "Garden"), "展望": ("展望", "Viewpoint"),
    "夜景": ("夜景", "Night view"), "地标": ("ランドマーク", "Landmark"), "体验": ("体験", "Experience"),
    "美食": ("グルメ", "Food"), "市场": ("市場", "Market"), "购物": ("買い物", "Shopping"),
    "街区": ("街歩き", "Neighborhood"), "寺庙": ("寺", "Temple"), "神社": ("神社", "Shrine"),
    "文化": ("文化", "Culture"), "建筑": ("建築", "Architecture"), "公园": ("公園", "Park"),
    "水族馆": ("水族館", "Aquarium"), "观光": ("観光", "Sightseeing"), "登山": ("登山", "Hiking"),
    "动漫": ("アニメ", "Anime"), "电器": ("電気", "Electronics"), "伴手礼": ("お土産", "Souvenirs"),
    "早餐": ("朝食", "Breakfast"), "野餐": ("ピクニック", "Picnic"),
}


def tag_label(tag: str, lang: str) -> str:
    if lang == "zh":
        return tag
    ja, en = TAG_I18N.get(tag, (tag, tag))
    return ja if lang == "ja" else en


def pick_lang(request: Request, explicit: str | None) -> str:
    if explicit in LANGS:
        return explicit
    cookie = request.cookies.get("lang")
    if cookie in LANGS:
        return cookie
    return "ja"


@app.on_event("startup")
async def _startup() -> None:
    tools = {t.name: t for t in await load_tools()}
    _state["tools"] = tools
    net = json.loads((ROOT / "data" / "rail_network_full.json").read_text(encoding="utf-8"))
    _state["stations"] = sorted({s for v in net.values() for s in v["stations"]})
    spots = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    _state["tags"] = sorted({t for s in spots for t in s["tags"]})


HEAD = """
<meta name="viewport" content="width=device-width,initial-scale=1">
<link href="/static/app.css" rel="stylesheet" type="text/css">
"""

LINE_COLORS: list[tuple[str, str]] = [
    ("山手", "#80C241"), ("銀座", "#F39700"), ("丸ノ内", "#E60012"),
    ("日比谷", "#B5B5AC"), ("東西", "#009AD6"), ("千代田", "#009944"),
    ("半蔵門", "#8F76D6"), ("有楽町", "#C1A470"), ("副都心", "#9C5E31"),
    ("南北", "#00AC9B"), ("浅草線", "#EC6E65"), ("三田", "#00418E"),
    ("新宿線", "#6DBC45"), ("大江戸", "#B6007D"), ("中央", "#F15A22"),
    ("総武", "#FFD400"), ("京浜東北", "#00B2E5"), ("東北線", "#00B2E5"),
    ("埼京", "#00AC9B"), ("京葉", "#C9252D"), ("東海道", "#F68B1E"),
    ("小田急", "#0D6FB8"), ("京王", "#C8006B"), ("西武", "#FF6600"),
    ("東急", "#EE1C25"), ("京急", "#00A0DE"), ("モノレール", "#00418E"),
    ("ゆりかもめ", "#00418E"), ("徒歩", "#8A97A5"),
]


def line_color(line: str) -> str:
    for key, color in LINE_COLORS:
        if key in line:
            return color
    return "#2B2622"


def _chrome(lang: str, body: str) -> HTMLResponse:
    s = STR[lang]
    labels = {"ja": "日本語", "zh": "中文", "en": "EN"}
    links = "".join(
        "<a href='?lang=" + l + "' class='px-2.5 py-1 rounded-full text-xs tracking-wider "
        + ("bg-ink text-white font-semibold" if l == lang else "text-neutral-500") + "'>"
        + labels[l] + "</a>"
        for l in LANGS
    )
    html = f"""<!doctype html><html lang='{lang}' data-theme='light'><head><meta charset='utf-8'>{HEAD}</head>
<body class="text-ink font-sans antialiased">
<div class="max-w-xl mx-auto px-5 pt-6 pb-12">
  <header class="flex items-start justify-between">
    <div>
      <div class="flex items-center gap-2">
        <span class="inline-block w-2.5 h-2.5 rounded-full bg-persimmon"></span>
        <span class="text-lg font-semibold tracking-[0.18em]">東京デイトリップ</span>
      </div>
      <p class="text-xs text-neutral-500 tracking-[0.14em] mt-1.5">{s['tagline']}</p>
    </div>
    <nav class="flex items-center gap-1 bg-white/70 rounded-full p-1 ring-1 ring-black/5">{links}</nav>
  </header>
  {body}
</div>
</body></html>"""
    resp = HTMLResponse(html)
    resp.set_cookie("lang", lang, max_age=60 * 60 * 24 * 365, samesite="lax")
    return resp


def _field(label: str, inner: str) -> str:
    return f"""<div>
      <label class="text-[11px] tracking-[0.16em] text-neutral-500 block mb-1.5">{label}</label>
      {inner}</div>"""


_INPUT = "w-full bg-white rounded-xl px-3.5 py-2.5 text-base ring-1 ring-black/10 focus:outline-none focus:ring-2 focus:ring-persimmon/60"


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, lang: str | None = None) -> HTMLResponse:
    lang = pick_lang(request, lang)
    s = STR[lang]
    stations = "".join(f"<option value='{x}'>" for x in _state["stations"])
    tags = "".join(
        f"""<label class="cursor-pointer"><input type="checkbox" name="tags" value="{t}" class="peer sr-only">
        <span class="inline-block px-3.5 py-1.5 rounded-full text-[13px] bg-white ring-1 ring-black/10 text-neutral-600
        peer-checked:bg-ink peer-checked:text-white transition">{tag_label(t, lang)}</span></label>"""
        for t in _state["tags"]
    )
    body = f"""
<main class="mt-7 space-y-6">
  <section class="bg-white rounded-3xl ring-1 ring-black/5 shadow-sm p-5 sm:p-6">
    <h2 class="text-sm font-semibold tracking-[0.22em] mb-5">{s['plan_h']}</h2>
    <form method="post" action="/plan?lang={lang}" class="space-y-5">
      {_field(s['start'], f"<input type='text' name='start_station' list='stations' value='上野' required class='{_INPUT}'>")}
      <datalist id="stations">{stations}</datalist>
      <div>
        <label class="text-[11px] tracking-[0.16em] text-neutral-500 block mb-2">{s['tags']}</label>
        <div class="flex flex-wrap gap-2">{tags}</div>
      </div>
      <div class="grid grid-cols-2 gap-4">
        {_field(s['budget'], "<input type='number' name='budget' value='3000' min='0' step='100' class='" + _INPUT + "'>")}
        {_field(s['people'], "<input type='number' name='people' value='2' min='1' max='9' class='" + _INPUT + "'>")}
        {_field(s['time'], "<input type='time' name='start_time' value='09:30' class='" + _INPUT + "'>")}
        {_field(s['maxspots'], "<input type='number' name='max_spots' value='3' min='1' max='6' class='" + _INPUT + "'>")}
      </div>
      <div>
        <label class="text-[11px] tracking-[0.16em] text-neutral-500 block mb-2">{s['weather']}</label>
        <div class="flex gap-2">
          <label class="cursor-pointer"><input type="radio" name="rain" value="auto" checked class="peer sr-only">
            <span class="inline-block px-4 py-1.5 rounded-full text-sm bg-sand text-neutral-600 peer-checked:bg-persimmon peer-checked:text-white transition">{s['w_auto']}</span></label>
          <label class="cursor-pointer"><input type="radio" name="rain" value="rain" class="peer sr-only">
            <span class="inline-block px-4 py-1.5 rounded-full text-sm bg-sand text-neutral-600 peer-checked:bg-persimmon peer-checked:text-white transition">{s['w_rain']}</span></label>
          <label class="cursor-pointer"><input type="radio" name="rain" value="sun" class="peer sr-only">
            <span class="inline-block px-4 py-1.5 rounded-full text-sm bg-sand text-neutral-600 peer-checked:bg-persimmon peer-checked:text-white transition">{s['w_sun']}</span></label>
        </div>
      </div>
      <button type="submit" class="w-full bg-persimmon hover:bg-[#9d3a17] active:scale-[0.99] transition text-white font-semibold tracking-[0.28em] text-sm rounded-2xl py-3.5 shadow-sm">{s['make']}</button>
    </form>
  </section>

  <section class="bg-white rounded-3xl ring-1 ring-black/5 shadow-sm p-5 sm:p-6">
    <h2 class="text-sm font-semibold tracking-[0.22em] mb-5">{s['route_h']}</h2>
    <form method="post" action="/route?lang={lang}" class="space-y-4">
      {_field(s['from'], "<input type='text' name='from_station' list='stations' required class='" + _INPUT + "'>")}
      {_field(s['to'], "<input type='text' name='to_station' list='stations' required class='" + _INPUT + "'>")}
      <button type="submit" class="w-full bg-ink hover:bg-black active:scale-[0.99] transition text-white font-semibold tracking-[0.28em] text-sm rounded-2xl py-3.5">{s['search']}</button>
    </form>
  </section>

  <p class="text-[11.5px] leading-relaxed text-neutral-500 px-1">{s['note']}</p>
</main>
"""
    return _chrome(lang, body)


@app.post("/plan", response_class=HTMLResponse)
async def plan(
    request: Request,
    start_station: str = Form(...),
    tags: list[str] = Form(default=[]),
    budget: int = Form(3000),
    people: int = Form(2),
    start_time: str = Form("09:30"),
    max_spots: int = Form(3),
    rain: str = Form("auto"),
    lang: str | None = None,
) -> HTMLResponse:
    lang = pick_lang(request, lang)
    s = STR[lang]
    if not tags:
        tags = ["观光"]
    req = {
        "start_station": start_station, "tags": tags, "budget_jpy": budget,
        "people": people, "max_spots": max_spots,
        "start_time": start_time, "thread_id": "web",
    }
    if rain == "rain":
        req["assume_rain"] = True
    elif rain == "sun":
        req["assume_rain"] = False
    out = await build_timed_plan(_state["tools"], req)
    name_key = {"ja": "name_ja", "zh": "name", "en": "name_en"}[lang]
    desc_key = {"ja": "desc_ja", "zh": "desc_zh", "en": "desc_en"}[lang]
    items = []
    for i, t in enumerate(out["timeline"]):
        move = ""
        if i > 0:
            move = (f"<div class='text-[11px] tracking-[0.14em] text-neutral-400 mb-2'>"
                    f"{s['move']} {t['travel_min']} {s['min']}</div>")
        cost = (f"<span class='badge badge-outline border-persimmon/50 text-persimmon font-medium'>{s['ticket']} ¥{t['cost_jpy']}{s['per_person']}</span>"
                if t["cost_jpy"] else
                f"<span class='badge badge-outline border-emerald-700/40 text-emerald-800 font-medium'>{s['free']}</span>")
        wait = (f"<span class='text-xs text-neutral-400'>{s['wait']} {t['wait_min']} {s['min']}</span>"
                if t["wait_min"] > 0 else "")
        line = "<div class='absolute left-1/2 -translate-x-1/2 top-[26px] bottom-[-8px] w-px bg-neutral-300'></div>" if i < len(out["timeline"]) - 1 else ""
        items.append(f"""
<div class="flex">
  <div class="w-12 flex-none text-right pr-2 pt-[15px] text-sm font-semibold tabular-nums">{t['arrive']}</div>
  <div class="relative w-6 flex-none">
    {line}
    <div class="tl-dot absolute left-1/2 -translate-x-1/2 top-[19px]"></div>
  </div>
  <div class="flex-1 min-w-0 pb-7">
    {move}
    <div class="bg-white rounded-2xl ring-1 ring-black/5 shadow-sm p-4">
      <div class="text-[17px] font-semibold leading-snug">{t[name_key]}</div>
      <p class="text-[13px] text-neutral-500 leading-relaxed mt-1">{t[desc_key]}</p>
      <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 mt-3">
        <span class="text-[13px] text-neutral-600 tabular-nums">{s['visit']} {t['visit']}</span>
        {cost}{wait}
      </div>
    </div>
  </div>
</div>""")
    timeline = ("<div>" + "".join(items) + "</div>"
                if items else f"<p class='text-neutral-500'>{s['no_plan']}</p>")
    dropped = "".join(
        f"<div class='text-xs text-amber-700 bg-amber-50 ring-1 ring-amber-200/60 rounded-xl px-3 py-2 mt-2'>{s['dropped']}：{d['name']}</div>"
        for d in out["dropped_for_time"]
    )
    body = f"""
<main class="mt-7">
  <div class="flex items-baseline justify-between px-1">
    <h2 class="text-base font-semibold">{start_station} {s['depart']} · {start_time} · {people} {s['persons']}</h2>
  </div>
  <div class="mt-4">{timeline}</div>
  {dropped}
  <div class="sticky bottom-3 mt-2 bg-ink text-white rounded-2xl px-5 py-4 flex items-center justify-between shadow-lg">
    <span class="text-xs tracking-[0.14em] text-white/70">{s['total_move']} {out['total_travel_min']} {s['min']}</span>
    <span class="text-sm">{s['total_ticket']} <span class="text-lg font-semibold">¥{out['total_cost_jpy']}</span></span>
  </div>
  <a class="inline-block mt-5 text-sm text-neutral-500 tracking-[0.1em]" href="/?lang={lang}">← {s['back']}</a>
</main>
"""
    return _chrome(lang, body)


@app.post("/route", response_class=HTMLResponse)
async def route(
    request: Request,
    from_station: str = Form(...),
    to_station: str = Form(...),
    lang: str | None = None,
) -> HTMLResponse:
    lang = pick_lang(request, lang)
    s = STR[lang]
    out = await _state["tools"]["find_rail_route"].ainvoke(
        {"from_station": from_station, "to_station": to_station}
    )
    payload = json.loads(out[0]["text"])
    if "error" in payload:
        body = f"<main class='mt-7'><p class='text-neutral-600'>{payload['error']}</p></main>"
    else:
        legs = "".join(
            f"""<div class="flex gap-3.5 py-3.5 border-b border-black/5 last:border-0">
              <div class="w-1.5 rounded-full flex-none" style="background:{line_color(l['line'])}"></div>
              <div>
                <div class="font-semibold text-[15px]">{l['line']}</div>
                <div class="text-xs text-neutral-500 mt-0.5">{l['from']} → {l['to']} · {l['stops']} · {round(l['minutes'])} {s['min']}</div>
              </div></div>"""
            for l in payload["legs"]
        )
        body = f"""<main class="mt-7">
  <section class="bg-white rounded-3xl ring-1 ring-black/5 shadow-sm p-5 sm:p-6">
    <h2 class="text-base font-semibold">{from_station} → {to_station}</h2>
    <div class="mt-2">{legs}</div>
    <div class="flex items-baseline justify-between mt-4 pt-4 border-t border-black/5">
      <span class="text-xs tracking-[0.14em] text-neutral-500">{s['transfers']} {payload['transfers']} {s['times']}</span>
      <span class="text-lg font-semibold">{round(payload['total_minutes_approx'])} {s['min']}</span>
    </div>
    <p class="text-[11.5px] text-neutral-500 mt-3">{s['approx']}</p>
  </section>
</main>"""
    return _chrome(lang, body + f"<a class='inline-block mt-5 text-sm text-neutral-500 tracking-[0.1em]' href='/?lang={lang}'>← {s['back']}</a>")


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "stations": len(_state["stations"]), "tags": len(_state["tags"])}
