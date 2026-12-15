"""live_server tools with the network mocked."""
import pytest

from travel_agent import live_server

# A trimmed real reply from the FOSSGIS foot profile (浅草寺 -> 東京スカイツリー).
FOOT_REPLY = {"code": "Ok", "routes": [{"distance": 1746.4, "duration": 1397.1, "legs": []}]}


def _walk(*args):
    fn = getattr(live_server.plan_walk, "fn", live_server.plan_walk)
    return fn(*args)


def test_plan_walk_uses_the_foot_profile_duration(monkeypatch):
    # Regression: the OSRM demo server only has a car profile, so its
    # "duration" was a drive time and was thrown away.
    calls = []
    monkeypatch.setattr(live_server, "_get_json", lambda url, params=None, **_: calls.append(url) or FOOT_REPLY)
    out = _walk("浅草寺", "Tokyo Skytree")
    assert calls[0].startswith("https://routing.openstreetmap.de/routed-foot/route/v1/foot/")
    assert out["distance_km"] == 1.75 and out["duration_min"] == 23
    assert "OpenStreetMap" in out["source"]


@pytest.mark.parametrize("names", [("浅草寺", "nowhere"), ("nowhere", "浅草寺")])
def test_plan_walk_unknown_spot_makes_no_request(monkeypatch, names):
    monkeypatch.setattr(live_server, "_get_json", lambda *a, **k: pytest.fail("network called"))
    assert "error" in _walk(*names)


def test_plan_walk_reports_no_route(monkeypatch):
    monkeypatch.setattr(live_server, "_get_json", lambda *a, **k: {"code": "NoRoute", "routes": []})
    assert "NoRoute" in _walk("浅草寺", "東京スカイツリー")["error"]


def test_requests_identify_the_client(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout):
        seen["ua"] = req.get_header("User-agent")
        return Resp()

    monkeypatch.setattr(live_server.urllib.request, "urlopen", fake_urlopen)
    live_server._get_json("https://example.invalid/x", {"a": 1})
    assert seen["ua"] == live_server.USER_AGENT
