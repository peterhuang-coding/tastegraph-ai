"""Read references only from the source bytes that produced each stored record."""

import re
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from defusedxml.ElementTree import fromstring

from taste_graph_ai.services.source_policy import is_skipped_domain

from .identity import clean_url, domain, story_key


def snapshot(folder, name, expected, length=None):
    if name != expected or not re.fullmatch("[a-f0-9]{64}", name or ""):
        raise ValueError("invalid snapshot identity")
    path = Path(folder) / "snapshots" / name
    if (
        not path.is_file()
        or path.is_symlink()
        or not path.resolve().is_relative_to(Path(folder).resolve())
        or path.stat().st_size > 2 * 1024 * 1024
        or (length is not None and path.stat().st_size != length)
    ):
        raise ValueError("missing or inconsistent snapshot")
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("snapshot checksum mismatch")
    return data


def _links(html, source):
    found = {}
    for a in BeautifulSoup(html, "html.parser").select("a[href]")[:100]:
        url = clean_url(a.get("href"))
        dest = urlsplit(url)
        text = " ".join(a.get_text(" ", strip=True).split())
        if (
            dest.scheme != "https"
            or dest.query
            or domain(url) == domain(source)
            or is_skipped_domain(domain(url))
            or len(url) > 450
            or not 2 <= len(text) <= 110
            or not dest.hostname
            or "." not in dest.hostname
            or re.match(r"^(buy|shop|order|link|click|read more|here)\b", text, re.I)
        ):
            continue
        found.setdefault(url, text)
        if len(found) == 5:
            break
    return [{"label": label, "url": url, "host": domain(url)} for url, label in found.items()]


def feed_links(con, folder):
    """RSS attributions are source leads. Never send an argument here to HTTP."""
    sql = """SELECT o.id,o.url,f.raw_name,f.sha256,f.nbytes FROM fetches f
        JOIN receipts r ON r.fetch=f.id JOIN observations o ON o.id=r.obs
        WHERE o.origin='yanko' AND f.raw_name IS NOT NULL AND f.code=200
        AND o.id IN (SELECT preferred FROM articles WHERE role='media')
        ORDER BY f.at DESC, f.id DESC"""
    result = {}
    active = None
    for obs, url, name, expected, size in con.execute(sql):
        if obs in result:
            continue
        if active != name:
            data = snapshot(folder, name, expected, size)
            by_url = {}
            if data.lstrip().startswith(b"<"):
                root = fromstring(data, forbid_dtd=True)
                for raw in root.findall(".//{*}item")[:1000]:
                    key = story_key((raw.findtext("{*}link", "") or "").strip())
                    if not key:
                        continue
                    body = raw.findtext("{*}encoded", "") or raw.findtext("{*}description", "")
                    # A duplicate item identifier is ambiguous, even in one response.
                    by_url[key] = None if key in by_url else body[:120000]
            active = name
        body = by_url.get(story_key(url))
        result[obs] = _links(body, url) if body else []
    return {k: v for k, v in result.items() if v}
