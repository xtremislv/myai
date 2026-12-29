"""After the secure login form typed a login, the agent may press that form's Sign in button, and nothing else."""
from __future__ import annotations

import asyncio

import pytest

from app import wallet
from app.browsing import browser as bmod

PAGE = """<title>Shop</title>
<form onsubmit="document.title='signed in';return false"><input name=email><input name=pw type=password>
<button>Sign in</button><button>Sign in &amp; pay</button></form>
<form onsubmit="document.title='ordered';return false"><input name=note><button>Continue</button></form>"""
LOGIN = {"site": "shop.example", "username": "ravi@example.com", "password": "dummy-pw"}


async def _steps(pw):
    chromium = await pw.chromium.launch()
    page = await chromium.new_page()
    await page.route("**/*", lambda r: r.fulfill(content_type="text/html", body=PAGE))
    await page.goto("https://www.shop.example/login")
    b, s = bmod.Browser.__new__(bmod.Browser), bmod._Session(None, page)

    async def act(key, body, **_):
        return await body(s)

    b._act = act
    out = {}
    await b._snapshot(page)
    refs = {name: int(await page.get_attribute(sel, "data-ai-ref")) for name, sel in {
        "user": "[name=email]", "pw": "[name=pw]", "in": "text='Sign in'", "pay": "text='Sign in & pay'",
        "other": "text='Continue'"}.items()}
    out["typed by the agent"] = await b.type("k", refs["pw"], "x", False)
    out["before"] = await b.click("k", refs["in"])
    await b.fill_card("k", {"username": refs["user"], "password": refs["pw"]}, LOGIN,
                      lambda url: wallet.allowed_on("login", LOGIN, url), True)
    out["pay"] = await b.click("k", refs["pay"])
    out["other"] = await b.click("k", refs["other"])
    s.login_on = "elsewhere.example"
    out["elsewhere"] = await b.click("k", refs["in"])
    s.login_on = "shop.example"
    out["after"] = await b.click("k", refs["in"])
    out["title"] = await page.title()
    await chromium.close()
    return out


def test_only_the_sign_in_button_of_the_filled_form_is_pressed():
    playwright = pytest.importorskip("playwright.async_api")

    async def go():
        async with playwright.async_playwright() as pw:
            try:
                await (await pw.chromium.launch()).close()
            except Exception as e:  # noqa: BLE001 - no browser on this machine
                pytest.skip(f"no Chromium here ({type(e).__name__})")
            return await _steps(pw)

    out = asyncio.run(go())
    assert "ask_person_for_login" in out["typed by the agent"]
    for name in ("before", "pay", "other", "elsewhere"):
        assert out[name].startswith("NOT CLICKED"), name
    assert out["after"].startswith("Clicked") and out["title"] == "signed in"
    assert "dummy-pw" not in str(out) and "ravi@" not in str(out)
