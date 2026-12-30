"""Bounded research ingestion, never a publication or daily-crawler entry point."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from .adapters import extract
from .assets import (
    COMMONS,
    FEED_MEDIA,
    MAX_BYTES,
    OPEN,
    can_probe,
    feed_media_matches,
    inspect_response,
    save_original,
)
from .catalog import source_for
from .identity import digest, instant, story_key, utcnow
from .leads import prioritize, to_read
from .store import observe, register_check, register_fetch
from .transport import Reader, Response, Unavailable

TYPES = {
    "commons": {"text/html"},
    "news_map": {"text/xml", "application/xml"},
    "feed": {
        "text/xml",
        "application/xml",
        "application/rss+xml",
        "application/atom+xml",
        "application/feed+json",
        "application/json",
    },
    "story": {"text/html"},
    "nike_index": {"text/html"},
    "fast_index": {"text/html"},
    "cma": {"application/json"},
    "wikidata": {"application/json"},
}


def ingest_response(con, folder, source, raw: Response):
    """An immutable parse receipt and an exact local replay snapshot."""
    if raw.url != source.url or raw.code != 200 or raw.mime not in TYPES[source.adapter]:
        raise Unavailable(f"unexpected response for {source.name}: {raw.code} {raw.mime}")
    rows = extract(source, raw.data)
    # A 200 challenge or a broken layout must not masquerade as a healthy story.
    if not rows and source.adapter not in {"news_map", "feed", "cma"}:
        raise Unavailable("unrecognized or empty document")
    snapshots = Path(folder) / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    name = sha256(raw.data).hexdigest()
    target = snapshots / name
    if not target.exists():
        with target.open("xb") as f:
            f.write(raw.data)
    if target.is_symlink() or sha256(target.read_bytes()).hexdigest() != name:
        raise Unavailable("snapshot integrity failure")
    # The bytes may be shared, but the two observations must remain distinct.
    with con:
        fid = register_fetch(
            con,
            url=raw.url,
            at=raw.at,
            code=200,
            data=raw.data,
            etag=raw.etag,
            modified=raw.modified,
            raw_name=name,
        )
        for row in rows:
            observe(con, source.name, raw.at, row, fid)
    return {
        "source": source.name,
        "url": raw.url,
        "at": raw.at,
        "status": "parsed" if rows else "empty",
        "items": len(rows),
        "image_urls": sum(len(d["images"]) for d in rows),
        "sha256": name,
    }


def _prior(con, url, refresh):
    record = con.execute(
        """SELECT code,at,error FROM fetches WHERE url=?
                            ORDER BY at DESC LIMIT 1""",
        (url,),
    ).fetchone()
    if not record:
        return {}, None
    code, when, error = record
    if code not in (200, 304) or error:
        return {}, "held_after_error"
    if not refresh:
        return {}, "cached"
    if datetime.now(timezone.utc) - instant(when) < timedelta(hours=6):
        return {}, "cooldown"
    old = con.execute(
        "SELECT etag,modified FROM fetches WHERE url=? AND code=200 ORDER BY at DESC LIMIT 1", (url,)
    ).fetchone()
    if not old:
        return {}, "missing_prior"
    return {"If-None-Match": old[0], "If-Modified-Since": old[1]}, None


def probe(con, folder, reader, limit, policies=("cc0",), article=None, review_copies=False):
    if not 0 <= limit <= 10:
        raise ValueError("image probes limited to 0–10")
    results, families = [], set()
    doc = digest(story_key(article)) if article else None
    rows = con.execute(
        """SELECT a.url,a.family,a.policy,o.url,o.origin
        FROM assets a JOIN observations o ON o.id=a.obs
        WHERE (? IS NULL OR o.doc=?) AND NOT EXISTS (
             SELECT 1 FROM assets b JOIN checks c ON b.url=c.url WHERE b.family=a.family)
        AND (a.policy!='lead_only' OR (o.id=(
            SELECT x.id FROM observations x WHERE x.doc=o.doc AND x.origin='yanko'
            ORDER BY x.last_seen DESC,x.id LIMIT 1)
            AND EXISTS (SELECT 1 FROM receipts r JOIN fetches f ON r.fetch=f.id
                WHERE r.obs=o.id AND f.code=200 AND f.url=?)))
        ORDER BY o.last_seen DESC,a.rowid""",
        (doc, doc, source_for("yanko").url),
    )
    for url, family, policy, owner, origin in rows:
        if len(results) >= limit or reader.budget <= 0:
            break
        eligible = (
            article and origin == "yanko" and feed_media_matches(owner, url)
            if policy == "lead_only"
            else can_probe(url, policy)
        )
        if (
            family in families
            or policy not in policies
            or not eligible
            or urlsplit(url).hostname not in reader.hosts
            or urlsplit(url).hostname in reader.blocked
            or reader.budget < (1 if urlsplit(url).hostname in reader.robot else 2)
        ):
            continue
        families.add(family)
        result = {"url": url, "policy": policy}
        at = utcnow()
        try:
            reply = reader.get(url, limit=MAX_BYTES)
            at = reply.at
            if reply.code != 200:
                raise Unavailable(f"image HTTP {reply.code}")
            info = inspect_response(reply.data, reply.mime)
            path = None
            if policy in {"cc0", "attribution_review"}:
                path = save_original(Path(folder) / "originals", info, reply.data)
            elif review_copies and doc and policy in {"lead_only", "editorial_review", "check_terms"}:
                path = save_original(Path(folder) / "private-review", info, reply.data)
                result["review_only"] = True
            register_check(con, url, at, info, path=path)
            result.update(status="verified", stored=path is not None, **info)
        except Exception as exc:
            message = f"{type(exc).__name__} {str(exc)[:200]}"
            register_check(con, url, at, error=message)
            result.update(status="error", error=message)
        con.commit()
        results.append(result)
    return results


def collect(
    con,
    folder,
    keys,
    *,
    budget=16,
    images=0,
    press_images=0,
    commons_images=0,
    refresh=False,
    reader=None,
    follow=0,
    media_for=None,
    feed_images=0,
    review_copies=False,
):
    if review_copies and not (media_for and (feed_images or press_images)):
        raise ValueError(
            "private review requires one --media-for article and a bounded feed or press image count"
        )
    if media_for is not None and not story_key(media_for):
        raise ValueError("provide a valid article URL")
    if feed_images and not media_for:
        raise ValueError("feed images need an explicit --media-for article")
    limits = [images, press_images, commons_images, feed_images]
    if min(limits) < 0 or sum(limits) > 10:
        raise ValueError("combined image verification budget 0–10")
    sources = [source_for(k) for k in dict.fromkeys(keys)]
    hosts = {urlsplit(s.url).hostname for s in sources} | {OPEN}
    if not 0 <= follow <= 4:
        raise ValueError("follow 0–4 original stories")
    if follow:
        hosts.update({"prtimes.com", "prtimes.jp", "about.nike.com", "www.fastretailing.com"})
    if feed_images:
        hosts.add(FEED_MEDIA)
    if commons_images:
        hosts.add(COMMONS)
    if press_images:
        hosts.update({"about.puma.com", "www.fastretailing.com"})
    reader = reader or Reader(hosts, budget=budget)
    report = {"sources": [], "images": [], "requests": reader.log}

    def read_one(source):
        url = source.url
        validators, skip = _prior(con, url, refresh)
        if skip or reader.budget < (1 if urlsplit(url).hostname in reader.robot else 2):
            report["sources"].append({"url": url, "status": skip or "budget_deferred"})
            return
        raw = None
        at = utcnow()
        try:
            raw = reader.get(url, validators=validators)
            if raw.code == 304 and any(validators.values()):
                register_fetch(con, url=url, at=raw.at, code=304)
                report["sources"].append({"url": url, "status": "not_modified"})
            else:
                report["sources"].append(ingest_response(con, folder, source, raw))
        except Exception as exc:
            con.rollback()
            message = f"{type(exc).__name__} {str(exc)[:180]}"
            register_fetch(
                con, url=url, at=raw.at if raw else at, code=raw.code if raw else None, error=message
            )
            report["sources"].append({"url": url, "status": "error", "reason": message})
        con.commit()

    for source in sources:
        read_one(source)
    if follow:
        # Only indices that succeeded in this request or have an intact cached
        # receipt may seed the bounded second pass. No linked media crawling.
        eligible = {
            s.name
            for s, r in zip(sources, report["sources"])
            if s.role in ("release_index", "brand_index")
            and r["status"] in ("parsed", "cached", "cooldown", "not_modified")
        }
        leads = prioritize(con, origins=eligible, limit=100)
        detail = to_read(leads, follow)
        report["follow"] = {"counts": leads["counts"], "selected": detail}
        for url in detail:
            read_one(source_for(url))
    if images:
        report["images"] = probe(con, folder, reader, images, article=media_for)
    if press_images:
        report["images"].extend(
            probe(
                con,
                folder,
                reader,
                press_images,
                ("editorial_review", "check_terms"),
                article=media_for,
                review_copies=review_copies,
            )
        )
    if commons_images:
        report["images"].extend(
            probe(con, folder, reader, commons_images, ("attribution_review",), article=media_for)
        )
    if feed_images:
        report["images"].extend(
            probe(
                con,
                folder,
                reader,
                feed_images,
                ("lead_only",),
                article=media_for,
                review_copies=review_copies,
            )
        )
    return report
