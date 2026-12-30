"""Offline, bounded metadata extraction from untrusted HTML news pages."""

from __future__ import annotations

import json
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urljoin, urlsplit

MAX_PAYLOAD = 2 * 1024 * 1024
MAX_IMAGES = 20
STORY_TYPES = {"newsarticle", "article", "blogposting", "product"}
IMAGE_KEYS = ("og:image", "og:image:url", "og:image:secure_url")
TRACKING_KEYS = {"ref", "referrer", "fbclid", "gclid", "mc_cid", "mc_eid"}
BAD_IMAGE_WIDGET = re.compile(
    r"(?:^|[\s_-])(?:nav|navigation|menu|sidebar|related|recommendations?|"
    r"recommended|widget|share|social|comments?|avatar|icon|logo)(?:$|[\s_-])",
    re.I,
)


def _text(value: object, limit: int | None = None) -> str:
    """Return decoded, single-line text without script content or markup."""
    if isinstance(value, list):
        value = next((item for item in value if isinstance(item, (str, int, float))), "")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    text = unescape(str(value))
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?(?:</\1\s*>|$)", " ", text)
    text = re.sub(r"(?s)<[^>]*>", " ", text)
    text = "".join(" " if ord(char) < 32 or ord(char) == 127 else char for char in text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] if limit else text


def _first_text(node: dict, keys: tuple[str, ...], limit: int | None = None) -> str:
    for key in keys:
        value = node.get(key)
        values = value if isinstance(value, list) else [value]
        for item in values:
            result = _text(item, limit)
            if result:
                return result
    return ""


