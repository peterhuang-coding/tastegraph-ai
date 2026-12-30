"""Separate article pictures from recommendation cards before the page cap."""

import re
from collections import Counter
from urllib.parse import urljoin, urlsplit

from .identity import clean_url, story_key
from .vocabulary import mentions

MODULE = re.compile(
    r"(?:^|[^a-z])(?:related|recommended|recommendations?|more-stories|"
    r"also-read|read-next|newsletter|ad-slot|sidebar|sponsored-links|trending|"
    r"product-recommendations|recirculation)(?:$|[^a-z])",
    re.I,
)
IMAGE_END = re.compile(r"\.(jpg|jpeg|webp|png|avif|gif)$", re.I)


def focus_images(soup, detail, page, canonical):
    """Do not modify the soup: excluded related pages remain discoverable as links."""
    root = soup
    scope = "listing"
    if detail:
        for selector in (
            '[itemprop="articleBody"]',
            "main article",
            "article",
            "main",
            '[role="main"]',
        ):
            options = soup.select(selector)
            if not options:
                continue
            if len(options) > 1:
                options = [tag for tag in options if tag.find("h1")]
            if len(options) == 1 and options[0].find("img"):
                root, scope = options[0], selector
                break
        else:
            scope = "fallback"
    excluded = Counter()
    kept = []
    targets = {story_key(page), story_key(canonical)}
    for image in soup.find_all("img"):
        if root is not soup and not any(p is root for p in image.parents):
            excluded["outside_item"] += 1
            continue
        reason = None
        for p in image.parents:
            if p is root or p is soup:
                break
            if p.name in {"aside", "nav", "footer"} or p.get("role") in {
                "navigation",
                "complementary",
            }:
                reason = "page_furniture"
                break
            label = " ".join([p.get("id", ""), p.get("aria-label", ""), *(p.get("class") or [])])
            if MODULE.search(label):
                reason = "recommendations"
                break
            if detail and p.name == "a" and p.has_attr("href"):
                dest = urljoin(page, p.get("href", ""))
                if (
                    clean_url(dest)
                    and story_key(dest) not in targets
                    and not IMAGE_END.search(urlsplit(dest).path)
                    and (
                        p.select_one("h2,h3,h4")
                        or p.find_parent("article") is not root
                        and p.find_parent("article") is not None
                        and root.name == "article"
                    )
                ):
                    reason = "other_story_card"
                    break
        if reason:
            excluded[reason] += 1
        else:
            kept.append(image)
    return kept, {"scope": scope, "kept_before_asset_filter": len(kept), "excluded": dict(excluded)}


def affinity(title, alt):
    """A high-precision review queue, never a rights or truth decision."""
    a = mentions([("title", title)])
    b = mentions([("alt", re.sub(r"[-_]+", " ", alt or ""))])
    keys = {k for k, (kind, *_) in a.items() if kind in ("person", "sku", "series", "brand")}
    shared = sorted(keys & set(b))
    specific = any(a[t][0] in ("person", "series", "sku") for t in shared)
    return {"shared": shared, "review": "priority" if specific or len(shared) >= 2 else "manual"}
