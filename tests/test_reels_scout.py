"""Scouts that take products from other channels' Instagram reels (owner, 2026-12-29): Meta's official API
(app/browsing/instagram.py), what is kept of it (app/coverage.py) and the rounds (app/scout.py)."""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import coverage
from app import scout as scouts
from app.browsing import instagram
from app.db.session import Base, ChannelSync, ChannelVideo, ScoutFinding, ScoutRun

NOW = dt.datetime.now(dt.timezone.utc)


@pytest.fixture
def db():
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng, expire_on_commit=False)


@pytest.fixture
def connected(monkeypatch):
    monkeypatch.setattr(instagram, "get_settings", lambda: SimpleNamespace(
        instagram_token="TOKEN", instagram_user_id="178", instagram_api_version="v27.0"))


def _post(code, views=2_000_000, days=300, caption="A lamp", kind="VIDEO"):
    return {"id": "1", "caption": caption, "media_type": kind, "permalink": f"https://www.instagram.com/reel/{code}/",
            "timestamp": (NOW - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S+0000"),
            **({"view_count": views} if views is not None else {})}


# ---- Meta's API ----
def test_a_page_of_posts_is_asked_with_the_token_in_a_header_only(connected, monkeypatch):
    seen = []

    def get_json(url, headers):
        seen.append((url, headers))
        return 200, {"business_discovery": {"media": {"data": [_post("AAAAAAAAAAA")], "paging": {"cursors": {"after": "CUR"}}}}}

    monkeypatch.setattr(instagram, "get_json", get_json)
    posts, after = instagram.media_page("rival.tech", "PREV")
    [(url, headers)] = seen
    asked = parse_qs(urlsplit(url).query)["fields"][0]
    assert url.startswith("https://graph.facebook.com/v27.0/178?") and "TOKEN" not in url
    assert headers == {"Authorization": "Bearer TOKEN"} and after == "CUR" and len(posts) == 1
    assert asked.startswith("business_discovery.username(rival.tech){media.after(PREV).limit(50){") and "view_count" in asked


@pytest.mark.parametrize("status, code, words, account", [
    (400, 190, "access token", False), (400, 4, "limiting", False), (429, None, "limiting", False),
    (400, 10, "permission", False), (400, 110, "business or creator", True), (500, 2, "answered 500", True)])
def test_refusals_are_explained_without_the_token(connected, monkeypatch, status, code, words, account):
    monkeypatch.setattr(instagram, "get_json", lambda u, h: (status, {"error": {"code": code, "message": "TOKEN"}}))
    with pytest.raises(instagram.InstagramError) as e:
        instagram.media_page("rival")
    assert words in str(e.value) and "TOKEN is" not in str(e.value) and e.value.account is account


def test_usernames_and_links(monkeypatch):
    assert [instagram.username(x) for x in ("@Beebom.Co", "https://www.instagram.com/rival_1/?hl=en", "a b", "x){media")] == [
        "beebom.co", "rival_1", "", ""]
    assert instagram.shortcode("https://www.instagram.com/reel/DAbc-12_xyZ/") == "DAbc-12_xyZ"
    st = scouts.clean_settings({"method": "reels", "instagram_channels": ["@one, @two", "https://instagram.com/one/"]})
    assert st["instagram_channels"] == ["one", "two"] and scouts.clean_settings({})["method"] == "search"
    with pytest.raises(ValueError, match="not an Instagram username"):
        scouts.clean_settings({"instagram_channels": ["name){x}"]})


# ---- what is kept ----
def test_only_old_reels_with_enough_views_count(db, connected, monkeypatch):
    pages = {"": ([_post("NEWNEWNEW01", days=10), _post("SMALLSMALL1", views=900_000), _post("PHOTOPHOTO1", kind="IMAGE")], "p2"),
             "p2": ([_post("BIGBIGBIG01", views=5_000_000), _post("HIDDENVIEW1", views=None), _post("OKOKOKOKOK1")], "")}
    asked = []
    monkeypatch.setattr(instagram, "media_page", lambda name, after="": (asked.append(after), pages[after])[1])
    with db() as s:
        found, problems = coverage.reels(s, ["rival"], 1_000_000, 180)
        assert [r["url"] for r in found] == ["https://www.instagram.com/reel/BIGBIGBIG01/",
                                             "https://www.instagram.com/reel/OKOKOKOKOK1/"]
        assert problems == [] and found[0]["channel"] == "@rival" and s.query(ChannelVideo).count() == 5
        coverage.reels(s, ["rival"], 1_000_000, 180)
        assert asked == ["", "p2"]  # read today already
        s.get(ChannelSync, "ig:rival").synced_at = NOW - dt.timedelta(days=2)
        s.commit()
        coverage.reels(s, ["rival"], 1_000_000, 180)
        assert asked == ["", "p2", ""]  # the next day: only until a known reel


def test_a_refusal_midway_keeps_what_was_read_and_starts_over_later(db, connected, monkeypatch):
    calls = []

    def page(name, after=""):
        calls.append((name, after))
        if after:
            raise instagram.InstagramError("Instagram is limiting requests; trying again later")
        return [_post("FIRSTFIRST1")], "p2"

    monkeypatch.setattr(instagram, "media_page", page)
    with db() as s:
        found, problems = coverage.reels(s, ["rival", "other"], 1_000_000, 180)
        assert len(found) == 1 and "limiting" in problems[0] and ("other", "") not in calls  # it would be refused too
        sync = s.get(ChannelSync, "ig:rival")
        assert sync.stats_at is None  # not read to the end yet
        coverage.reels(s, ["rival"], 1_000_000, 180)
        assert calls.count(("rival", "")) == 1  # not at once
        sync.synced_at = NOW - dt.timedelta(hours=23)
        s.commit()


# ---- rounds ----
def _reel(code, caption, views=3_000_000):
    return {"id": f"ig:{code}", "title": caption[:60], "description": caption, "views": views, "channel": "@rival",
            "published": "2026-01-01", "url": f"https://www.instagram.com/reel/{code}/"}


def _tools(reels, products, available=(), fail=(), pinned="", covered=None, searched=None):
    def chat(system, user, max_tokens):
        if system.startswith("You read an Instagram reel"):
            caption = user.split("Caption: ")[1]
            if caption in fail:
                return "no idea"
            return json.dumps(products.get(caption, []))
        if system.startswith("You match a product"):
            return json.dumps({"name": pinned, "link": "https://shop.in/p"})
        if system.startswith("We run YouTube channels"):
            return "[1]"
        if system.startswith("You judge one product"):
            name = user.split("Product: ")[1].split(" (")[0]
            assert "sold in India" in system and "This is the Instagram reel" in user
            return json.dumps({"is_specific_product": True, "scores": {"Available in India": 9 if name in available else 1},
                               "summary": f"{name}.", "why": "listing", "video_shows_product": True,
                               "product_link": "https://amazon.in/dp/1", "price": "₹999"})
        raise AssertionError(system[:60])

    def find(q):
        (searched if searched is not None else []).append(q)
        return "results"

    def no_youtube(name):
        raise AssertionError("a reel is its own video: no YouTube lookup")

    return scouts.Tools(youtube_page=find, reddit=find, stores=find, web=find, shops=find, video=no_youtube, chat=chat,
                        covered=covered, video_ready=lambda: False, reels=lambda names, views, age: (reels, []),
                        reels_problem=lambda: "")


def _exact(name):
    return [{"name": name, "what": "a gadget", "exact": True, "search": name}]


def _reels_scout(s, **extra):
    return scouts.create(s, "researcher", "TechWiser Instagram", "r1",
                         {**scouts.TECHWISER_REELS, "instagram_channels": ["rival"], **extra})


def _finds(s):
    return {f.name: f for f in s.query(ScoutFinding)}


def test_products_from_reels_are_kept_only_when_available_in_india(db):
    reels = [_reel("A1A1A1A1A1A", "Flip Lamp"), _reel("B1B1B1B1B1B", "Moon Mug"), _reel("C1C1C1C1C1C", "phone tip")]
    tools = _tools(reels, {"Flip Lamp": _exact("Flip Lamp"), "Moon Mug": _exact("Moon Mug")}, available=["Flip Lamp"])
    with db() as s:
        sc = _reels_scout(s)
        run = scouts.run_round(s, sc, tools)
        finds = _finds(s)
        assert (run.judged, run.added) == (2, 1) and "no product named" in run.notes
        assert finds["Flip Lamp"].status == "new" and finds["Flip Lamp"].video_url.endswith("/A1A1A1A1A1A/")
        assert finds["Flip Lamp"].video_views == 3_000_000 and finds["Flip Lamp"].product_url == "https://amazon.in/dp/1"
        assert finds["Moon Mug"].status == "below" and "Available in India" in finds["Moon Mug"].why
        again = scouts.run_round(s, sc, tools)
        assert (again.judged, again.queries) == (0, []) and "0 not looked at yet" in again.notes


def test_a_described_product_is_found_on_the_internet_or_passed_over(db):
    vague = {"wow lamp": [{"name": "folding lamp", "what": "a lamp that folds", "exact": False, "search": "folding book lamp"}]}
    searched: list[str] = []
    with db() as s:
        sc = _reels_scout(s)
        run = scouts.run_round(s, sc, _tools([_reel("A1A1A1A1A1A", "wow lamp")], vague, pinned=""))
        assert run.judged == 0 and "couldn't tell which product" in run.notes
        sc2 = _reels_scout(s)
        scouts.run_round(s, sc2, _tools([_reel("A1A1A1A1A1A", "wow lamp")], vague, ["Lumio Book Lamp"],
                                        pinned="Lumio Book Lamp", searched=searched))
        assert _finds(s)["Lumio Book Lamp"].status == "new"
        assert "folding book lamp" in searched and "Lumio Book Lamp price India" in searched


def test_a_failed_reel_gets_one_more_try_after_the_others(db):
    reels = [_reel("A1A1A1A1A1A", "broken", 9_000_000), _reel("B1B1B1B1B1B", "Flip Lamp")]
    tools = _tools(reels, {"Flip Lamp": _exact("Flip Lamp")}, ["Flip Lamp"], fail=["broken"])
    with db() as s:
        sc = _reels_scout(s, per_round=1)
        looked = [scouts.run_round(s, sc, tools).queries for _ in range(4)]
    url = "https://www.instagram.com/reel/A1A1A1A1A1A/"
    assert looked == [[scouts.RETRY + url], ["https://www.instagram.com/reel/B1B1B1B1B1B/"], [scouts.RETRY + url], []]


def test_the_daily_budget_and_what_we_already_covered(db):
    reels = [_reel(f"{c}1{c}1{c}1{c}1{c}1{c}", f"Item {c} Zed{c}") for c in "ABC"]
    products = {r["description"]: _exact(r["description"]) for r in reels}
    with db() as s:
        sc = _reels_scout(s, daily_lookups=1)
        run = scouts.run_round(s, sc, _tools(reels, products))
        assert run.judged == 1 and len(run.queries) == 1 and "budget is used up" in run.notes
        ours = [{"title": "We showed it", "url": "https://www.youtube.com/watch?v=x", "description": ""}]
        sc2 = _reels_scout(s)
        run = scouts.run_round(s, sc2, _tools(reels[:1], products, covered=lambda refs, names: {names[0]: ours}))
        assert run.judged == 0 and "already covered by us" in s.query(ScoutFinding).filter_by(scout_id=sc2.id).one().why


def test_a_scout_says_what_it_still_needs(db, monkeypatch):
    st = scouts.clean_settings(scouts.TECHWISER_REELS)
    assert "no Instagram channels" in scouts.reels_blocked(st)
    monkeypatch.setattr(instagram, "get_settings", lambda: SimpleNamespace(instagram_token="", instagram_user_id=""))
    assert "isn't connected" in scouts.reels_blocked({**st, "instagram_channels": ["rival"]})
    assert scouts.reels_blocked(scouts.clean_settings({})) == ""
    with db() as s:
        tools = _tools([], {})
        tools.reels_problem = None
        run = scouts.run_round(s, _reels_scout(s), tools)
        assert "isn't connected" in run.notes and run.queries == [] and s.query(ScoutRun).count() == 1
