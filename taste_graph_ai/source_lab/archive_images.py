"""Small, explicit, read-only checks of already downloaded archive images."""

from collections import Counter, defaultdict
from pathlib import Path

from .assets import MAX_BYTES, inspect_image
from .identity import clean_url, digest, story_key, utcnow
from .legacy import inside
from .scope import affinity
from .store import production_readonly


def check_archive(con, path, image_root, pages, per_page=6):
    """Require both original item URL and actual landing page. Still review the photo."""
    pages = list(dict.fromkeys(pages))
    if not 1 <= len(pages) <= 12 or not 1 <= per_page <= 10:
        raise ValueError("select 1–12 archive URLs and 1–10 photos per URL")
    docs = {}
    for url in pages:
        key = digest(story_key(url))
        if not con.execute(
            "SELECT 1 FROM observations WHERE doc=? AND role='archive'", (key,)
        ).fetchone():
            raise ValueError("not indexed as a local archive page: " + url[:120])
        docs[url] = key
    root = Path(image_root).resolve(strict=True)
    sql = (
        """SELECT DISTINCT p.page_url,p.image_id,i.page_url,i.url,i.local_path,
                  t.image_url,p.alt_text,p.image_author,i.content_hash
             FROM image_provenance p JOIN images i ON i.id=p.image_id
             LEFT JOIN ingestion_items t ON t.id=p.ingestion_item_id
             WHERE p.page_kind='detail' AND p.page_url IN ("""
        + ",".join("?" for _ in pages)
        + ")"
    )
    records = defaultdict(dict)
    eligible = defaultdict(dict)
    with production_readonly(path) as src:
        for article, iid, landing, link, filename, reported, alt, author, prefix in src.execute(
            sql, pages
        ):
            records[article][iid] = True
            if (
                story_key(landing) == story_key(article)
                and clean_url(link)
                and clean_url(link) == clean_url(reported)
            ):
                eligible[article][iid] = (link, filename, alt, author, prefix)
    report = []
    with con:
        for url, doc in docs.items():
            images, errors = [], Counter()
            title = con.execute(
                "SELECT title FROM observations WHERE doc=? AND role='archive' "
                "ORDER BY last_seen DESC LIMIT 1",
                (doc,),
            ).fetchone()[0]
            for iid, (link, filename, alt, author, prefix) in sorted(eligible[url].items())[
                :per_page
            ]:
                try:
                    photo = inside(filename, root)
                    if photo.stat().st_size > MAX_BYTES:
                        raise ValueError("archive file over limit")
                    meta = inspect_image(photo.read_bytes())
                    if prefix and not meta["sha256"].startswith(prefix):
                        raise ValueError("legacy checksum mismatch")
                    con.execute(
                        "INSERT OR IGNORE INTO local_photos VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            doc,
                            link,
                            meta["sha256"],
                            meta["width"],
                            meta["height"],
                            meta["size"],
                            str(photo),
                            author,
                            None,
                            utcnow(),
                        ),
                    )
                    images.append(
                        dict(
                            id=iid,
                            reference=link,
                            alt=alt,
                            credit=author,
                            affinity=affinity(title, alt),
                            **meta,
                        )
                    )
                except (OSError, TypeError, ValueError) as exc:
                    errors[type(exc).__name__] += 1
            report.append(
                dict(
                    article=url,
                    linked_ids=len(records[url]),
                    both_urls=len(eligible[url]),
                    images=images,
                    errors=dict(errors),
                )
            )
    return {
        "review_only": True,
        "pages": report,
        "verified": sum(len(r["images"]) for r in report),
        "errors": sum(sum(r["errors"].values()) for r in report),
    }
