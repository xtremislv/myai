"""The team's Gadget Rating catalogue (https://gadget-rating.netlify.app, key: ``GADGET_RATING_API_KEY`` in .env).

A separate service of the company's where the team saves gadgets and scores them 0-10 on six criteria. Its API
(/api/v1/openapi.json) is read-only: gadgets are added and rated on the website. The key goes in a header, never in
the URL, and never to another host (fetch.get_json follows no redirects). Not cached: scores change as people rate.
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.browsing.fetch import get_json
from app.config import get_settings

SORTS = ("new", "overall", "updated")
STATUSES = ("all", "rated", "unrated")
CRITERIA = {"aesthetics": "aesthetics", "visuals": "visuals", "value_for_money": "value for money",
            "tam": "audience appeal (TAM)", "talking_points": "talking points", "freshness": "freshness"}
PAGE = 200       # the API's own maximum
MAX_PAGES = 10   # when filtering here, which needs every gadget
MAX_SHOWN = 50
_TRACKING = re.compile(r"^(utm_.*|gad_.*|gclid|gbraid|wbraid|fbclid|igshid|campaignid|adgroupid|keyword|device)$", re.I)


class GadgetRatingError(RuntimeError):
    """Safe to show the model and the person (never holds the key)."""


def _get(path: str, key: str, **params) -> dict:
    query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
    url = f"{get_settings().gadget_rating_url.rstrip('/')}/api/v1{path}" + (f"?{query}" if query else "")
    status, data = get_json(url, {"Authorization": f"Bearer {key}"})
    if status == 200 and isinstance(data, dict):
        return data
    if status in (401, 403):
        raise GadgetRatingError("Gadget Rating refused the server's API key (GADGET_RATING_API_KEY): the admin must renew it")
    if status == 404 and path != "/gadgets":
        raise GadgetRatingError("no gadget with that id: search by name to get its id")
    if status == 429:
        raise GadgetRatingError("Gadget Rating is limiting requests: try again in a minute")
    raise GadgetRatingError(f"Gadget Rating answered {status}")


def _rated(g: dict) -> bool:
    return bool((g.get("scores") or {}).get("rating_count"))


def find(key: str, query: str = "", sort: str = "new", status: str = "all", days: int = 0, limit: int = 20,
         offset: int = 0) -> tuple[list[dict], int]:
    """(gadgets, how many match in all)."""
    limit, offset = max(1, min(limit, MAX_SHOWN)), max(0, offset)
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat() if days > 0 else ""
    params = {"q": query[:100], "sort": sort, "since": since}
    if status == "all":
        page = _get("/gadgets", key, limit=limit, offset=offset, **params)
        return page.get("gadgets") or [], int(page.get("total") or 0)
    found: list[dict] = []
    for n in range(MAX_PAGES):
        page = _get("/gadgets", key, limit=PAGE, offset=n * PAGE, **params)
        found += page.get("gadgets") or []
        if (n + 1) * PAGE >= int(page.get("total") or 0):
            break
    found = [g for g in found if _rated(g) == (status == "rated")]
    return found[offset:offset + limit], len(found)


def get(key: str, gadget_id: str) -> dict:
    try:
        gid = str(uuid.UUID(gadget_id.strip()))
    except ValueError:
        raise GadgetRatingError("gadget_id must be an id from this tool's list; to search by name use query") from None
    return _get(f"/gadgets/{gid}", key)


def _clean(text, most: int = 0) -> str:
    text = " ".join(str(text or "").replace("\u200b", "").split())
    return text[:most].rstrip() + "..." if most and len(text) > most else text


def _link(url) -> str:
    """The product link without ad-tracking parameters."""
    try:
        parts = urlsplit(str(url or ""))
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)])
    except ValueError:
        return ""
    return urlunsplit(parts._replace(query=query)) if parts.scheme in ("http", "https") else ""


def _num(value) -> str:
    return "-" if value is None else f"{value:g}"


def _line(scores: dict) -> str:
    return ", ".join(f"{label} {_num(scores.get(name))}" for name, label in CRITERIA.items())


def _facts(g: dict) -> str:
    return " | ".join(x for x in (
        _clean(g.get("brand")), _clean(g.get("category")), _clean(g.get("price")),
        f"added {str(g.get('created_at') or '')[:10]}" + (f" by {_clean(g['added_by'])}" if g.get("added_by") else ""),
    ) if x)


def render(found: list[dict], total: int, offset: int = 0) -> str:
    if not found:
        return "No gadgets match in the team's Gadget Rating catalogue." if not total else f"No more: {total} match."
    lines = [f"Gadgets {offset + 1}-{offset + len(found)} of {total} matching (scores out of 10, '-' = not scored):"]
    for i, g in enumerate(found, offset + 1):
        s = g.get("scores") or {}
        lines.append(f"\n{i}. {_clean(g.get('name'), 120)}\n   {_facts(g)}")
        if _rated(g):
            lines.append(f"   OVERALL {_num(s.get('overall'))} from {s['rating_count']} rating(s): {_line(s)}")
            if g.get("ratings"):
                lines.append("   By: " + ", ".join(f"{_clean(r.get('person')) or 'someone'} {_num(r.get('average'))}"
                                                    for r in g["ratings"]))
        else:
            lines.append("   NOT RATED YET")
        lines.append(f"   {_link(g.get('source_url')) or 'no link'}\n   id: {g.get('id')}")
    if offset + len(found) < total:
        lines.append(f"\nMore: call again with offset={offset + len(found)}.")
    return "\n".join(lines)


def render_one(g: dict) -> str:
    s = g.get("scores") or {}
    lines = [_clean(g.get("name")), _facts(g), f"Link: {_link(g.get('source_url')) or 'none'}"]
    if _rated(g):
        lines.append(f"OVERALL {_num(s.get('overall'))}/10 from {s['rating_count']} rating(s): {_line(s)}")
        for r in g.get("ratings") or []:
            note = f" | note: {_clean(r['note'], 1000)}" if r.get("note") else ""
            lines.append(f"- {_clean(r.get('person')) or 'someone'}: average {_num(r.get('average'))} ({_line(r)}){note}")
    else:
        lines.append("NOT RATED YET")
    if g.get("summary"):
        lines.append(f"Summary: {_clean(g['summary'], 1500)}")
    lines += [f"* {_clean(f, 400)}" for f in (g.get("features") or [])[:15]]
    lines += [f"Video: {v['url']} {_clean(v.get('caption'), 150)}".rstrip() for v in (g.get("videos") or [])[:10] if v.get("url")]
    return "\n".join(lines)
