"""Fetch one public page (or PDF/JSON/text) through the network guard."""
from __future__ import annotations

import io
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from app.browsing.netguard import Blocked, GuardedBackend, check_url, proxy_url

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0 Safari/537.36"
)
MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT = httpx.Timeout(20.0, connect=10.0)


@dataclass(frozen=True)
class Fetched:
    url: str           # after redirects
    status: int
    content_type: str
    body: str          # decoded text (PDFs: their extracted text)

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type or "xml" in self.content_type and "<html" in self.body[:2000].lower()


def _client() -> httpx.Client:
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9"}
    proxy = proxy_url()
    if proxy:
        # The proxy dials; every URL and redirect is checked with check_url before it goes out.
        return httpx.Client(proxy=proxy, timeout=TIMEOUT, follow_redirects=False, trust_env=False, headers=headers)
    transport = httpx.HTTPTransport(retries=1)
    transport._pool._network_backend = GuardedBackend()  # httpx has no public hook for this
    return httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False, trust_env=False, headers=headers)


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:30])


def post_json(url: str, payload: dict, headers: dict[str, str]) -> dict:
    """POST JSON to a public API through the guard (used for search APIs). No redirects."""
    check_url(url)
    with _client() as client:
        resp = client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        return resp.json()


def get_json(url: str, headers: dict[str, str]) -> tuple[int, object]:
    """GET a JSON API that needs a key in its headers: (status, data; None if it isn't JSON). No redirects, so the
    key never reaches another host."""
    check_url(url)
    with _client() as client:
        resp = client.get(url, headers=headers)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


def post_form(url: str, form: dict[str, str], headers: dict[str, str], auth: tuple[str, str] | None = None) -> dict:
    """POST a form to a public API through the guard (OAuth token endpoints). No redirects."""
    check_url(url)
    with _client() as client:
        resp = client.post(url, data=form, headers=headers, auth=auth)
        resp.raise_for_status()
        return resp.json()


def fetch(url: str, headers: dict[str, str] | None = None) -> Fetched:
    """GET a URL, following up to MAX_REDIRECTS redirects, each re-checked. Raises Blocked
    for addresses agents may not reach and httpx.HTTPError for network failures. headers: extra
    request headers (an API's Accept or Authorization)."""
    current = check_url(url)
    with _client() as client:
        for _ in range(MAX_REDIRECTS + 1):
            with client.stream("GET", current, headers=headers) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    current = check_url(urljoin(current, resp.headers["location"]))
                    continue
                data = bytearray()
                for chunk in resp.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        break
                ctype = resp.headers.get("content-type", "").lower()
                if "pdf" in ctype or current.lower().endswith(".pdf"):
                    body = _pdf_text(bytes(data))
                else:
                    body = bytes(data).decode(resp.encoding or "utf-8", errors="replace")
                return Fetched(str(resp.url), resp.status_code, ctype, body)
    raise Blocked("too many redirects")
