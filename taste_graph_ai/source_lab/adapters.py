"""Normalize release indexes, publisher feeds, original stories and open catalogs.

Index dates describe publication. An object date, an event and a check timestamp
are deliberately separate, even if two happen to fall on the same day.
"""

import json
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from defusedxml.ElementTree import fromstring

from taste_graph_ai.services.provenance import is_site_asset

from .assets import can_probe
from .catalog import Source, source_for
from .feed import parse_feed
from .identity import clean_url, domain, instant
from .story import parse_story


def squash(text):
    return " ".join(text.split()) if isinstance(text, str) else ""


def news_map(data, source):
    root = fromstring(data, forbid_dtd=True)
    if root.tag.split("}")[-1] != "urlset":
        raise ValueError("not a news sitemap")
    for entry in root.findall("{*}url")[:1000]:
        raw = entry.findtext("{*}loc", "").strip()
        news = entry.find("{*}news")
        if news is None:
            continue
        try:
            if source_for(raw).name != "pr-story":
                continue
        except ValueError:
            continue
        yield dict(
            url=raw,
            title=news.findtext("{*}title"),
            published_raw=news.findtext("{*}publication_date"),
            publisher=news.findtext("{*}publication/{*}name"),
            tags=(news.findtext("{*}keywords", "") or "").split(","),
        )


def nike_index(data, source):
    soup = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    for a in soup.select('a[href^="/en/newsroom/releases/"]')[:40]:
        url = urljoin(source.url, a["href"])
        try:
            source_for(url)
        except ValueError:
            continue
        title = (a.find(["h2", "h3", "h4"]) or a).get_text(" ", strip=True)
        title = re.sub(r"^[A-Z][a-z]+ \d{1,2}, \d{4}\s*", "", title)
        yield dict(url=url, title=title, publisher="NIKE, Inc.")


def fast_index(data, source):
    soup = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    for entry in soup.select("dl.news-list dd")[:250]:
        a = entry.select_one('a[href^="/eng/group/news/"]')
        when = entry.find_previous_sibling("dt")
        stamp = when.select_one("time[datetime]") if when else None
        if not a:
            continue
        url = urljoin(source.url, a["href"])
        try:
            source_for(url)
        except ValueError:
            continue
        yield dict(
            url=url,
            title=a.get_text(" ", strip=True),
            publisher="Fast Retailing",
            published_raw=stamp["datetime"] if stamp else "",
        )


def brand_article(soup, source):
    root = soup.select_one("article")
    if not root:
        raise ValueError("missing article container")
    puma = source.name == "puma-story"
    title = root.select_one(".hero__title" if puma else "h2")
    if not title:
        raise ValueError("missing headline")
    when = root.select_one(".hero__meta") if puma else None
    updated = root.select_one("time[datetime]") if not puma else None
    query, attr = ("a[href]", "href") if puma else ("img[src]", "src")
    photos = []
    for tag in root.select(query):
        url = urljoin(source.url, tag[attr])
        if can_probe(url, source.policy):
            photos.append(dict(url=url, alt=tag.get("alt", "")))
    body = " ".join(
        p.get_text(" ", strip=True)
        for p in root.select("p")
        if not p.get("class") and not p.get("align")
    )
    return [
        dict(
            url=source.url,
            title=title.get_text(" ", strip=True),
            summary=body[:650],
            publisher="PUMA" if puma else "Fast Retailing",
            images=photos,
            published_raw=when.get_text(" ", strip=True) if when else "",
            updated_raw=updated["datetime"] if updated else "",
        )
    ]


def article(data, source):
    soup = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    if source.name in {"puma-story", "fast-story"}:
        return brand_article(soup, source)
    story = parse_story(data, source.url)
    if clean_url(story["url"]) != clean_url(source.url):
        # Even same-host canonical URLs may point at a site homepage.
        story["reported_canonical"] = story["url"]
        story["url"] = source.url
    if source.name == "pr-story":
        root = soup.select_one("article")
        if not root:
            raise ValueError("missing release body")
        # Exclude issuer logos, recommended stories and duplicate social cards.
        images = []
        for figure in root.select("figure"):
            img = figure.select_one("img[src]")
            if not img or not can_probe(img["src"], "editorial_review"):
                continue
            release, company = urlsplit(source.url).path.split("/")[-1].split(".")[:2]
            if not urlsplit(img["src"]).path.startswith(
                f"/release_image/{int(company)}/{int(release)}/"
            ):
                continue
            caption = figure.find("figcaption")
            images.append(
                dict(
                    url=img["src"],
                    alt=img.get("alt", ""),
                    caption=caption.get_text(" ", strip=True) if caption else "",
                )
            )
        story["images"] = images
        body = root.get_text(" ", strip=True)[:3500]
        # Store context for review, not full press copy.
        story["summary"] = body[:650]
        match = re.search(r"品番[：:]\s*([A-Za-z]{1,6}[-]?\d{3,10})\b", body)
        if match:
            story["sku"] = match[1]
    elif source.name == "nike-story":
        story["publisher"] = "NIKE, Inc."
        story["authors"] = [a for a in story["authors"] if not a.startswith("About Nike -")]
        story["images"] = [
            a for a in story["images"] if urlsplit(a["url"]).hostname == "nmp.about.nike.com"
        ]
    return [story]


