"""Shared URL, story and date identities. Preserve the original values separately."""

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import unquote_plus, urlsplit, urlunsplit

TRACKERS = frozenset(("fbclid", "gclid", "msclkid", "mc_cid", "mc_eid"))
PRESS = re.compile(r"^/main/html/rd/p/(\d+)\.(\d+)\.html$")


def clean_url(raw: str) -> str:
    """Public HTTP identity. Keep case, object IDs, parameter order & signatures."""
    if not isinstance(raw, str) or not raw or re.search(r"[\x00-\x20\x7f\\]", raw):
        return ""
    try:
        u = urlsplit(raw)
        if (
            u.scheme not in {"http", "https"}
            or not u.hostname
            or u.username is not None
            or u.password is not None
        ):
            return ""
        host = u.hostname.encode("idna").decode("ascii").lower()
        if not re.fullmatch(r"[a-z0-9.-]+", host):
            return ""
        if u.port is not None and u.port != (443 if u.scheme == "https" else 80):
            return ""
    except (ValueError, UnicodeError):
        return ""

    def keep(part):
        key = unquote_plus(part.partition("=")[0]).lower()
        return not key.startswith("utm_") and key not in TRACKERS

    query = "&".join(p for p in u.query.split("&") if keep(p))
    return urlunsplit((u.scheme, host, u.path or "/", query, ""))


def domain(url: str) -> str:
    return (urlsplit(clean_url(url)).hostname or "").removeprefix("www.")


def story_key(raw: str) -> str:
    url = clean_url(raw)
    u = urlsplit(url)
    # The publisher lists .com releases in its .jp news sitemap. Only these IDs
    # are aliases. Do not merge other domains or other paths on the two sites.
    if u.hostname in {"prtimes.jp", "prtimes.com"} and PRESS.fullmatch(u.path) and not u.query:
        return "prtimes:" + u.path.split("/")[-1][:-5]
    return url


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def instant(value: str) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()
