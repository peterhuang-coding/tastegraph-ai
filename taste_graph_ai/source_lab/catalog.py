"""Research-only sources. Configuration here never registers production seeds."""

import re
from dataclasses import dataclass
from urllib.parse import quote_plus, urlsplit

from .identity import PRESS, clean_url


@dataclass(frozen=True)
class Source:
    name: str
    adapter: str
    url: str
    role: str
    policy: str
    terms: str = ""


PR_TERMS = "https://prtimes.com/main/html/kiyaku"
CMA_TERMS = "https://openaccess-api.clevelandart.org/"
WD_TERMS = "https://www.wikidata.org/wiki/Wikidata:Data_access"
SOURCES = {
    "pr-news": Source(
        "pr-news",
        "news_map",
        "https://prtimes.jp/sitemap-news.xml",
        "release_index",
        "lead_only",
        PR_TERMS,
    ),
    "nike": Source(
        "nike", "nike_index", "https://about.nike.com/en/newsroom", "brand_index", "lead_only"
    ),
    "yanko": Source("yanko", "feed", "https://www.yankodesign.com/feed/", "media", "lead_only"),
}


def source_for(key: str) -> Source:
    if key in SOURCES:
        return SOURCES[key]
    if key.startswith("cma:"):
        q = key[4:].strip()
        if not q or len(q) > 60:
            raise ValueError("specify an artwork topic of 1–60 characters")
        url = "https://openaccess-api.clevelandart.org/api/artworks/?q=" + quote_plus(q)
        return Source(key, "cma", url + "&cc0=1&has_image=1&limit=20", "collection", "cc0", CMA_TERMS)
    if re.fullmatch(r"wd:Q[1-9][0-9]{0,10}", key):
        url = "https://www.wikidata.org/wiki/Special:EntityData/" + key[3:] + ".json"
        return Source(key, "wikidata", url, "entity", "metadata_only", WD_TERMS)
    if re.fullmatch(r"fast:20[0-9]{2}", key):
        url = "https://www.fastretailing.com/eng/group/news/" + key[5:] + ".html"
        return Source(key, "fast_index", url, "brand_index", "lead_only")
    if key.startswith("https://") and key == clean_url(key):
        u = urlsplit(key)
        if (
            u.hostname == "commons.wikimedia.org"
            and not u.query
            and re.fullmatch(r"/wiki/File:[a-zA-Z0-9_.,()-]{1,180}\.(?:jpe?g|png|webp)", u.path, re.I)
        ):
            return Source(
                "commons-file",
                "commons",
                key,
                "collection",
                "attribution_review",
                "https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia",
            )
        if (
            u.hostname == "about.puma.com"
            and not u.query
            and re.fullmatch(r"/en/newsroom/product-and-brand-news/20[0-9]{2}/[a-z0-9-]+", u.path)
        ):
            return Source(
                "puma-story",
                "story",
                key,
                "brand",
                "editorial_review",
                "https://about.puma.com/en/legal",
            )
        if (
            u.hostname == "www.fastretailing.com"
            and not u.query
            and re.fullmatch(r"/eng/group/news/[0-9]{10}\.html", u.path)
        ):
            return Source("fast-story", "story", key, "brand", "check_terms")
        if u.hostname in {"prtimes.jp", "prtimes.com"} and PRESS.fullmatch(u.path) and not u.query:
            return Source("pr-story", "story", key, "release", "editorial_review", PR_TERMS)
        if (
            u.hostname == "about.nike.com"
            and not u.query
            and re.fullmatch(r"/en/newsroom/releases/[a-zA-Z0-9-]+", u.path)
        ):
            return Source("nike-story", "story", key, "brand", "check_terms")
    raise ValueError(f"No public research adapter for {key[:120]}")