def commons_record(data, source):
    """Single file, author, license, date. Ambiguous rights get no download URL."""
    soup = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    title = soup.select_one("h1#firstHeading")
    original = soup.select_one(".fullImageLink a[href]")
    if not title or not original:
        raise ValueError("missing Commons file identity")
    filename = urlsplit(source.url).path.split("File:")[-1]
    file_url = clean_url(original["href"])
    if (
        not can_probe(file_url, source.policy)
        or urlsplit(file_url).path.split("/")[-1] != filename
        or title.get_text(strip=True).replace(" ", "_") != "File:" + filename
    ):
        raise ValueError("Commons original differs from file page")

    def value(key):
        label = soup.select_one("#fileinfotpl_" + key)
        cell = label.find_next_sibling("td") if label else None
        return cell.get_text(" ", strip=True) if cell else ""

    credit = value("aut")
    raw_date = value("date")
    images = []
    reason = "check_file_terms"
    templates = soup.select(".licensetpl")
    if len(templates) == 1 and credit and len(credit) < 200:
        short = templates[0].select_one(".licensetpl_short")
        url = templates[0].select_one(".licensetpl_link")
        license_url = url.get_text(strip=True) if url else ""
        m = re.fullmatch(
            r"https://creativecommons.org/licenses/(by|by-sa)/([1-4]\.[05])/?", license_url
        )
        if (
            m
            and short
            and short.get_text(" ", strip=True).upper()
            == "CC " + m.group(1).upper() + " " + m.group(2)
        ):
            reason = short.get_text(" ", strip=True)
            images = [
                dict(
                    url=file_url,
                    credit=credit,
                    license_url=license_url,
                    caption=filename.replace("_", " "),
                )
            ]
    return [
        dict(
            title=filename.rsplit(".", 1)[0].replace("_", " "),
            url=source.url,
            object_date=raw_date,
            authors=[credit] if credit else [],
            publisher="Wikimedia Commons",
            object_id=filename,
            license_label=reason,
            images=images,
        )
    ]


def museum(data, source):
    rows = json.loads(data)["data"]
    if not isinstance(rows, list):
        raise ValueError("unrecognized museum response")
    for item in rows[:50]:
        web = (item.get("images") or {}).get("web") or {}
        if (
            item.get("share_license_status") != "CC0"
            or domain(item.get("url")) != "clevelandart.org"
            or not can_probe(web.get("url"), "cc0")
        ):
            continue
        accession = item.get("accession_number", "")
        if not accession or urlsplit(web["url"]).path.split("/")[1] != accession:
            continue
        yield dict(
            url=item["url"],
            title=item.get("title"),
            object_date=item.get("creation_date"),
            object_id=accession,
            publisher="Cleveland Museum of Art",
            summary=item.get("technique"),
            tags=[item.get("type", "")],
            images=[
                dict(
                    url=web["url"],
                    credit="Cleveland Museum of Art · "
                    + (item.get("creditline") or "")
                    + " · "
                    + accession,
                    license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                )
            ],
        )


def wikidata(data, source):
    entity_id = source.name[3:]
    node = json.loads(data)["entities"][entity_id]
    if node.get("id") != entity_id:
        raise ValueError("wrong entity")
    names = [
        node["labels"][lang]["value"]
        for lang in ("en", "ja", "zh", "zh-hans")
        if lang in node.get("labels", {})
    ]
    relations = []
    for prop in ("P749", "P355", "P127", "P112", "P361"):
        for stmt in node.get("claims", {}).get(prop, []):
            if stmt.get("rank") == "deprecated":
                continue
            target = stmt.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")
            if not target or not re.fullmatch(r"Q[1-9]\d*", target):
                continue

            def dates(p):
                return [
                    s.get("datavalue", {}).get("value", {})
                    for s in stmt.get("qualifiers", {}).get(p, [])
                ]

            relations.append(
                dict(
                    property=prop,
                    target=target,
                    statement=stmt.get("id"),
                    start=dates("P580"),
                    end=dates("P582"),
                    references=len(stmt.get("references", [])),
                )
            )
    return [
        dict(
            url="https://www.wikidata.org/wiki/" + entity_id,
            title=names[0] if names else entity_id,
            object_id=entity_id,
            tags=names,
            publisher="Wikidata",
            relations=relations,
            revision=node.get("lastrevid"),
        )
    ]


def extract(source: Source, data: bytes) -> list[dict]:
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("document exceeds 2 MiB")
    if source.adapter == "feed":
        rows = parse_feed(data, source.url)
    else:
        adapter = {
            "commons": commons_record,
            "cma": museum,
            "story": article,
            "news_map": news_map,
            "nike_index": nike_index,
            "fast_index": fast_index,
            "wikidata": wikidata,
        }[source.adapter]
        rows = adapter(data, source)
    output = []
    for row in rows:
        if not clean_url(row.get("url")) or not squash(row.get("title")):
            continue
        if source.adapter == "feed" and domain(row["url"]) != domain(source.url):
            continue
        raw = squash(row.get("published_raw"))
        published = instant(row.get("published_at") or raw)
        row.update(
            title=squash(row["title"])[:400],
            summary=squash(row.get("summary"))[:650],
            published_raw=raw,
            published_at=published.isoformat() if published else None,
            tags=[squash(t)[:90] for t in row.get("tags", []) if squash(t)][:30],
            authors=[squash(t)[:200] for t in row.get("authors", []) if squash(t)][:16],
            policy=source.policy,
            terms=source.terms,
            role=source.role,
        )
        unique = {}
        for image in row.get("images", []):
            key = clean_url(image.get("url"))
            if key and not is_site_asset(key, image.get("alt") or ""):
                unique.setdefault(key, image)
        row["images"] = list(unique.values())[:20]
        output.append(row)
    return output
