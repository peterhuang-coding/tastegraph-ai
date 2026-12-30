"""Read local archives without starting a worker or touching a queue."""

import json
import re
from collections import Counter
from pathlib import Path

from taste_graph_ai.services.source_policy import is_skipped_domain

from .assets import MAX_BYTES, inspect_image
from .identity import clean_url, domain, instant, story_key, utcnow
from .store import observe, production_readonly


def import_archive(con, database):
    # Each page gets one vote. A discovery placeholder is NOT a downloaded
    # photograph. Only count linked IDs through a real images join.
    sql = """WITH pages AS (
        SELECT p.page_url, count(*) AS records,
               count(distinct i.id) AS linked, max(p.rowid) AS representative
        FROM image_provenance p LEFT JOIN images i ON i.id=p.image_id
        WHERE p.page_kind='detail' AND p.page_title<>'' GROUP BY p.page_url
    )
    SELECT a.page_url, p.page_title, p.page_published_at, p.page_author, a.records,
           a.linked, p.observed_at, p.source_id
    FROM pages a JOIN image_provenance p ON p.rowid=a.representative"""
    # Read outside the sidecar write transaction and release the WAL promptly.
    with production_readonly(database) as src:
        rows = src.execute(sql).fetchall()
    results = Counter(raw_pages=len(rows))
    with con:
        for url, title, published, author, n, linked, observed, sid in rows:
            if not clean_url(url) or not instant(observed) or not title.strip():
                results["invalid"] += 1
                continue
            if is_skipped_domain(domain(url)):
                results["excluded"] += 1
                continue
            item = {
                "url": url,
                "title": title.strip()[:400],
                "published_raw": published,
                "published_at": published,
                "role": "archive",
                "policy": "lead_only",
                "authors": [author] if author else [],
                "provenance_rows": n,
                "linked_images": linked,
                "source_id": sid,
            }
            observe(con, "image_provenance", observed, item)
            results["imported_pages"] += 1
            results["pages_with_image_ids"] += bool(linked)
    return dict(results)


def inside(raw, allowed):
    path = Path(raw).resolve(strict=True)
    if not path.is_relative_to(allowed) or not path.is_file():
        raise ValueError("path outside local evidence root")
    return path


def _photos(con, doc, key, source, state_dir, allowed, issues):
    if not re.fullmatch("[a-z0-9_-]+", key):
        raise ValueError("unexpected item name")
    state = json.loads(inside(state_dir / (key + ".json"), state_dir).read_bytes())
    if state.get("post_key") != key:
        raise ValueError("mismatched local item")
    manifest = json.loads(inside(state["image_manifest"], allowed).read_bytes())
    for idx, row in enumerate(manifest):
        try:
            if story_key(row["source_page"]) != story_key(source):
                raise ValueError("wrong source page")
            # Never count a designed cover and its mother as two originals.
            if row.get("mother_file"):
                filename, claimed, ref = row["mother_file"], row["mother_sha256"], row["mother_url"]
            elif row.get("unmodified_original") is True:
                filename, claimed, ref = row["upload_file"], row["sha256"], row["image_url"]
            else:
                raise ValueError("no original linked")
            if not ref or not clean_url(ref):
                raise ValueError("missing member identifier")
            path = inside(filename, allowed)
            if path.stat().st_size > MAX_BYTES:
                raise ValueError("exceeds byte cap")
            info = inspect_image(path.read_bytes())
            if info["sha256"] != claimed:
                raise ValueError("original digest mismatch")
            con.execute(
                "INSERT OR IGNORE INTO local_photos VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    doc,
                    ref,
                    info["sha256"],
                    info["width"],
                    info["height"],
                    info["size"],
                    str(path),
                    row.get("credit"),
                    row.get("rights_terms_url"),
                    utcnow(),
                ),
            )
        except (OSError, KeyError, ValueError, TypeError) as exc:
            issues.append({"key": key, "position": idx + 1, "reason": str(exc)[:150]})


def newsroom(con, directory, media_root=None):
    """Local-only. No draft text, platform cookies or submission receipts imported."""
    root = Path(directory).resolve(strict=True)

    def load(name):
        return json.loads(inside(root / name, root).read_bytes())

    today, signals, watch = load("today.json"), load("signals.json"), load("watch.json")
    live = {s["post_key"]: s for s in today["today"]}
    issues = []
    counts = Counter()
    now = utcnow()
    with con:
        for key, data in signals.items():
            source = data.get("source", "")
            if not clean_url(source) or not data.get("brand"):
                counts["missing_signal"] += 1
                continue
            current = key in live
            row = dict(
                url=source,
                title=live.get(key, {}).get("title") or data["brand"],
                role="desk" if current else "signal",
                policy="check_terms",
                brand=data["brand"],
                published_raw=data.get("posted"),
                event=data.get("event"),
                event_label=data.get("event_label"),
                original_check=data.get("checked_at"),
                key=key,
            )
            doc = observe(con, "newsroom:signals", now, row)
            counts[row["role"]] += 1
            if current and media_root:
                try:
                    _photos(
                        con,
                        doc,
                        key,
                        source,
                        (root.parent / "post-states").resolve(strict=True),
                        Path(media_root).resolve(strict=True),
                        issues,
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    issues.append({"key": key, "reason": str(exc)[:150]})
        for lead in watch:
            urls = [url for url in lead.get("urls", []) if clean_url(url)]
            if not urls or not lead.get("head"):
                counts["missing_watch"] += 1
                continue
            # Additional references are unverified citations, not separate sources
            # claiming the same story and never requests to fetch those sites.
            row = dict(
                url=urls[0],
                title=lead["head"],
                role="watch",
                policy="lead_only",
                event=lead.get("event"),
                refs=urls[1:8],
                key=lead.get("lead_id"),
                original_check=lead.get("checked_at"),
            )
            observe(con, "newsroom:watch", now, row)
            counts["watch"] += 1
    return {"date": today["date"], "counts": dict(counts), "issues": issues}
