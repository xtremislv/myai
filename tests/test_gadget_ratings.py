"""The team's Gadget Rating catalogue (app/browsing/gadgetrating.py) and the gadget_ratings tool, with a fake API."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from app.browsing import fetch, gadgetrating
from app.config import get_settings
from app.departments.packs import DEFAULT_DEPARTMENTS
from app.orchestrator import tools as T
from app.orchestrator import toolsel
from app.orchestrator.context import channel

KEY = "grk_test"
STATE = {"subject_id": "u1", "subject_roles": [], "messages": []}
GID = "376b9c18-0313-496b-9e02-511e465b1176"


def _gadget(name, overall=None, gid=GID):
    g = {"id": gid, "name": name, "brand": "Acme", "category": "Projectors", "price": "₹12,999", "summary": "Bright.",
         "features": ["4K"], "videos": [{"url": "https://youtu.be/x"}], "added_by": "Asha",
         "source_url": "https://shop.example/p?id=7&utm_source=ad&gclid=zzz", "created_at": "2026-12-14T07:17:54+00:00",
         "scores": {"rating_count": 0, "overall": None}, "ratings": []}
    if overall is not None:
        g["scores"] = {"rating_count": 1, "overall": overall, "tam": 0, "freshness": None}
        g["ratings"] = [{"person": "Ravi", "average": overall, "tam": 0, "note": "Great demo"}]
    return g


@pytest.fixture
def api(monkeypatch):
    calls = []
    answer = {"status": 200}
    gadgets = [_gadget("Prism", 8.5), _gadget("Keyboard")]

    def fake(url, headers):
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert headers == {"Authorization": f"Bearer {KEY}"} and KEY not in url
        calls.append((parts.path, q))
        if answer["status"] != 200:
            return answer["status"], {"error": "no"}
        if parts.path.endswith(GID):
            return 200, gadgets[0]
        return 200, {"total": len(gadgets), "gadgets": gadgets[int(q["offset"]):][:int(q["limit"])]}

    monkeypatch.setattr(gadgetrating, "get_json", fake)
    monkeypatch.setattr(T, "_enforce", lambda *a: None)
    monkeypatch.setattr(get_settings(), "gadget_rating_api_key", KEY)
    return calls, answer


def test_lists_scores_and_marks_unrated(api):
    out = T.gadget_ratings(STATE, sort="overall")
    assert "OVERALL 8.5 from 1 rating" in out and "Ravi 8.5" in out and "NOT RATED YET" in out
    assert "audience appeal (TAM) 0" in out and "freshness -" in out  # a zero is a score, null isn't
    assert "https://shop.example/p?id=7\n" in out  # tracking dropped, the product's own parameter kept
    assert out.startswith("<<UNTRUSTED") and KEY not in out


def test_filters_unrated_and_pages(api):
    out = T.gadget_ratings(STATE, status="unrated", days=7)
    assert "Keyboard" in out and "Prism" not in out and "1-1 of 1" in out
    assert "since" in api[0][-1][1]
    assert "offset=1" in T.gadget_ratings(STATE, limit=1)


def test_one_gadget_in_full(api):
    out = T.gadget_ratings(STATE, gadget_id=GID)
    assert "note: Great demo" in out and "* 4K" in out and "https://youtu.be/x" in out
    before = len(api[0])
    assert T.gadget_ratings(STATE, gadget_id="../gadgets").startswith("ERROR")
    assert len(api[0]) == before


def test_errors_are_plain_and_never_hold_the_key(api, monkeypatch):
    for status in (401, 404, 429, 500):
        api[1]["status"] = status
        out = T.gadget_ratings(STATE)
        assert out.startswith("ERROR") and KEY not in out
    assert T.gadget_ratings(STATE, sort="best").startswith("ERROR: sort")
    assert T.gadget_ratings(STATE, status="x").startswith("ERROR: status")
    monkeypatch.setattr(get_settings(), "gadget_rating_api_key", "")
    assert T.gadget_ratings(STATE) == T.NO_RATINGS_KEY


def test_offered_in_every_chat_and_always_shown():
    assert "gadget_ratings" not in toolsel.GROUP_OF
    for dept in (None, *(d.name for d in DEFAULT_DEPARTMENTS)):
        assert "gadget_ratings" in T.tools_for(dept)
    token = channel.set("whatsapp")
    try:
        assert "gadget_ratings" in T.tools_for(None)
    finally:
        channel.reset(token)


def test_get_json_never_follows_a_redirect(monkeypatch):
    import httpx

    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://evil.example/"})

    monkeypatch.setattr(fetch, "check_url", lambda u: u)
    monkeypatch.setattr(fetch, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    assert fetch.get_json("https://api.example/x", {"Authorization": "Bearer k"}) == (302, None)
    assert seen == ["api.example"]
