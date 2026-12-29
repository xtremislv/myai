"""Scouts that take products from competitors' YouTube Shorts and ask for the matching Instagram reel (owner, 2026-12-29)."""
from __future__ import annotations

import datetime as dt
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import coverage
from app import scout as scouts
from app.browsing import youtube
from app.db.session import (
    Base,
    ChannelSync,
    ChannelVideo,
    Report,
    Scout,
    ScoutFinding,
    ScoutRun,
    User,
)
from app.departments.registry import seed_departments
from app.request_manager import guards
from app.whatsapp import scouts as wa

NOW = dt.datetime.now(dt.timezone.utc)
REEL = "https://www.instagram.com/reel/DAbc-12_xyZ/"


@pytest.fixture
def db(monkeypatch):
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, expire_on_commit=False)
    with Session() as s:
        seed_departments(s)
        s.add(User(id="r1", username="r1", password_hash="x", roles=["researcher"], prefs={}))
        s.add(User(id="h1", username="h1", password_hash="x", roles=["hr"], prefs={}))
        s.commit()
    monkeypatch.setattr(wa, "SessionLocal", Session)
    monkeypatch.setattr(scouts, "save_report", lambda session, scout: "key")
    monkeypatch.setattr(guards, "is_nsfw", lambda text: ("BAD" in text, "x"))
    return Session


# ---- which videos ----
def _video(i, seconds, views=2_000_000, days=300):
    return ChannelVideo(id=i, channel_id="UCa", title=i, description="", views=views, seconds=seconds,
                        published_at=NOW - dt.timedelta(days=days))


def test_only_old_shorts_with_enough_views_count(db):
    with db() as s:
        s.add_all([_video("big", 40, 9_000_000), _video("edge", 180), _video("long", 181), _video("unknown", 0),
                   _video("unread", None), _video("small", 40, 900_000), _video("recent", 40, days=100)])
        s.commit()
        assert [v.id for v in coverage.hits(s, ["UCa"], 1_000_000, 180, shorts=True)] == ["big", "edge"]
        assert len(coverage.hits(s, ["UCa"], 1_000_000, 180)) == 5


def test_lengths_are_filled_in_once_even_for_deleted_videos(db, monkeypatch):
    asked = []
    monkeypatch.setattr(youtube, "channels", lambda ids, key: [youtube.Channel(
        id="UCa", title="A", handle="@a", subscribers=1, views=1, videos=2, created="", country="", description="",
        uploads="UU")])
    monkeypatch.setattr(youtube, "upload_page", lambda pl, key, page="": (["kept", "deleted"], ""))
    monkeypatch.setattr(youtube, "_videos", lambda ids, key: (asked.append(sorted(ids)), [youtube.Video(
        id=i, title=i, channel="A", published="2026-01-02", views=5, duration="PT45S") for i in ids if i == "kept"])[1])
    with db() as s:
        s.add_all([_video("kept", None), _video("deleted", None),
                   ChannelSync(channel_id="UCa", title="A", refs=[], videos=2, synced_at=NOW, stats_at=NOW)])
        s.commit()
        coverage.sync(s, "UCa", "k")
        assert asked == [["deleted", "kept"]]
        assert (s.get(ChannelVideo, "kept").seconds, s.get(ChannelVideo, "deleted").seconds) == (45, 0)
        coverage.sync(s, "UCa", "k")
        assert len(asked) == 1  # read today, nothing missing


def test_two_competitors_on_one_line_are_both_followed(db, monkeypatch):
    """2026-12-18: "@a, @b" on one line was remembered as @b alone, and the scout lost @a."""
    st = scouts.clean_settings({"competitor_channels": ["@a, @b"], "own_channels": "ours"})
    assert st["competitor_channels"] == ["@a", "@b"] and st["own_channels"] == ["ours"]
    ids = {"@a": ["UCa"], "@b": ["UCb"], "@a, @b": ["UCa", "UCb"]}
    monkeypatch.setattr(youtube, "channel_ids", lambda ref, key: ids[ref])
    with db() as s:
        s.add_all([ChannelSync(channel_id=c, title=c, refs=["@a, @b"], videos=0) for c in ("UCa", "UCb")])  # as it was
        s.commit()
        for refs in (["@a, @b"], ["@a, @b"], ["@a", "@b"], ["@a", "@b"]):
            assert coverage.resolve(s, refs, "k") == ["UCa", "UCb"]


# ---- rounds ----
def _short(i, title, views=3_000_000):
    return {"id": i, "title": title, "description": f"about {title}", "views": views, "channel": "Rival",
            "published": "2026-01-01", "url": f"https://www.youtube.com/watch?v={i}"}


