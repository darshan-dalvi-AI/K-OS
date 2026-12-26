"""Fetching a URL a user typed, without letting them aim the server inward.

A "save this link" or "follow this feed" box is a server-side request forgery
waiting to happen: the user names the URL, the *server* fetches it, so
``http://169.254.169.254/`` (cloud metadata) or ``http://localhost:8000/``
would be read with the server's network position. Substring checks on the
hostname don't hold — DNS can point a public name at a private address, and a
public URL can redirect to a private one.

So every hop is checked the same way: the hostname is resolved and EVERY
address it resolves to must be public; redirects are followed by hand, at most
a few, each one re-checked; the body is capped. Only http(s).
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 3
TIMEOUT = 10.0
UA = "K-OS/1.0 (+https://app--k-os--bysjfqj4xb8r.code.run)"


class UnsafeURL(ValueError):
    """The URL is malformed, not http(s), or points somewhere private."""


def _resolve_public(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UnsafeURL(f"Couldn't find the site “{host}”.") from exc
    if not infos:
        raise UnsafeURL(f"Couldn't find the site “{host}”.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified
                or (ip.version == 6 and ip.ipv4_mapped and not ip.ipv4_mapped.is_global)):
            raise UnsafeURL("That address points to a private network and can't be fetched.")


def check_url(url: str) -> str:
    """Normalise and validate a user-supplied URL; returns it or raises."""
    url = (url or "").strip()
    if "://" not in url:
        url = "https://" + url
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise UnsafeURL("Enter a full web address, e.g. https://example.com/page")
    if p.username or p.password:
        raise UnsafeURL("Addresses with a username or password aren't allowed.")
    _resolve_public(p.hostname)
    return url


def fetch(url: str, accept: str = "*/*") -> tuple[str, str, bytes]:
    """GET a public URL. Returns (final_url, content_type, body)."""
    current = check_url(url)
    with httpx.Client(follow_redirects=False, timeout=TIMEOUT, trust_env=False,
                      headers={"User-Agent": UA, "Accept": accept}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            with client.stream("GET", current) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    current = check_url(urljoin(current, r.headers["location"]))
                    continue
                if r.status_code != 200:
                    raise UnsafeURL(f"The site answered HTTP {r.status_code}.")
                body = bytearray()
                for chunk in r.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        break
                return current, r.headers.get("content-type", ""), bytes(body[:MAX_BYTES])
    raise UnsafeURL("Too many redirects.")


def html_to_text(html: str) -> tuple[str, str]:
    """(title, readable text) from an HTML page — scripts, styles and
    navigation stripped."""
    import html as h
    import re

    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
    title = h.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:200] if m else ""
    body = re.sub(r"(?is)<(script|style|nav|footer|header|svg|noscript|form)[^>]*>.*?</\1>", " ", html)
    body = re.sub(r"(?i)<(br|/p|/div|/li|/h[1-6]|/tr)[^>]*>", "\n", body)
    body = re.sub(r"(?s)<[^>]+>", " ", body)
    body = h.unescape(body)
    body = re.sub(r"[ \t\r\f\v]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n\n", body).strip()
    return title, body
