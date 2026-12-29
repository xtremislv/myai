"""Which site a page belongs to: the domain someone registered, e.g. www.amazon.in -> amazon.in and
pay.irctc.co.in -> irctc.co.in, but good.github.io and evil.github.io are two sites (audit 2026-12-29: taking the last
two labels treated every customer of a shared host as one site, so a saved login could be typed on another's page).

The rules are Mozilla's Public Suffix List (publicsuffix.org, MPL 2.0), kept beside this file as data; its private
section holds the shared hosts. To update it, download the file again.
"""
from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

LIST = Path(__file__).with_name("public_suffix_list.dat")


@lru_cache(maxsize=1)
def _rules() -> frozenset[str]:
    rules = set()
    for line in LIST.read_text(encoding="utf-8").splitlines():
        rule = line.strip()
        if not rule or rule.startswith("//"):
            continue
        rules.add(rule)
        if not rule.isascii():  # browsers report the xn-- form
            mark = "!" if rule.startswith("!") else ""
            try:
                rules.add(mark + ".".join(p if p == "*" else p.encode("idna").decode()
                                          for p in rule.removeprefix("!").split(".")))
            except UnicodeError:
                pass
    return frozenset(rules)


def _suffix_labels(labels: list[str]) -> int:
    """How many of the last labels are the public suffix (the longest rule wins, an exception beats it)."""
    rules, best = _rules(), 1
    for n in range(1, len(labels) + 1):
        tail = labels[-n:]
        if "!" + ".".join(tail) in rules:
            return n - 1
        if ".".join(tail) in rules or ".".join(["*", *tail[1:]]) in rules:
            best = n
    return best


@lru_cache(maxsize=4096)
def _registered(host: str) -> str:
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = host.split(".")
    return ".".join(labels[-(_suffix_labels(labels) + 1):])


def site_of(url_or_host: str) -> str:
    host = (urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host) or ""
    return _registered(host.lower().strip("."))
