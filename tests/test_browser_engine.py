"""Obscura first, Chromium when a page fails there or the person asks (app/browsing/browser.py)."""
from __future__ import annotations

import asyncio

import pytest

from app import config
from app.browsing import browser as bmod

GOOD = "<html><head><title>Kettles</title></head><body>" + "Foldable electric kettle, 1 litre. " * 30 + "</body></html>"
REFUSED = "<html><head><title>Access Denied</title></head><body>You don't have permission to access this server.</body></html>"
SIGN_IN = ("<html><head><title>Sign in</title></head><body>Sign in to continue. Email or mobile number. Password."
           " Forgot password? New customer? Create your account.</body></html>")


class Resp:
    def __init__(self, status=200):
        self.status = status


class Page:
    def __init__(self, engine, sites):
        self.engine, self.sites, self.url, self.clicked = engine, sites, "about:blank", []

    async def goto(self, url, **_):
        how = self.sites.get((self.engine, url), GOOD)
        if how == "crash":
            raise RuntimeError("engine fell over")
        self.url = url
        return Resp(403 if how is REFUSED else 200)

    async def content(self):
        return self.sites.get((self.engine, self.url), GOOD) if self.url.startswith("http") else "<html></html>"

    async def evaluate(self, js, *args):
        return [{"ref": i} for i in range(10)]

    def set_default_timeout(self, _):
        pass


class Context:
    def __init__(self, engine, sites, state):
        self.engine, self.state, self.page, self.closed = engine, state, Page(engine, sites), False

    async def route(self, *_):
        pass

    async def route_web_socket(self, *_):
        pass

    async def new_page(self):
        return self.page

    async def storage_state(self):
        return {"cookies": [{"name": "signed-in", "engine": self.engine}], "origins": []}

    async def close(self):
        self.closed = True


@pytest.fixture
def make(monkeypatch):
    def build(engine_setting="obscura", obscura_up=True, sites=None):
        monkeypatch.setenv("BROWSER_ENGINE", engine_setting)
        config.get_settings.cache_clear()
        b = bmod.Browser()
        b.contexts = []
        sites = sites if sites is not None else {}

        async def fake_context(engine, storage_state):
            if engine == "obscura" and not obscura_up:
                raise ConnectionRefusedError("no obscura")
            ctx = Context(engine, sites, storage_state)
            b.contexts.append(ctx)
            return ctx, None

        async def snapshot(page, note=""):
            return f"{page.engine}|{page.url}|{note}"

        async def settle(page):
            return None

        monkeypatch.setattr(b, "_context", fake_context)
        monkeypatch.setattr(b, "_snapshot", snapshot)
        monkeypatch.setattr(b, "_settle", settle)
        monkeypatch.setattr(bmod, "check_url", lambda url: None)
        return b

    yield build
    config.get_settings.cache_clear()


URL = "https://shop.example/kettle"


def test_a_working_page_stays_in_obscura(make):
    b = make()
    out = asyncio.run(b.open("k", URL))
    assert out.startswith(f"obscura|{URL}")
    assert b.engine_of("k") == "obscura"


@pytest.mark.parametrize("how", [REFUSED, "crash", "<html><title></title><body>hi</body></html>"])
def test_a_failing_page_moves_to_chromium_and_stays_there(make, how):
    b = make(sites={("obscura", URL): how})
    out = asyncio.run(b.open("k", URL))
    assert out.startswith(f"chromium|{URL}|(Opened in Chromium")
    assert b.engine_of("k") == "chromium"
    assert b.contexts[0].closed  # the Obscura context is closed
    out = asyncio.run(b.open("k", "https://shop.example/other"))
    assert out.startswith("chromium|")  # the session stays in Chromium


def test_a_sign_in_page_is_not_a_failure(make):
    """A sign-in or CAPTCHA page is the person's to handle in any engine: no move."""
    b = make(sites={("obscura", URL): SIGN_IN})
    assert asyncio.run(b.open("k", URL)).startswith("obscura|")


def test_obscura_down_means_chromium(make):
    b = make(obscura_up=False)
    assert asyncio.run(b.open("k", URL)).startswith("chromium|")


def test_chromium_only_never_uses_obscura(make):
    b = make(engine_setting="chromium")
    assert asyncio.run(b.open("k", URL)).startswith("chromium|")
    with pytest.raises(bmod.BrowserError):
        asyncio.run(b.open("k", URL, "obscura"))


def test_the_person_can_ask_for_chromium_and_back(make):
    b = make()
    asyncio.run(b.open("k", URL))
    out = asyncio.run(b.open("k", URL, "chromium"))
    assert out.startswith("chromium|") and b.engine_of("k") == "chromium"
    # the sign-ins travel with the move
    assert b.contexts[1].state == {"cookies": [{"name": "signed-in", "engine": "obscura"}], "origins": []}
    assert asyncio.run(b.open("k", URL, "obscura")).startswith("obscura|")


def test_a_failed_step_is_not_repeated_after_the_move(make, monkeypatch):
    """A commit that fails in Obscura is not clicked in Chromium: the model is told to do it again (and a commit
    needs a new approval)."""
    b = make()
    asyncio.run(b.open("k", URL))

    async def element(page, ref):
        if page.engine == "obscura":
            raise RuntimeError("Illegal constructor")
        raise AssertionError("nothing may be clicked in Chromium by the move")

    monkeypatch.setattr(b, "_element", element)
    out = asyncio.run(b.click("k", 3, True, "Place order"))
    assert out.startswith(f"chromium|{URL}|")  # reopened at the same address
    assert "Nothing from your last step was done" in out and "new approval" in out


def test_chromium_errors_are_not_hidden(make, monkeypatch):
    b = make(engine_setting="chromium")
    asyncio.run(b.open("k", URL))

    async def element(page, ref):
        raise RuntimeError("broken")

    monkeypatch.setattr(b, "_element", element)
    with pytest.raises(RuntimeError):
        asyncio.run(b.click("k", 3))


def test_search_pages_fall_back_too(make):
    b = make(sites={("obscura", URL): REFUSED})
    html = asyncio.run(b.html_of(URL))
    assert "Foldable electric kettle" in html
    assert b.engine_of("__search__") == "chromium"
