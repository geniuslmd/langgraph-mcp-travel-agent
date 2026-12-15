"""Mobile-first web UI for the Tokyo day-trip planner.

Run:  uvicorn web.app:app --host 0.0.0.0 --port 8077

Presentation: Tailwind CSS + daisyUI, compiled ahead of time into
web/static/app.css (sources in web/ui-build/; no CDN at runtime), with a
custom palette — warm cream paper, ink text, one persimmon accent.
Trilingual UI (日本語 default / 中文 / English) via ?lang= or cookie; spot
names and descriptions are localised in the data itself.

Everything runs in-process: the planner, the rail router and the spot
catalogue are plain function calls, and the weather comes from
live_server.get_weather through a 1-hour cache with a 3-second timeout.
MCP is the boundary for the chat agent (src/agent.py), not for this app,
which would otherwise spawn two server subprocesses per worker.

Security: every value interpolated into HTML goes through esc() — user
input and data alike (station names, OSM/Wikipedia-derived spot names and
descriptions, tool error text). A Content-Security-Policy that allows no
scripts at all backs that up. The endpoints have no side effects beyond
the language cookie, so there is no CSRF token. Request bodies are capped
at MAX_BODY_BYTES, interest tags must be known tags, and POSTs are
rate-limited per client IP (RATE_LIMIT per RATE_WINDOW_S seconds).
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import sys
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"

from fastapi import FastAPI, Form, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

import spots as catalogue  # noqa: E402
from live_server import CachedWeather  # noqa: E402
from planner import (BUDGET_RANGE, MAX_SPOTS_RANGE, PEOPLE_RANGE,  # noqa: E402
                     PlanRequestError, build_timed_plan)
from rail_router import get_router  # noqa: E402

log = logging.getLogger("web")

MAX_BODY_BYTES = 8 * 1024  # the plan form is well under 1 KB
RATE_LIMIT = 20            # POSTs per client IP ...
RATE_WINDOW_S = 60         # ... per this many seconds
RATE_MAX_CLIENTS = 10_000  # bound on the per-IP table


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _state["tools"] = {"get_weather": CachedWeather()}
    # Build the router (graph + walking links, ~1 s of CPU) and parse the
    # spot catalogue off the event loop, before the first request needs them.
    router = await asyncio.to_thread(get_router)
    await asyncio.to_thread(catalogue.all_spots)
    _state["stations"] = router.stations
    _state["tags"] = known_tags()
    yield


def known_tags() -> list[str]:
    """Interest tags offered in the form: those of the curated spots."""
    return sorted({t for s in catalogue.all_spots() if s["tier"] == 1 for t in s["tags"]})


app = FastAPI(title="Tokyo Day Trip Planner", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=str(ROOT / "web" / "static")), name="static")
_state: dict = {"tools": None, "stations": [], "tags": []}


class _RateLimiter:
    """Sliding-window count of requests per key, with a bounded key table."""

    def __init__(self, limit: int, window: float, max_keys: int, clock=time.monotonic) -> None:
        self.limit, self.window, self.max_keys, self.clock = limit, window, max_keys, clock
        self._hits: OrderedDict[str, deque] = OrderedDict()

    def allow(self, key: str) -> bool:
        now = self.clock()
        hits = self._hits.pop(key, None) or deque()
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        allowed = len(hits) < self.limit
        if allowed:
            hits.append(now)
        self._hits[key] = hits  # most recent last
        while len(self._hits) > self.max_keys:
            self._hits.popitem(last=False)
        return allowed


_limiter = _RateLimiter(RATE_LIMIT, RATE_WINDOW_S, RATE_MAX_CLIENTS)


class _BodyLimit:
    """ASGI middleware: refuse request bodies over MAX_BODY_BYTES (413),
    by Content-Length up front and by counting for chunked bodies.

    Past the limit the app is told the client disconnected and whatever it
    answers is replaced by the 413 page (FastAPI turns any body-parsing
    error into its own 400, so raising through it would not work).
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
            return await _too_large(scope, receive, send)
        seen = 0
        over = False

        async def limited():
            nonlocal seen, over
            if over:
                return {"type": "http.disconnect"}
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > MAX_BODY_BYTES:
                over = True
                return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if not over:
                await send(message)

        try:
            await self.app(scope, limited, guarded_send)
        except Exception:
            if not over:
                raise
        if over:
            await _too_large(scope, receive, send)


