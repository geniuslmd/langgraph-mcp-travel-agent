"""Mobile-first web UI for the Tokyo day-trip planner.

Run:  uvicorn travel_agent.web.app:app --host 0.0.0.0 --port 8077

Presentation: Tailwind CSS + daisyUI, compiled ahead of time into
static/app.css (sources in web/ui-build/ at the repository root; no CDN
at runtime), with a custom palette — warm cream paper, ink text, one
persimmon accent.
Trilingual UI (日本語 default / 中文 / English) via ?lang= or cookie; spot
names and descriptions are localised in the data itself.

Everything runs in-process: the planner, the rail router and the spot
catalogue are plain function calls, and the weather comes from
live_server.get_weather through a 1-hour cache with a 3-second timeout.
MCP is the boundary for the chat agent (agent.py), not for this app,
which would otherwise spawn two server subprocesses per worker.

Pages are Jinja2 templates (templates/) with autoescaping on, so every
value — user input and data alike (station names, OSM/Wikipedia-derived
spot names and descriptions, error text) — is escaped. A
Content-Security-Policy that allows no scripts at all backs that up. The endpoints have no side effects beyond
the language cookie, so there is no CSRF token. Request bodies are capped
at MAX_BODY_BYTES, interest tags must be known tags, and POSTs are
rate-limited per client IP (RATE_LIMIT per RATE_WINDOW_S seconds).
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from travel_agent import spots as catalogue
from travel_agent.live_server import CachedWeather
from travel_agent.planner import BUDGET_RANGE, MAX_SPOTS_RANGE, PEOPLE_RANGE, PlanRequestError, build_timed_plan
from travel_agent.rail_router import get_router

HERE = Path(__file__).resolve().parent
# Autoescaping on for every template: user input and data (OSM / Wikipedia
# names and descriptions, error text) are never markup.
TEMPLATES = Environment(loader=FileSystemLoader(HERE / "templates"),
                        autoescape=select_autoescape(default=True, default_for_string=True))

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
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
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
    # the headers itself in _render().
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


LANG_LABELS = (("ja", "日本語"), ("zh", "中文"), ("en", "EN"))


def _render(template: str, lang: str, status_code: int = 200, **context) -> HTMLResponse:
    """Render a page in ``lang``; every HTML page goes through here."""
    page = TEMPLATES.get_template(template).render(lang=lang, s=STR[lang], lang_labels=LANG_LABELS, **context)
    # The security headers are set here as well as in the middleware: the
    # 500 page is rendered outside the middleware.
    resp = _secure(HTMLResponse(page, status_code=status_code))
    resp.set_cookie("lang", lang, max_age=60 * 60 * 24 * 365, samesite="lax")
    return resp


def _error_page(lang: str, message: str, detail: str = "", status_code: int = 400) -> HTMLResponse:
    return _render("error.html", lang, status_code, message=message, detail=detail)


def _int_field(value: str, lo: int, hi: int) -> int | None:
    """Form number -> int clamped to [lo, hi]; None if not a number."""
    try:
        return max(lo, min(hi, int(str(value).strip())))
    except ValueError:
        return None


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, lang: str | None = None) -> HTMLResponse:
    lang = pick_lang(request, lang)
    tags = [(t, tag_label(t, lang)) for t in _state["tags"]]
    return _render("index.html", lang, stations=_state["stations"], tags=tags)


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
           "start_time": start_time}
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
    return _render("plan.html", lang, shown=out["request"], timeline=out["timeline"], dropped=out["dropped"],
                   total_travel_min=out["total_travel_min"], total_cost_jpy=out["total_cost_jpy"],
                   name_key={"ja": "name_ja", "zh": "name", "en": "name_en"}[lang],
                   desc_key={"ja": "desc_ja", "zh": "desc_zh", "en": "desc_en"}[lang])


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
    # Python's round() (half to even), as the page has always shown it.
    legs = [dict(leg, color=line_color(leg["line"]), minutes=round(leg["minutes"])) for leg in payload["legs"]]
    return _render("route.html", lang, from_station=from_station, to_station=to_station, legs=legs,
                   transfers=payload["transfers"], total_minutes=round(payload["total_minutes_approx"]))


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