def _dedup(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _names(value: object) -> list[str]:
    if isinstance(value, list):
        return _dedup([name for item in value for name in _names(item)])
    if isinstance(value, dict):
        name = _text(value.get("name"))
        if not name:
            name = " ".join(
                part
                for part in (_text(value.get("givenName")), _text(value.get("familyName")))
                if part
            )
        return [name] if name else []
    name = _text(value)
    return [name] if name else []


def _url(value: object, base: str | None = None, keep_fragment: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    raw = unescape(value).strip()
    if not raw or re.search(r"[\s<>\"]", raw):
        return ""
    try:
        absolute = urljoin(base, raw) if base else raw
        parts = urlsplit(absolute)
        if (
            parts.scheme.lower() not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            return ""
        parts.port  # Validate an out-of-range or malformed port.
    except (ValueError, UnicodeError):
        return ""
    return parts.geturl() if keep_fragment else parts._replace(fragment="").geturl()


def _same_host(first: str, second: str) -> bool:
    a, b = urlsplit(first), urlsplit(second)
    return a.hostname == b.hostname and a.port == b.port


def _matches_target(value: object, base: str, targets: set[str]) -> bool:
    candidate = _url(value, base)
    if not candidate:
        return False
    if candidate in targets:
        return True
    current = urlsplit(candidate)

    def meaningful_query(query: str) -> list[tuple[str, str]]:
        return sorted(
            (key, item)
            for key, item in parse_qsl(query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in TRACKING_KEYS
        )

    for target in targets:
        expected = urlsplit(target)
        if (
            current.hostname == expected.hostname
            and current.port == expected.port
            and current.path == expected.path
            and meaningful_query(current.query) == meaningful_query(expected.query)
        ):
            return True
    return False


def _published_at(raw: str) -> str | None:
    if not raw:
        return None
    value = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            moment = parsedate_to_datetime(value)
        if moment.tzinfo is None or moment.utcoffset() is None:
            return None
        return moment.isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def _decode(payload: bytes) -> str:
    if payload.startswith(b"\xef\xbb\xbf"):
        return payload.decode("utf-8-sig")
    if payload.startswith((b"\xff\xfe", b"\xfe\xff")):
        return payload.decode("utf-16")
    match = re.search(
        rb"(?:charset|encoding)\s*=\s*[\"']?\s*([a-zA-Z0-9._:-]+)",
        payload[:16384],
        re.I,
    )
    encodings = [match.group(1).decode("ascii", "ignore")] if match else []
    encodings += ["utf-8", "cp1252"]
    for encoding in encodings:
        try:
            return payload.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return payload.decode("utf-8", "replace")


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.metas: list[tuple[str, str]] = []
        self.links: list[tuple[str, str]] = []
        self.images: list[dict] = []
        self.json_scripts: list[str] = []
        self.title_parts: list[str] = []
        self.h1 = ""
        self.has_article = False
        self.has_main = False
        self.article_count = 0
        self.stack: list[tuple[str, bool, int | None]] = []
        self.title_depth = 0
        self.h1_parts: list[str] | None = None
        self.script_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = {key.lower(): value or "" for key, value in attrs}
        if tag == "meta":
            key = attributes.get("property") or attributes.get("name") or attributes.get("itemprop")
            if key:
                self.metas.append((key.strip().lower(), attributes.get("content", "")))
            return
        if tag == "link":
            self.links.append((attributes.get("rel", ""), attributes.get("href", "")))
            return
        if tag == "title":
            self.title_depth += 1
        if tag == "h1" and not self.h1 and self.h1_parts is None:
            self.h1_parts = []
        if tag == "script":
            script_type = attributes.get("type", "").split(";", 1)[0].strip().lower()
            self.script_parts = [] if script_type.endswith("ld+json") else None

        ignored = any(ignored for _, ignored, _ in self.stack)
        widget = bool(
            BAD_IMAGE_WIDGET.search(attributes.get("id", "") + " " + attributes.get("class", ""))
        )
        ignored = ignored or widget or tag in {"nav", "aside", "footer", "form", "button"}
        article_id = next((aid for name, _, aid in reversed(self.stack) if name == "article"), None)
        if tag == "article":
            self.has_article = True
            self.article_count += 1
            article_id = self.article_count
        if tag == "main":
            self.has_main = True
        if tag == "img" and not ignored:
            candidates = [
                attributes.get(key, "")
                for key in (
                    "data-src",
                    "data-original",
                    "data-lazy-src",
                    "src",
                    "srcset",
                    "data-srcset",
                )
            ]
            srcset = attributes.get("srcset") or attributes.get("data-srcset") or ""
            first = srcset.split(",", 1)[0].strip().split(" ", 1)[0]
            candidates.extend([first, attributes.get("data-src", "")])
            self.images.append(
                {
                    "urls": [value for value in candidates if value],
                    "alt": _text(attributes.get("alt", "")),
                    "article_id": article_id,
                    "main": any(name == "main" for name, _, _ in self.stack),
                }
            )
        if tag not in {"img", "br", "hr", "input", "source", "wbr", "meta", "link"}:
            self.stack.append((tag, ignored, article_id))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self.title_depth = max(0, self.title_depth - 1)
        if tag == "h1" and self.h1_parts is not None:
            self.h1 = _text(" ".join(self.h1_parts))
            self.h1_parts = None
        if tag == "script" and self.script_parts is not None:
            self.json_scripts.append("".join(self.script_parts))
            self.script_parts = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self.script_parts is not None:
            self.script_parts.append(data)
        elif self.title_depth:
            self.title_parts.append(data)
        elif self.h1_parts is not None:
            self.h1_parts.append(data)


def _types(node: dict) -> set[str]:
    value = node.get("@type", [])
    values = value if isinstance(value, list) else [value]
    return {
        str(item).rsplit("/", 1)[-1].rsplit("#", 1)[-1].rsplit(":", 1)[-1].lower()
        for item in values
        if isinstance(item, str)
    }


def _candidates(value: object, main: bool = False):
    if isinstance(value, list):
        for item in value:
            yield from _candidates(item, main)
    elif isinstance(value, dict):
        if _types(value) & STORY_TYPES:
            yield value, main
        graph = value.get("@graph")
        if graph is not None:
            yield from _candidates(graph)
        entity = value.get("mainEntity")
        if entity is not None:
            yield from _candidates(entity, True)


def _select_json_ld(scripts: list[str], base: str, targets: set[str]) -> dict | None:
    candidates: list[tuple[dict, bool]] = []
    seen: set[int] = set()
    for raw in scripts:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            continue
        try:
            for node, main in _candidates(data):
                if id(node) not in seen:
                    seen.add(id(node))
                    candidates.append((node, main))
        except RecursionError:
            pass
    for node, _ in candidates:
        references = [node.get("url"), node.get("mainEntityOfPage")]
        for reference in references:
            values = reference if isinstance(reference, list) else [reference]
            for value in values:
                if isinstance(value, dict):
                    value = value.get("@id") or value.get("url")
                if _matches_target(value, base, targets):
                    return node
    return next((node for node, main in candidates if main), candidates[0][0] if candidates else None)


def _keywords(value: object) -> list[str]:
    if isinstance(value, list):
        return _dedup([tag for item in value for tag in _keywords(item)])
    if isinstance(value, dict):
        value = value.get("name")
    text = _text(value)
    return _dedup([part.strip() for part in text.split(",") if part.strip()]) if text else []


def parse_story(payload: bytes, base_url: str) -> dict:
    """Extract one story without network or file IO; raise ValueError if unusable."""
    if not isinstance(payload, (bytes, bytearray)):
        raise ValueError("payload must be bytes")
    if len(payload) > MAX_PAYLOAD or not payload.strip():
        raise ValueError("payload is empty or exceeds 2 MiB")
    base = _url(base_url)
    if not base:
        raise ValueError("base_url must be an absolute HTTP(S) URL without credentials")

    page = _PageParser()
    try:
        page.feed(_decode(bytes(payload)))
        page.close()
    except (ValueError, AssertionError):
        pass

    def raw_meta(*keys: str) -> str:
        for wanted in keys:
            for key, value in page.metas:
                if key == wanted and value.strip():
                    return value
        return ""

    def meta(*keys: str, limit: int | None = None) -> str:
        return _text(raw_meta(*keys), limit)

    document_url = ""
    for rel, href in page.links:
        if "canonical" not in rel.lower().split():
            continue
        candidate = _url(href, base)
        if candidate and _same_host(candidate, base):
            document_url = candidate
            break
    og_url = _url(raw_meta("og:url"), base)
    document_url = document_url or og_url or _url(raw_meta("twitter:url"), base) or base
    targets = {base, document_url}

    node = _select_json_ld(page.json_scripts, base, targets)
    title = _first_text(node, ("headline", "name"), 400) if node else ""
    title = title or meta("og:title", "twitter:title", limit=400)
    title = title or _text(" ".join(page.title_parts), 400) or _text(page.h1, 400)
    summary = _first_text(node, ("description",), 2000) if node else ""
    summary = summary or meta("og:description", "twitter:description", "description", limit=2000)

    authors = _names(node.get("author")) if node else []
    if not authors:
        author = meta("author", "article:author", "twitter:creator")
        authors = [author] if author and not _url(author) else []
    publishers = _names(node.get("publisher")) if node else []
    publisher = publishers[0] if publishers else meta("og:site_name", "application-name")
    brands = _names(node.get("brand")) if node else []
    brand = brands[0] if brands else ""
    sku = _first_text(node, ("sku",)) if node else ""
    published_raw = _first_text(node, ("datePublished",)) if node else ""
    published_raw = published_raw or meta("article:published_time", "og:published_time")

    tags = _keywords(node.get("keywords")) if node else []
    if not tags:
        tag_values = [value for key, value in page.metas if key == "article:tag"]
        if not tag_values:
            tag_values = [raw_meta("keywords")]
        tags = _dedup([tag for value in tag_values for tag in _keywords(value)])

    images: dict[str, dict] = {}

    def add_image(url: str, alt: str = "", credit: str = "", license_url: str = "") -> None:
        if not url:
            return
        if url in images:
            current = images[url]
            for key, value in (("alt", alt), ("credit", credit), ("license_url", license_url)):
                if value and not current[key]:
                    current[key] = value
        elif len(images) < MAX_IMAGES:
            images[url] = {"url": url, "alt": alt, "credit": credit, "license_url": license_url}

    def object_url(value: object, allow_id: bool = True) -> str:
        if isinstance(value, list):
            return next(
                (candidate for item in value if (candidate := object_url(item, allow_id))), ""
            )
        if isinstance(value, dict):
            fields = ("contentUrl", "url") + (("@id",) if allow_id else ())
            return next(
                (candidate for key in fields if (candidate := object_url(value.get(key), allow_id))),
                "",
            )
        return _url(value, base, keep_fragment=True)

    if node:
        raw_images = node.get("image", [])
        if isinstance(raw_images, dict) and isinstance(raw_images.get("@list"), list):
            raw_images = raw_images["@list"]
        raw_images = raw_images if isinstance(raw_images, list) else [raw_images]
        for image in raw_images:
            url = object_url(image, allow_id=False)
            if not url:
                continue
            if isinstance(image, dict):
                alt = _first_text(image, ("caption", "alternateName", "name"))
                credit_names = (
                    _names(image.get("creditText"))
                    or _names(image.get("creator"))
                    or _names(image.get("copyrightHolder"))
                )
                credit = credit_names[0] if credit_names else ""
                license_value = image.get("license") or image.get("acquireLicensePage")
                license_url = object_url(license_value)
            else:
                alt, credit, license_url = "", "", ""
            add_image(url, alt, credit, license_url)

    last_og = ""
    pending_og_alt = ""
    last_twitter = ""
    pending_twitter_alt = ""
    for key, value in page.metas:
        if key in IMAGE_KEYS:
            url = _url(value, base, keep_fragment=True)
            if url:
                add_image(url, pending_og_alt)
                last_og = url
            pending_og_alt = ""
        elif key == "og:image:alt":
            alt = _text(value)
            if last_og:
                add_image(last_og, alt)
            else:
                pending_og_alt = alt
        elif key in {"twitter:image", "twitter:image:src"}:
            url = _url(value, base, keep_fragment=True)
            if url:
                add_image(url, pending_twitter_alt)
                last_twitter = url
            pending_twitter_alt = ""
        elif key == "twitter:image:alt":
            alt = _text(value)
            if last_twitter:
                add_image(last_twitter, alt)
            else:
                pending_twitter_alt = alt

    article_images = [image for image in page.images if image["article_id"] is not None]
    main_images = [image for image in page.images if image["main"]]
    if article_images:
        main_article_images = [image for image in article_images if image["main"]]
        primary_pool = main_article_images or article_images
        primary_id = primary_pool[0]["article_id"]
        selected_images = [image for image in primary_pool if image["article_id"] == primary_id]
    elif main_images:
        selected_images = main_images
    elif not page.has_article and not page.has_main:
        selected_images = page.images
    else:
        selected_images = []
    for image in selected_images:
        url = next((resolved for raw in image["urls"] if (resolved := _url(raw, base, True))), "")
        add_image(url, image["alt"])

    if not any((title, summary, published_raw, authors, publisher, tags, images, sku, brand)):
        raise ValueError("no usable story metadata")
    return {
        "url": document_url,
        "title": title,
        "summary": summary,
        "published_at": _published_at(published_raw),
        "published_raw": published_raw,
        "authors": authors,
        "publisher": publisher,
        "tags": tags,
        "images": list(images.values())[:MAX_IMAGES],
        "sku": sku,
        "brand": brand,
    }