def _tools(shorts=(), products=None, available=(), fail=(), pinned="", covered=None, searched=None, seen=None):
    products = products or {}

    def chat(system, user, max_tokens):
        if system.startswith("You read the text of a short video"):
            (seen if seen is not None else []).append(user)
            title = user.split("Title: ")[1].split("\n")[0]
            return "no idea" if title in fail else json.dumps(products.get(title, []))
        if system.startswith("You match a product"):
            return json.dumps({"name": pinned, "link": "https://shop.in/p"})
        if system.startswith("We run YouTube channels"):
            return "[1]"
        if system.startswith("You judge one product"):
            name = user.split("Product: ")[1].split(" (")[0]
            assert "sold in India" in system
            return json.dumps({"is_specific_product": True, "scores": {"Available in India": 9 if name in available else 1},
                               "summary": f"{name}.", "why": "listing", "video_shows_product": True,
                               "product_link": "https://amazon.in/dp/1", "price": "₹999"})
        raise AssertionError(system[:60])

    def find(q):
        (searched if searched is not None else []).append(q)
        return "results"

    def no_search(name):
        raise AssertionError("the Short is the reference video: no YouTube search")

    return scouts.Tools(youtube_page=find, reddit=find, stores=find, web=find, shops=find, video=no_search, chat=chat,
                        covered=covered, video_ready=lambda: True, shorts=lambda refs, views, age: list(shorts),
                        comments=lambda i: ["it's the Flip Lamp 2"])


def _exact(name):
    return [{"name": name, "what": "a gadget", "exact": True, "search": name}]


def _scout(s, **extra):
    return scouts.create(s, "researcher", "TechWiser Instagram", "r1", {**scouts.TECHWISER_SHORTS, **extra})


def _finds(s):
    return {f.name: f for f in s.query(ScoutFinding)}


def test_products_are_kept_only_when_available_in_india(db):
    seen: list[str] = []
    tools = _tools([_short("a", "lamp"), _short("b", "mug"), _short("c", "phone tip")],
                   {"lamp": _exact("Flip Lamp"), "mug": _exact("Moon Mug")}, ["Flip Lamp"], seen=seen)
    with db() as s:
        sc = _scout(s)
        run = scouts.run_round(s, sc, tools)
        finds = _finds(s)
        assert (run.judged, run.added) == (2, 1) and "no product named" in run.notes and "it's the Flip Lamp 2" in seen[0]
        lamp = finds["Flip Lamp"]
        assert (lamp.status, lamp.video_url, lamp.video_views) == ("new", "https://www.youtube.com/watch?v=a", 3_000_000)
        assert lamp.product_url == "https://amazon.in/dp/1" and lamp.reel_url == ""
        assert finds["Moon Mug"].status == "below" and "Available in India" in finds["Moon Mug"].why
        again = scouts.run_round(s, sc, tools)
        assert (again.judged, again.queries) == (0, []) and "0 not looked at yet" in again.notes


def test_a_described_product_is_found_on_the_internet_or_passed_over(db):
    vague = {"wow": [{"name": "folding lamp", "what": "a lamp that folds", "exact": False, "search": "folding book lamp"}]}
    searched: list[str] = []
    with db() as s:
        run = scouts.run_round(s, _scout(s), _tools([_short("a", "wow")], vague))
        assert run.judged == 0 and "couldn't tell which product" in run.notes
        scouts.run_round(s, _scout(s), _tools([_short("a", "wow")], vague, ["Lumio Book Lamp"], pinned="Lumio Book Lamp",
                                              searched=searched))
        assert _finds(s)["Lumio Book Lamp"].status == "new"
        assert "folding book lamp" in searched and "Lumio Book Lamp price India" in searched


def test_shorts_without_a_product_dont_use_up_the_round_and_a_failure_is_tried_once_more(db):
    shorts = [_short("bad", "broken", 9_000_000), *[_short(f"n{i}", f"news {i}") for i in range(3)], _short("z", "lamp")]
    tools = _tools(shorts, {"lamp": _exact("Flip Lamp")}, ["Flip Lamp"], fail=["broken"])
    with db() as s:
        sc = _scout(s, per_round=1)
        looked = [[q.split("=")[-1] for q in scouts.run_round(s, sc, tools).queries] for _ in range(3)]
        assert looked == [["bad", "n0", "n1", "n2"], ["z"], ["bad"]]
        assert scouts.run_round(s, sc, tools).queries == [] and _finds(s)["Flip Lamp"].status == "new"