async def _too_large(scope, receive, send):
    request = Request(scope)
    lang = pick_lang(request, request.query_params.get("lang"))
    resp = _error_page(lang, STR[lang]["err_size"], status_code=413)
    await resp(scope, receive, send)


app.add_middleware(_BodyLimit)

CSP = ("default-src 'self'; script-src 'none'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def esc(value) -> str:
    """HTML-escape any value for element text or a quoted attribute."""
    return html.escape(str(value), quote=True)


# Data attribution shown on every page (see DATA_LICENSE.md).
ATTRIBUTION = (
    "Spots © <a class='underline' href='https://www.openstreetmap.org/copyright'>OpenStreetMap"
    " contributors</a> (ODbL) · Descriptions marked Wikipedia: CC BY-SA 4.0 · "
    "Rail: 「国土数値情報（鉄道データ）」（国土交通省）を加工して作成"
)


def _wiki_credit(t: dict) -> str:
    url = t.get("desc_url", "")
    if t.get("desc_source") != "Wikipedia" or not url.startswith("https://"):
        return ""
    return (f" <a class='underline' href='{esc(url)}'>Wikipedia</a>"
            " (CC BY-SA 4.0)")


SECURITY_HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "same-origin"}


def _secure(resp):
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    # Normal responses. The 500 page is rendered outside this middleware
    # (by Starlette's ServerErrorMiddleware), so every HTML page also sets
    # the headers itself in _chrome().
    return _secure(await call_next(request))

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
        "dropped": "予算の都合で除外", "unverified": "料金・時間未確認", "total_move": "移動合計", "total_ticket": "入場料合計",
        "back": "もどる", "transfers": "乗換", "times": "回",
        "approx": "所要時間は推定値です（乗換ごとに5分の余裕を含みます）。",
        "note": "所要時間は路線ごとの検証に基づく推定値です。予算・開場時間・天気の条件のもとで、LLMを使わず決定的に計算します。",
        "no_plan": "条件に合う行程が組めませんでした（予算または時間が不足しています）。",
        "yen": "円",
        "err_h": "入力を確認してください", "err_station": "路線網にない駅です",
        "err_time": "出発時刻は HH:MM で入力してください", "err_number": "数値の入力が正しくありません",
        "err_tags": "興味を 1 つ以上選んでください", "err_route": "経路が見つかりませんでした",
        "err_server": "処理中にエラーが発生しました。時間をおいて再度お試しください。",
        "err_size": "リクエストが大きすぎます。", "err_rate": "リクエストが多すぎます。1 分ほど待ってからお試しください。",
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
        "dropped": "超出预算，已剔除", "unverified": "票价和时间未核实", "total_move": "移动合计", "total_ticket": "门票合计",
        "back": "返回", "transfers": "换乘", "times": "次",
        "approx": "时间为估算值（含每次换乘 5 分钟余量）。",
        "note": "路线时间为经审计标定的估算值；规划在预算、开放时间、天气约束下确定性计算，不经 LLM 生成。",
        "no_plan": "没有排出行程（预算或时间太紧）。",
        "yen": "日元",
        "err_h": "请检查输入", "err_station": "路网中没有这个车站",
        "err_time": "出发时间请按 HH:MM 填写", "err_number": "数字输入有误",
        "err_tags": "请至少选择一个兴趣", "err_route": "没有找到路线",
        "err_server": "处理时出错，请稍后再试。",
        "err_size": "请求过大。", "err_rate": "请求过于频繁，请约一分钟后再试。",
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
        "dropped": "Dropped to meet the budget", "unverified": "Price and hours unverified", "total_move": "Total travel",
        "total_ticket": "Total admission",
        "back": "Back", "transfers": "Transfers", "times": "",
        "approx": "Times are estimates (includes a 5-minute allowance per transfer).",
        "note": "Travel times are audited estimates. Plans are computed deterministically under budget, opening-hour and weather constraints — no LLM writes the numbers.",
        "no_plan": "No itinerary fits (budget or time too tight).",
        "yen": "JPY",
        "err_h": "Please check your input", "err_station": "Station not in the rail network",
        "err_time": "Start time must be HH:MM", "err_number": "Invalid number",
        "err_tags": "Choose at least one interest", "err_route": "No route found",
        "err_server": "Something went wrong. Please try again later.",
        "err_size": "The request is too large.", "err_rate": "Too many requests. Please wait a minute and try again.",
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


