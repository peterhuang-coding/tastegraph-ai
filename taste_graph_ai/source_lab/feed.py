"""Pure, offline parser for RSS, Atom, and JSON Feed documents."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

from defusedxml.ElementTree import fromstring

MAX_BYTES = 2 * 1024 * 1024
MAX_RECORDS = 150
MAX_IMAGES = 20
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
MEDIA_NS = "http://search.yahoo.com/mrss/"
IMAGE_SUFFIXES = (".avif", ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".svg", ".webp")
BLOCK_TAGS = {"div", "li", "p", "tr"}


def _plain(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _is_media(element: ET.Element) -> bool:
    return element.tag.startswith("{" + MEDIA_NS) if isinstance(element.tag, str) else False


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _local(child.tag) == name.lower()]


def _child(element: ET.Element, name: str) -> ET.Element | None:
    return next(iter(_children(element, name)), None)


def _content_child(item: ET.Element, name: str) -> ET.Element | None:
    return next(
        (child for child in _children(item, name) if name != "content" or not _is_media(child)),
        None,
    )


def _url(value: object, base: str) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or any(char.isspace() for char in value):
        return ""
    try:
        value = urljoin(base, value)
        parts = urlsplit(value)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return ""
        if parts.username is not None or parts.password is not None:
            return ""
        parts.port  # Validate an explicitly supplied port.
        return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, parts.query, ""))
    except ValueError:
        return ""


def _image(
    url: object, base: str, alt: object = "", credit: object = "", license_url: object = ""
) -> dict:
    return {
        "url": _url(url, base),
        "alt": _html(alt, "", False)[0] if isinstance(alt, str) else "",
        "credit": _html(credit, "", False)[0] if isinstance(credit, str) else "",
        "license_url": _url(license_url, base),
    }


def _wants_image(url: str, mime: str = "", medium: str = "") -> bool:
    mime = mime.split(";", 1)[0].strip().lower()
    medium = medium.strip().lower()
    if medium and medium != "image":
        return False
    if mime and not mime.startswith("image/"):
        return False
    if medium == "image" or mime.startswith("image/"):
        return True
    return urlsplit(url).path.lower().endswith(IMAGE_SUFFIXES)


def _add_image(images: list[dict], seen: set[str], candidate: dict) -> None:
    url = candidate["url"]
    if not url or len(images) >= MAX_IMAGES or url in seen:
        return
    seen.add(url)
    images.append(candidate)


class _HTMLText(HTMLParser):
    def __init__(self, base: str, collect_images: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.collect_images = collect_images
        self.parts: list[str] = []
        self.images: list[dict] = []
        self.ignored = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style"}:
            self.ignored += 1
        elif tag == "img" and self.collect_images:
            values = dict(attrs)
            candidate = _image(values.get("src"), self.base, values.get("alt"))
            if candidate["url"]:
                self.images.append(candidate)
        elif tag in {"br", "div", "li", "p", "tr"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style"} and self.ignored:
            self.ignored -= 1
        elif tag in {"div", "li", "p", "tr"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.ignored:
            self.parts.append(data)


def _html(value: str, base: str = "", collect_images: bool = True) -> tuple[str, list[dict]]:
    parser = _HTMLText(base, collect_images)
    try:
        parser.feed(value)
        parser.close()
    except (AssertionError, ValueError):
        return _plain(value), []
    return _plain("".join(parser.parts)), parser.images


def _xml_raw(element: ET.Element) -> str:
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        if _local(node.tag) in {"script", "style"}:
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            if _local(child.tag) in BLOCK_TAGS:
                parts.append(" ")
            walk(child)
            if child.tail:
                parts.append(child.tail)
            if _local(child.tag) in BLOCK_TAGS:
                parts.append(" ")

    walk(element)
    return "".join(parts)


def _xml_text(element: ET.Element | None) -> str:
    return _html(_xml_raw(element))[0] if element is not None else ""


def _date(raw: str) -> str | None:
    if not raw:
        return None
    candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed: datetime | None = datetime.fromisoformat(candidate)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    if re.search(r"-00:?00$", raw):
        return None
    return parsed.isoformat()


def _unique(values: list[str], value: str) -> None:
    if value and value not in values:
        values.append(value)


def _rss_author(raw: str) -> str:
    match = re.search(r"\(([^()]*)\)", raw)
    if match:
        return _plain(match.group(1))
    match = re.match(r"^(.*?)\s*<[^<>]+>$", raw)
    return _plain(match.group(1) if match and match.group(1).strip() else raw)


def _xml_authors(item: ET.Element) -> list[str]:
    authors: list[str] = []
    for element in _children(item, "author") + _children(item, "creator"):
        name = _child(element, "name")
        if name is not None:
            value = _xml_text(name)
        elif len(element):
            value = _xml_text(_child(element, "email"))
        else:
            value = _html(_rss_author(_plain("".join(element.itertext()))), "", False)[0]
        _unique(authors, value)
    return authors


def _story_url(item: ET.Element, bases: dict[ET.Element, str], base: str) -> str:
    fallback = ""
    for link in _children(item, "link"):
        rel = (link.get("rel") or "").strip().lower()
        if rel not in {"", "alternate"}:
            continue
        value = link.get("href")
        if value is None:
            value = _plain("".join(link.itertext()))
        url = _url(value, bases.get(link, base))
        if not url:
            continue
        if rel == "alternate":
            return url
        fallback = fallback or url
    return fallback


def _media_image(element: ET.Element, base: str, thumbnail: bool = False) -> dict | None:
    url = _url(element.get("url") or element.get("href"), base)
    if not url or (
        not thumbnail
        and not _wants_image(url, element.get("type") or "", element.get("medium") or "")
    ):
        return None
    title = _child(element, "title")
    description = _child(element, "description")
    credit = _child(element, "credit")
    license_element = _child(element, "license")
    license_value = ""
    if license_element is not None:
        license_value = (
            license_element.get("url")
            or license_element.get("href")
            or _plain("".join(license_element.itertext()))
        )
    return _image(
        url,
        base,
        element.get("alt") or _xml_text(title) or _xml_text(description),
        _xml_text(credit),
        license_value,
    )


def _xml_item(item: ET.Element, bases: dict[ET.Element, str], feed_title: str) -> dict | None:
    base = bases.get(item, "")
    url = _story_url(item, bases, base)
    if not url:
        return None

    images: list[dict] = []
    seen: set[str] = set()
    summary = ""
    for name in ("description", "summary", "encoded", "content"):
        element = _content_child(item, name)
        if element is None:
            continue
        text, html_images = _html(_xml_raw(element), bases.get(element, base))
        if not summary and text:
            summary = text
        for candidate in html_images:
            _add_image(images, seen, candidate)
        for image_element in element.iter():
            if _local(image_element.tag) != "img":
                continue
            candidate = _image(
                image_element.get("src"), bases.get(image_element, base), image_element.get("alt")
            )
            if candidate["url"]:
                _add_image(images, seen, candidate)

    for element in item.iter():
        name = _local(element.tag)
        if _is_media(element) and name in {"content", "thumbnail"}:
            candidate = _media_image(element, bases.get(element, base), name == "thumbnail")
        elif name == "enclosure":
            candidate = _media_image(element, bases.get(element, base))
        else:
            continue
        if candidate and candidate["url"]:
            _add_image(images, seen, candidate)

    for link in _children(item, "link"):
        if (link.get("rel") or "").lower() != "enclosure":
            continue
        candidate = _image(link.get("href"), bases.get(link, base), link.get("title"), "", "")
        if candidate["url"] and _wants_image(candidate["url"], link.get("type") or ""):
            _add_image(images, seen, candidate)

    date_element = None
    for date_name in ("pubDate", "published", "date"):
        date_element = _child(item, date_name)
        if date_element is not None:
            break
    published_raw = _plain("".join(date_element.itertext())) if date_element is not None else ""
    tags: list[str] = []
    for category in _children(item, "category"):
        term = category.get("term")
        value = _html(term, "", False)[0] if isinstance(term, str) else ""
        _unique(tags, value or _xml_text(category))
    publisher = _xml_text(_child(item, "publisher")) or feed_title
    title = _xml_text(_child(item, "title"))[:400]
    return {
        "url": url,
        "title": title,
        "summary": summary[:2000],
        "published_at": _date(published_raw),
        "published_raw": published_raw,
        "authors": _xml_authors(item),
        "publisher": publisher,
        "tags": tags,
        "images": images,
        "sku": "",
        "brand": "",
    }


def _json_text(value: object) -> str:
    return _html(value)[0] if isinstance(value, str) else ""


def _json_authors(item: dict) -> list[str]:
    raw = item.get("authors")
    if not isinstance(raw, list):
        raw = [item["author"]] if "author" in item else []
    authors: list[str] = []
    for person in raw:
        if isinstance(person, str):
            value = _json_text(person)
        elif isinstance(person, dict):
            value = _json_text(person.get("name") or person.get("email"))
        else:
            value = ""
        _unique(authors, value)
    return authors


def _json_item(item: dict, base: str, feed_title: str) -> dict | None:
    url = ""
    for key in ("url", "external_url"):
        url = _url(item.get(key), base)
        if url:
            break
    if not url:
        return None

    images: list[dict] = []
    seen: set[str] = set()
    summary = ""
    for key in ("summary", "content_text", "content_html"):
        value = item.get(key)
        if not isinstance(value, str):
            continue
        text, candidates = _html(value, base)
        if not summary and text:
            summary = text
        for candidate in candidates:
            _add_image(images, seen, candidate)

    image = item.get("image")
    if isinstance(image, str):
        image = {"url": image}
    if isinstance(image, dict):
        candidate = _image(
            image.get("url"), base, image.get("alt"), image.get("credit"), image.get("license_url")
        )
        if candidate["url"]:
            _add_image(images, seen, candidate)

    attachments = item.get("attachments")
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            candidate = _image(attachment.get("url"), base, attachment.get("title"))
            mime = attachment.get("mime_type") or attachment.get("type") or ""
            if candidate["url"] and _wants_image(
                candidate["url"], mime if isinstance(mime, str) else ""
            ):
                _add_image(images, seen, candidate)

    tags: list[str] = []
    raw_tags = item.get("tags")
    if isinstance(raw_tags, list):
        for tag in raw_tags:
            _unique(tags, _json_text(tag))
    published_raw = _plain(item.get("date_published"))
    return {
        "url": url,
        "title": _json_text(item.get("title"))[:400],
        "summary": summary[:2000],
        "published_at": _date(published_raw),
        "published_raw": published_raw,
        "authors": _json_authors(item),
        "publisher": _json_text(item.get("publisher")) or feed_title,
        "tags": tags,
        "images": images,
        "sku": "",
        "brand": "",
    }


def _reject_dtd(payload: bytes) -> None:
    upper = payload.upper()
    encodings = ("ascii", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
    for marker in ("<!DOCTYPE", "<!ENTITY"):
        for encoding in encodings:
            if marker.encode(encoding) in upper:
                raise ValueError("DTD and entity declarations are not allowed")


def _looks_json(payload: bytes) -> bool:
    for encoding in ("utf-8-sig", "utf-16", "utf-32"):
        try:
            first = payload.decode(encoding).lstrip()[:1]
        except UnicodeError:
            continue
        if first in {"{", "[", "<"}:
            return first in {"{", "["}
    return payload.lstrip().startswith((b"{", b"["))


def parse_feed(payload: bytes, base_url: str) -> list[dict]:
    """Parse at most 150 story leads without fetching or reading external data.

    Invalid document framing raises ValueError. Entries without a valid story
    URL and unsupported media are omitted. All returned URLs are cleaned and
    restricted to HTTP(S); fragments are removed.
    """
    if not isinstance(payload, bytes) or not isinstance(base_url, str):
        raise ValueError("payload must be bytes and base_url must be a string")
    if len(payload) > MAX_BYTES:
        raise ValueError("feed exceeds 2 MiB")
    if not payload:
        raise ValueError("empty feed")

    if _looks_json(payload):
        try:
            document = json.loads(payload)
        except (ValueError, UnicodeError, RecursionError):
            raise ValueError("invalid JSON feed") from None
        if not isinstance(document, dict) or not isinstance(document.get("items"), list):
            raise ValueError("invalid JSON Feed")
        feed_title = _json_text(document.get("title"))
        stories = []
        for item in document["items"]:
            if not isinstance(item, dict):
                continue
            story = _json_item(item, base_url, feed_title)
            if story is not None:
                stories.append(story)
                if len(stories) == MAX_RECORDS:
                    break
        return stories

    _reject_dtd(payload)
    try:
        root = fromstring(payload, forbid_dtd=True)
    except (ET.ParseError, LookupError, UnicodeError, ValueError, RecursionError):
        raise ValueError("invalid XML feed") from None

    root_name = _local(root.tag)
    if root_name == "rss":
        channel = _child(root, "channel")
        if channel is None:
            raise ValueError("RSS feed has no channel")
        entries = _children(channel, "item")
    elif root_name == "feed":
        channel = root
        entries = _children(root, "entry")
    elif root_name == "rdf":
        channel = _child(root, "channel")
        entries = _children(root, "item")
    else:
        raise ValueError("unsupported feed root")

    feed_title = ""
    if channel is not None:
        feed_title = _xml_text(_child(channel, "title")) or _xml_text(_child(channel, "publisher"))
    bases: dict[ET.Element, str] = {}

    def set_bases(element: ET.Element, base: str) -> None:
        inherited = element.get(XML_BASE)
        if inherited:
            inherited = inherited.strip()
        if inherited:
            try:
                base = urljoin(base, inherited)
            except ValueError:
                base = ""
        bases[element] = base
        for child in element:
            set_bases(child, base)

    try:
        set_bases(root, base_url)
    except RecursionError as exc:
        raise ValueError("too many nested feed elements") from exc
    stories = []
    for entry in entries:
        story = _xml_item(entry, bases, feed_title)
        if story is not None:
            stories.append(story)
            if len(stories) == MAX_RECORDS:
                break
    return stories