def test_the_daily_budget_and_what_we_already_covered(db):
    shorts = [_short(c, f"item {c}") for c in "abc"]
    products = {v["title"]: _exact(f"Zed{v['id']} Item") for v in shorts}
    ours = [{"title": "We showed it", "url": "https://www.youtube.com/watch?v=x", "description": ""}]
    with db() as s:
        sc = _scout(s, daily_lookups=1)
        assert scouts.run_round(s, sc, _tools(shorts, products)).judged == 1
        assert "budget is used up" in scouts.run_round(s, sc, _tools(shorts, products)).notes
        sc2 = _scout(s)
        run = scouts.run_round(s, sc2, _tools(shorts[:1], products, covered=lambda refs, names: {names[0]: ours}))
        assert run.judged == 0 and "already covered by us" in s.query(ScoutFinding).filter_by(scout_id=sc2.id).one().why
        assert "no competitor channels" in scouts.run_round(s, _scout(s, competitor_channels=[]), _tools()).notes


# ---- the matching reel ----
@pytest.mark.parametrize("text, link", [
    ("see https://www.instagram.com/reel/DAbc-12_xyZ/?igsh=1 wow", REEL), ("instagram.com/rival/reels/DAbc-12_xyZ", REEL),
    ("https://www.instagram.com/p/DAbc-12_xyZ/", "https://www.instagram.com/p/DAbc-12_xyZ/"),
    ("https://www.instagram.com/share/reel/BAxyz12/", "https://www.instagram.com/share/reel/BAxyz12/"),
    ("https://notinstagram.com/reel/DAbc-12_xyZ/", ""), ("https://www.instagram.com/rival/", ""), ("javascript:alert(1)", "")])
def test_reel_links(text, link):
    assert scouts.reel_link(text) == link


def test_only_scout_messages_with_a_reel_are_taken():
    assert wa.parse(f"Scout: {REEL}?igsh=abc Flip Lamp") == (REEL, "Flip Lamp")
    assert wa.parse(f"scout {REEL}") == (REEL, "")
    for other in (f"{REEL} what is this?", "scout for a lamp", f"scouting {REEL}", ""):
        assert wa.parse(other) is None


def _find(s, sc, name, status="new"):
    s.add(ScoutFinding(id=name, scout_id=sc.id, run_id="r", key=scouts.key_of(name), name=name, summary="", scores={},
                       total=9, status=status, price="", why="", reviewed_by=""))
    s.commit()


def _say(user, text, tools=None):
    said: list[str] = []
    return wa.handle(user, *wa.parse(text), said.append, tools), said


def test_a_reel_is_added_to_the_find_it_names(db):
    with db() as s:
        sc = _scout(s)
        _find(s, sc, "Lumio Book Lamp")
        _find(s, sc, "Arc Mouse Black")
        _find(s, sc, "Arc Mouse White")
    assert _say("r1", f"scout {REEL}")[1][0].count("Lumio Book Lamp") == 1  # no name: it asks, and lists what waits
    done, said = _say("r1", f"scout {REEL} this Lumio book lamp is mad")
    assert done and "Added the reel to *Lumio Book Lamp*" in said[0]
    with db() as s:
        assert s.get(ScoutFinding, "Lumio Book Lamp").reel_url == REEL
        assert scouts.find_named(s, s.query(Scout).one().id, "arc mouse") is None  # two fit: never a guess
        assert len(scouts.without_reel(s, s.query(Scout).one().id)) == 2


def test_an_unknown_reels_product_is_looked_up(db):
    with db() as s:
        _scout(s)
    tools = _tools(products={"Moon Mug that glows": _exact("Moon Mug")}, available=["Moon Mug"])
    done, said = _say("r1", f"scout {REEL} Moon Mug that glows", tools)
    assert done and "*Moon Mug*: available in India, ₹999" in said[-1] and "https://amazon.in/dp/1" in said[-1]
    with db() as s:
        assert _finds(s)["Moon Mug"].reel_url == REEL and s.query(ScoutRun).one().trigger == scouts.SHARED
        s.query(ScoutFinding).update({"status": "rejected"})
        s.commit()
    assert "already checked" in _say("r1", f"scout {REEL} Moon Mug that glows", tools)[1][-1]
    assert "couldn't work out" in _say("r1", f"scout {REEL} no clue", tools)[1][-1]


def test_reels_are_limited_per_day_screened_and_for_members_only(db):
    with db() as s:
        sc = _scout(s)
        assert _say("h1", f"scout {REEL} Moon Mug") == (False, [])  # not in Research: an ordinary message
        assert "blocked" in _say("r1", f"scout {REEL} BAD words", _tools())[1][0] and s.query(Report).count() == 1
        s.add_all([ScoutRun(id=str(i), scout_id=sc.id, trigger=scouts.SHARED, status="done", queries=[], candidates=0,
                            judged=0, added=0, notes="", started_at=dt.datetime.now(dt.timezone.utc))
                   for i in range(scouts.SHARED_PER_DAY)])
        s.commit()
    assert "tomorrow" in _say("r1", f"scout {REEL} Moon Mug", _tools())[1][-1]