def _client_ip(request: Request) -> str:
    """The client address to rate-limit on.

    Behind Render's load balancer every connection comes from the proxy, which
    appends the real client address to X-Forwarded-For. With TRUST_PROXY=1
    (set in render.yaml) the last entry is used: the one the proxy wrote, not
    the ones a client can forge in front of it.
    """
    if os.environ.get("TRUST_PROXY") == "1":
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.rsplit(",", 1)[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


def _rate_limited(request: Request, lang: str) -> HTMLResponse | None:
    if _limiter.allow(_client_ip(request)):
        return None
    resp = _error_page(lang, STR[lang]["err_rate"], status_code=429)
    resp.headers["Retry-After"] = str(RATE_WINDOW_S)
    return resp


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


def _chrome(lang: str, body: str, status_code: int = 200) -> HTMLResponse:
    s = STR[lang]
    labels = {"ja": "日本語", "zh": "中文", "en": "EN"}
    links = "".join(
        "<a href='?lang=" + l + "' class='px-2.5 py-1 rounded-full text-xs tracking-wider "
        + ("bg-ink text-white font-semibold" if l == lang else "text-neutral-500") + "'>"
        + labels[l] + "</a>"
        for l in LANGS
    )
    page = f"""<!doctype html><html lang='{lang}' data-theme='light'><head><meta charset='utf-8'>{HEAD}</head>
<body class="text-ink font-sans antialiased">
<div class="max-w-xl mx-auto px-5 pt-6 pb-12">
  <header class="flex items-start justify-between">
    <div>
      <div class="flex items-center gap-2">
        <span class="inline-block w-2.5 h-2.5 rounded-full bg-persimmon"></span>
        <span class="text-lg font-semibold tracking-[0.18em]">東京デイトリップ</span>
      </div>
      <p class="text-xs text-neutral-500 tracking-[0.14em] mt-1.5">{esc(s['tagline'])}</p>
    </div>
    <nav class="flex items-center gap-1 bg-white/70 rounded-full p-1 ring-1 ring-black/5">{links}</nav>
  </header>
  {body}
  <footer class="mt-8 text-[11.5px] leading-relaxed text-neutral-500 px-1">{ATTRIBUTION}</footer>
</div>
</body></html>"""
    resp = _secure(HTMLResponse(page, status_code=status_code))
    resp.set_cookie("lang", lang, max_age=60 * 60 * 24 * 365, samesite="lax")
    return resp


def _field(label: str, inner: str) -> str:
    return f"""<div>
      <label class="text-[11px] tracking-[0.16em] text-neutral-500 block mb-1.5">{esc(label)}</label>
      {inner}</div>"""


def _back(lang: str) -> str:
    return (f"<a class='inline-block mt-5 text-sm text-neutral-500 tracking-[0.1em]' "
            f"href='/?lang={lang}'>← {esc(STR[lang]['back'])}</a>")


def _error_page(lang: str, message: str, detail: str = "", status_code: int = 400) -> HTMLResponse:
    s = STR[lang]
    extra = f"<p class='text-[11.5px] text-neutral-500 mt-2'>{esc(detail)}</p>" if detail else ""
    body = f"""<main class="mt-7">
  <h2 class="text-base font-semibold">{esc(s['err_h'])}</h2>
  <div class='text-xs text-amber-700 bg-amber-50 ring-1 ring-amber-200/60 rounded-xl px-3 py-2 mt-2'>{esc(message)}</div>
  {extra}
  {_back(lang)}
</main>"""
    return _chrome(lang, body, status_code=status_code)


def _int_field(value: str, lo: int, hi: int) -> int | None:
    """Form number -> int clamped to [lo, hi]; None if not a number."""
    try:
        return max(lo, min(hi, int(str(value).strip())))
    except ValueError:
        return None


_INPUT = "w-full bg-white rounded-xl px-3.5 py-2.5 text-base ring-1 ring-black/10 focus:outline-none focus:ring-2 focus:ring-persimmon/60"


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, lang: str | None = None) -> HTMLResponse:
    lang = pick_lang(request, lang)
    s = STR[lang]
    stations = "".join(f"<option value='{esc(x)}'>" for x in _state["stations"])
    tags = "".join(
        f"""<label class="cursor-pointer"><input type="checkbox" name="tags" value="{esc(t)}" class="peer sr-only">
        <span class="inline-block px-3.5 py-1.5 rounded-full text-[13px] bg-white ring-1 ring-black/10 text-neutral-600
        peer-checked:bg-ink peer-checked:text-white transition">{esc(tag_label(t, lang))}</span></label>"""
        for t in _state["tags"]
    )
    body = f"""
<main class="mt-7 space-y-6">
  <section class="bg-white rounded-3xl ring-1 ring-black/5 shadow-sm p-5 sm:p-6">
    <h2 class="text-sm font-semibold tracking-[0.22em] mb-5">{esc(s['plan_h'])}</h2>
    <form method="post" action="/plan?lang={lang}" class="space-y-5">
      {_field(s['start'], f"<input type='text' name='start_station' list='stations' value='上野' required class='{_INPUT}'>")}
      <datalist id="stations">{stations}</datalist>
      <div>
        <label class="text-[11px] tracking-[0.16em] text-neutral-500 block mb-2">{esc(s['tags'])}</label>
        <div class="flex flex-wrap gap-2">{tags}</div>
      </div>
      <div class="grid grid-cols-2 gap-4">
        {_field(s['budget'], "<input type='number' name='budget' value='3000' min='0' step='100' class='" + _INPUT + "'>")}
        {_field(s['people'], "<input type='number' name='people' value='2' min='1' max='9' class='" + _INPUT + "'>")}
        {_field(s['time'], "<input type='time' name='start_time' value='09:30' class='" + _INPUT + "'>")}
        {_field(s['maxspots'], "<input type='number' name='max_spots' value='3' min='1' max='6' class='" + _INPUT + "'>")}
      </div>
      <div>
        <label class="text-[11px] tracking-[0.16em] text-neutral-500 block mb-2">{esc(s['weather'])}</label>
        <div class="flex gap-2">
          <label class="cursor-pointer"><input type="radio" name="rain" value="auto" checked class="peer sr-only">
            <span class="inline-block px-4 py-1.5 rounded-full text-sm bg-sand text-neutral-600 peer-checked:bg-persimmon peer-checked:text-white transition">{esc(s['w_auto'])}</span></label>
          <label class="cursor-pointer"><input type="radio" name="rain" value="rain" class="peer sr-only">
            <span class="inline-block px-4 py-1.5 rounded-full text-sm bg-sand text-neutral-600 peer-checked:bg-persimmon peer-checked:text-white transition">{esc(s['w_rain'])}</span></label>
          <label class="cursor-pointer"><input type="radio" name="rain" value="sun" class="peer sr-only">
            <span class="inline-block px-4 py-1.5 rounded-full text-sm bg-sand text-neutral-600 peer-checked:bg-persimmon peer-checked:text-white transition">{esc(s['w_sun'])}</span></label>
        </div>
      </div>
      <button type="submit" class="w-full bg-persimmon hover:bg-[#9d3a17] active:scale-[0.99] transition text-white font-semibold tracking-[0.28em] text-sm rounded-2xl py-3.5 shadow-sm">{esc(s['make'])}</button>
    </form>
  </section>

  <section class="bg-white rounded-3xl ring-1 ring-black/5 shadow-sm p-5 sm:p-6">
    <h2 class="text-sm font-semibold tracking-[0.22em] mb-5">{esc(s['route_h'])}</h2>
    <form method="post" action="/route?lang={lang}" class="space-y-4">
      {_field(s['from'], "<input type='text' name='from_station' list='stations' required class='" + _INPUT + "'>")}
      {_field(s['to'], "<input type='text' name='to_station' list='stations' required class='" + _INPUT + "'>")}
      <button type="submit" class="w-full bg-ink hover:bg-black active:scale-[0.99] transition text-white font-semibold tracking-[0.28em] text-sm rounded-2xl py-3.5">{esc(s['search'])}</button>
    </form>
  </section>

  <p class="text-[11.5px] leading-relaxed text-neutral-500 px-1">{esc(s['note'])}</p>
</main>
"""
    return _chrome(lang, body)


