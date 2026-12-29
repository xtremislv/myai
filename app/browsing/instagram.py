"""Public reels of Instagram business/creator accounts, through Meta's official Business Discovery API.

Instagram's website sends this server to a login page, and we don't work around that. The API gives, for any professional
account (never a personal or age-gated one), each post's caption, date, link and, for reels, its view count. It is
asked as the company's own professional account: INSTAGRAM_TOKEN and INSTAGRAM_USER_ID in .env (docs/SERVER_SETUP.md).
The video itself isn't read. The token goes in a header, never in a URL.
https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/business_discovery
"""
from __future__ import annotations

import re
from urllib.parse import urlencode

from app.browsing.fetch import get_json
from app.config import get_settings

GRAPH = "https://graph.facebook.com"
PAGE = 50
SMALL_PAGE = 10  # Meta answers "reduce the amount of data" for some accounts
FIELDS = "id,caption,media_type,media_product_type,permalink,timestamp,view_count"
_USERNAME = re.compile(r"[a-z0-9._]{1,30}")
_LIMITS = {4, 17, 32, 613, 80002}  # Meta's "too many calls" codes


class InstagramError(RuntimeError):
    """Safe to show people (never holds the token). `account`: only this account is the problem."""

    def __init__(self, text: str, *, account: bool = False) -> None:
        super().__init__(text)
        self.account = account


def username(ref: str) -> str:
    """'@Name', a profile link or a plain name -> 'name'; "" if it can't be one."""
    text = re.sub(r"^(https?://)?(www\.)?instagram\.com/", "", str(ref or "").strip().lower())
    name = re.split(r"[/?#]", text.lstrip("@"))[0]
    return name if _USERNAME.fullmatch(name) else ""


def not_ready() -> str:
    """Why Instagram can't be read, or ""."""
    s = get_settings()
    if not s.instagram_token.strip() or not s.instagram_user_id.strip():
        return "Instagram isn't connected yet (INSTAGRAM_TOKEN and INSTAGRAM_USER_ID on the server)"
    return ""


def _error(status: int, data, name: str) -> InstagramError:
    err = data.get("error") if isinstance(data, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    if status == 429 or code in _LIMITS:
        return InstagramError("Instagram is limiting requests; trying again later")
    if code == 190 or status == 401:
        return InstagramError("Instagram refused the server's access token (expired?): the admin must renew INSTAGRAM_TOKEN")
    if code == 10 or (isinstance(code, int) and 200 <= code < 300):
        return InstagramError("the Instagram access token lacks a permission (instagram_basic, instagram_manage_insights, "
                              "pages_read_engagement)")
    if code in (110, 100, 24):
        return InstagramError(f"@{name} wasn't found on Instagram, or isn't a business or creator account", account=True)
    return InstagramError(f"Instagram answered {status} for @{name}", account=True)


def media_page(name: str, after: str = "") -> tuple[list[dict], str]:
    """(one page of an account's posts, newest first; the cursor of the next page or "")."""
    if (why := not_ready()):
        raise InstagramError(why)
    if not _USERNAME.fullmatch(name) or not re.fullmatch(r"[\w=-]*", after):
        raise InstagramError(f"'{name[:40]}' isn't an Instagram username", account=True)
    s = get_settings()
    for size in (PAGE, SMALL_PAGE):
        cursor = f".after({after})" if after else ""
        fields = f"business_discovery.username({name}){{media{cursor}.limit({size}){{{FIELDS}}}}}"
        status, data = get_json(f"{GRAPH}/{s.instagram_api_version}/{s.instagram_user_id.strip()}?{urlencode({'fields': fields})}",
                                {"Authorization": f"Bearer {s.instagram_token.strip()}"})
        code = ((data.get("error") or {}).get("code") if isinstance(data, dict) else None)
        if code != 1:
            break
    found = data.get("business_discovery") if status == 200 and isinstance(data, dict) else None
    if not isinstance(found, dict):
        raise _error(status, data, name)
    media = found.get("media") or {}
    return list(media.get("data") or []), str(((media.get("paging") or {}).get("cursors") or {}).get("after") or "")


def shortcode(permalink: str) -> str:
    m = re.search(r"instagram\.com/(?:[\w.]+/)?(?:reel|reels|p|tv)/([\w-]{5,13})/?", permalink or "")
    return m.group(1) if m else ""