@app.post("/plan", response_class=HTMLResponse)
async def plan(
    request: Request,
    start_station: str = Form(...),
    tags: list[str] = Form(default=[]),
    budget: str = Form("3000"),
    people: str = Form("2"),
    start_time: str = Form("09:30"),
    max_spots: str = Form("3"),
    rain: str = Form("auto"),
    lang: str | None = None,
) -> HTMLResponse:
    lang = pick_lang(request, lang)
    s = STR[lang]
    if (limited := _rate_limited(request, lang)) is not None:
        return limited
    # Only tags the form offers (this also caps how many there can be).
    known = set(_state["tags"])
    if any(t not in known for t in tags):
        return _error_page(lang, s["err_tags"])
    tags = sorted(set(tags)) or ["观光"]
    numbers = {"budget_jpy": _int_field(budget, *BUDGET_RANGE),
               "people": _int_field(people, *PEOPLE_RANGE),
               "max_spots": _int_field(max_spots, *MAX_SPOTS_RANGE)}
    if None in numbers.values():
        return _error_page(lang, s["err_number"])
    req = {"start_station": start_station, "tags": tags, **numbers,
           "start_time": start_time, "thread_id": "web"}
    if rain == "rain":
        req["assume_rain"] = True
    elif rain == "sun":
        req["assume_rain"] = False
    try:
        out = await build_timed_plan(_state["tools"], req)
    except PlanRequestError as exc:
        message = {"station": s["err_station"], "time": s["err_time"],
                   "tags": s["err_tags"]}.get(exc.code, s["err_h"])
        return _error_page(lang, message, str(exc))
    shown = out["request"]
    name_key = {"ja": "name_ja", "zh": "name", "en": "name_en"}[lang]
    desc_key = {"ja": "desc_ja", "zh": "desc_zh", "en": "desc_en"}[lang]
    items = []
    for i, t in enumerate(out["timeline"]):
        move = ""
        if i > 0:
            move = (f"<div class='text-[11px] tracking-[0.14em] text-neutral-400 mb-2'>"
                    f"{esc(s['move'])} {esc(t['travel_min'])} {esc(s['min'])}</div>")
        if t["cost_jpy"] is None:  # OSM spot: price and hours unknown, not free
            cost = f"<span class='badge badge-outline text-neutral-500 font-medium'>{esc(s['unverified'])}</span>"
        elif t["cost_jpy"]:
            cost = f"<span class='badge badge-outline border-persimmon/50 text-persimmon font-medium'>{esc(s['ticket'])} ¥{esc(t['cost_jpy'])}{esc(s['per_person'])}</span>"
        else:
            cost = f"<span class='badge badge-outline border-emerald-700/40 text-emerald-800 font-medium'>{esc(s['free'])}</span>"
        wait = (f"<span class='text-xs text-neutral-400'>{esc(s['wait'])} {esc(t['wait_min'])} {esc(s['min'])}</span>"
                if t["wait_min"] > 0 else "")
        note = t["price_note"].get(lang, "")
        price_note = f"<p class='text-[11.5px] text-neutral-500 mt-1.5'>{esc(note)}</p>" if note else ""
        line = "<div class='absolute left-1/2 -translate-x-1/2 top-[26px] bottom-[-8px] w-px bg-neutral-300'></div>" if i < len(out["timeline"]) - 1 else ""
        items.append(f"""
<div class="flex">
  <div class="w-12 flex-none text-right pr-2 pt-[15px] text-sm font-semibold tabular-nums">{esc(t['arrive'])}</div>
  <div class="relative w-6 flex-none">
    {line}
    <div class="tl-dot absolute left-1/2 -translate-x-1/2 top-[19px]"></div>
  </div>
  <div class="flex-1 min-w-0 pb-7">
    {move}
    <div class="bg-white rounded-2xl ring-1 ring-black/5 shadow-sm p-4">
      <div class="text-[17px] font-semibold leading-snug">{esc(t[name_key])}</div>
      <p class="text-[13px] text-neutral-500 leading-relaxed mt-1">{esc(t[desc_key])}{_wiki_credit(t) if t[desc_key] else ""}</p>
      <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 mt-3">
        <span class="text-[13px] text-neutral-600 tabular-nums">{esc(s['visit'])} {esc(t['visit'])}</span>
        {cost}{wait}
      </div>
      {price_note}
    </div>
  </div>
</div>""")
    timeline = ("<div>" + "".join(items) + "</div>"
                if items else f"<p class='text-neutral-500'>{esc(s['no_plan'])}</p>")
    dropped = "".join(
        f"<div class='text-xs text-amber-700 bg-amber-50 ring-1 ring-amber-200/60 rounded-xl px-3 py-2 mt-2'>{esc(s['dropped'])}：{esc(d[name_key])}</div>"
        for d in out["dropped"]
    )
    body = f"""
<main class="mt-7">
  <div class="flex items-baseline justify-between px-1">
    <h2 class="text-base font-semibold">{esc(shown['start_station'])} {esc(s['depart'])} · {esc(shown['start_time'])} · {esc(shown['people'])} {esc(s['persons'])}</h2>
  </div>
  <div class="mt-4">{timeline}</div>
  {dropped}
  <div class="sticky bottom-3 mt-2 bg-ink text-white rounded-2xl px-5 py-4 flex items-center justify-between shadow-lg">
    <span class="text-xs tracking-[0.14em] text-white/70">{esc(s['total_move'])} {esc(out['total_travel_min'])} {esc(s['min'])}</span>
    <span class="text-sm">{esc(s['total_ticket'])} <span class="text-lg font-semibold">¥{esc(out['total_cost_jpy'])}</span></span>
  </div>
  {_back(lang)}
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
    if (limited := _rate_limited(request, lang)) is not None:
        return limited
    from_station, to_station = from_station.strip(), to_station.strip()
    router = get_router()
    for name in (from_station, to_station):
        if not router.has_station(name):
            return _error_page(lang, s["err_station"], name)
    from_station, to_station = router.canonical(from_station), router.canonical(to_station)
    # Dijkstra is CPU-bound: keep it off the event loop.
    payload = await asyncio.to_thread(router.route, from_station, to_station)
    if "error" in payload:
        return _error_page(lang, s["err_route"], payload["error"], status_code=404)
    legs = "".join(
        f"""<div class="flex gap-3.5 py-3.5 border-b border-black/5 last:border-0">
              <div class="w-1.5 rounded-full flex-none" style="background:{line_color(l['line'])}"></div>
              <div>
                <div class="font-semibold text-[15px]">{esc(l['line'])}</div>
                <div class="text-xs text-neutral-500 mt-0.5">{esc(l['from'])} → {esc(l['to'])} · {esc(l['stops'])} · {round(l['minutes'])} {esc(s['min'])}</div>
              </div></div>"""
        for l in payload["legs"]
    )
    body = f"""<main class="mt-7">
  <section class="bg-white rounded-3xl ring-1 ring-black/5 shadow-sm p-5 sm:p-6">
    <h2 class="text-base font-semibold">{esc(from_station)} → {esc(to_station)}</h2>
    <div class="mt-2">{legs}</div>
    <div class="flex items-baseline justify-between mt-4 pt-4 border-t border-black/5">
      <span class="text-xs tracking-[0.14em] text-neutral-500">{esc(s['transfers'])} {esc(payload['transfers'])} {esc(s['times'])}</span>
      <span class="text-lg font-semibold">{round(payload['total_minutes_approx'])} {esc(s['min'])}</span>
    </div>
    <p class="text-[11.5px] text-neutral-500 mt-3">{esc(s['approx'])}</p>
  </section>
</main>"""
    return _chrome(lang, body + _back(lang))


@app.exception_handler(RequestValidationError)
async def _invalid_request(request: Request, exc: RequestValidationError) -> HTMLResponse:
    # A missing or malformed form field (e.g. no start station): the same
    # localised 400 page as any other bad input, not FastAPI's JSON 422.
    lang = pick_lang(request, request.query_params.get("lang"))
    fields = sorted({str(e.get("loc", ("", ""))[-1]) for e in exc.errors()})
    return _error_page(lang, STR[lang]["err_h"], ", ".join(fields))


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> HTMLResponse:
    # Last resort: log the traceback, show a page without internals.
    log.exception("unhandled error on %s", request.url.path)
    lang = pick_lang(request, request.query_params.get("lang"))
    return _error_page(lang, STR[lang]["err_server"], status_code=500)


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "stations": len(_state["stations"]), "tags": len(_state["tags"])}
