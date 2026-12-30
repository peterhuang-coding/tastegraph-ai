"""Run a research study explicitly. Only 'collect' can make HTTP requests."""

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import graph
from .citations import feed_links, snapshot
from .identity import digest, story_key
from .store import encode, lab, production_readonly, stats


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, required=True, help="private research directory")
    sub = p.add_subparsers(dest="action", required=True)
    for key in ["stats", "index", "replay", "bridges"]:
        sub.add_parser(key)
    leads = sub.add_parser("leads", help="rank recent index records, entirely offline")
    leads.add_argument("--limit", type=int, default=20)
    src = sub.add_parser("sync-local", help="read existing evidence into sidecar")
    src.add_argument("--database", type=Path)
    src.add_argument("--newsroom", type=Path)
    src.add_argument("--media-root", type=Path)
    gaps = sub.add_parser("gaps", help="classify missing source IDs, never edit production")
    gaps.add_argument("--database", required=True, type=Path)
    compare = sub.add_parser("compare", help="one read transaction, zero downloads")
    compare.add_argument("--database", required=True, type=Path)
    compare.add_argument("--limit", type=int, default=400)
    remote = sub.add_parser("collect", help="opt-in bounded GETs including robots")
    remote.add_argument("--source", action="append", default=[])
    remote.add_argument("--budget", type=int, default=16)
    remote.add_argument("--images", type=int, default=0, help="CMA CC0 originals")
    remote.add_argument(
        "--commons-images", type=int, default=0, help="explicit Commons checks with attribution"
    )
    remote.add_argument(
        "--review-copies",
        action="store_true",
        help="keep exact files for one article in private-review only",
    )
    remote.add_argument("--media-for", help="restrict photo checks to one recorded article URL")
    remote.add_argument(
        "--feed-images",
        type=int,
        default=0,
        help="inspect this feed item’s files, no copies by default",
    )
    remote.add_argument(
        "--press-images", type=int, default=0, help="verify press bytes, no copies by default"
    )
    remote.add_argument(
        "--follow", type=int, default=0, help="read 0–4 eligible recent releases, same budget"
    )
    remote.add_argument("--refresh", action="store_true")
    for key in ["query", "show"]:
        q = sub.add_parser(key)
        q.add_argument("key", help="search words" if key == "query" else "URL or article id")
        q.add_argument("--limit", type=int, default=12)
    archive = sub.add_parser("verify-archive", help="verify existing files without any downloads")
    archive.add_argument("--database", type=Path, required=True)
    archive.add_argument("--media-root", type=Path, required=True)
    archive.add_argument("--article", action="append", required=True)
    archive.add_argument("--per-page", type=int, default=6)
    audit = sub.add_parser("audit-images", help="compare local verified originals only")
    audit.add_argument("--media-root", type=Path, required=True, action="append")
    audit.add_argument("--max-files", type=int, default=200)
    board = sub.add_parser("board", help="build a private, offline HTML browser")
    board.add_argument("--media-root", type=Path, action="append", default=[])
    board.add_argument("--cases", type=Path)
    board.add_argument("--logo", type=Path)
    return p


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def replay(con, folder):
    """Check stored bytes and compare parsed payloads to actual receipts, offline."""
    from .adapters import extract
    from .catalog import source_for

    items = []
    for f in con.execute("SELECT * FROM fetches WHERE raw_name IS NOT NULL ORDER BY id"):
        data = snapshot(folder, f["raw_name"], f["sha256"], f["nbytes"])
        rows = list(
            con.execute(
                """SELECT DISTINCT origin,payload FROM receipts
                    JOIN observations o ON o.id=obs WHERE fetch=?""",
                (f["id"],),
            )
        )
        prior = {r["payload"] for r in rows}
        if not rows:
            items.append({"url": f["url"], "status": "verified_empty_bytes_only"})
            continue
        origin = rows[0]["origin"]
        source = source_for(
            f["url"] if (origin.endswith("-story") or origin == "commons-file") else origin
        )
        parsed = {encode(r) for r in extract(source, data)}
        items.append(
            {
                "url": f["url"],
                "status": "ok" if parsed == prior else "changed",
                "distinct_records": len(parsed),
                "added": len(parsed - prior),
                "missing": len(prior - parsed),
            }
        )
    return {
        "snapshots": len(items),
        "changed": sum(i["status"] == "changed" for i in items),
        "receipts": items,
    }


def run(a):
    folder = a.work.expanduser().resolve()
    if a.action == "gaps":
        from .gaps import audit

        with production_readonly(a.database) as src:
            result = audit(src)
        atomic(folder / "gaps.json", encode(result) + "\n")
        return result
    if a.action == "compare":
        from .frontier import comparison

        with production_readonly(a.database) as src:
            result = comparison(src, a.limit, datetime.now(timezone(timedelta(hours=8))))
        atomic(folder / "comparison.json", encode(result) + "\n")
        return {k: v for k, v in result.items() if k != "selected_item_ids"}
    writes = {"sync-local", "index", "collect", "verify-archive"}
    with lab(folder, readonly=a.action not in writes) as con:
        if a.action in {"show", "query", "bridges"}:
            graph.require_current(con)
        if a.action == "sync-local":
            from .legacy import import_archive, newsroom

            if not (a.database or a.newsroom):
                raise ValueError("specify --database and/or --newsroom")
            result = {}
            if a.database:
                result["archive"] = import_archive(con, a.database)
            if a.newsroom:
                result["desk"] = newsroom(con, a.newsroom, a.media_root)
            result["stats"] = stats(con)
            return result
        if a.action == "collect":
            from .collector import collect

            if not (a.source or a.images or a.press_images or a.commons_images or a.feed_images):
                raise ValueError("choose a source or explicit image budget")
            result = collect(
                con,
                folder,
                a.source,
                budget=a.budget,
                images=a.images,
                press_images=a.press_images,
                commons_images=a.commons_images,
                refresh=a.refresh,
                follow=a.follow,
                media_for=a.media_for,
                feed_images=a.feed_images,
                review_copies=a.review_copies,
            )
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
            atomic(folder / "requests" / (stamp + ".json"), encode(result) + "\n")
            return result
        if a.action == "index":
            result = graph.rebuild(con, folder)
            atomic(folder / "terms.json", encode(result) + "\n")
            return dict(stats(con), docs_with_terms=result["docs_with_terms"])
        if a.action == "stats":
            return stats(con)
        if a.action == "leads":
            from .leads import prioritize

            result = prioritize(con, limit=a.limit)
            atomic(folder / "leads.json", encode(result) + "\n")
            return result
        if a.action == "bridges":
            from .bridges import compare_sources

            result = compare_sources(con)
            atomic(folder / "bridges.json", encode(result) + "\n")
            return result["summary"]
        if a.action == "query":
            return graph.lookup(con, a.key, a.limit)
        if a.action == "show":
            record = graph.explain(
                con,
                digest(story_key(a.key)) if story_key(a.key) else a.key,
                max(1, min(a.limit, 100)),
            )
            if record["start"]["role"] == "media":
                record["outbound_references"] = feed_links(con, folder).get(
                    record["start"]["preferred"], []
                )
            return record
        if a.action == "replay":
            return replay(con, folder)
        if a.action == "verify-archive":
            from .archive_images import check_archive

            return check_archive(con, a.database, a.media_root, a.article, a.per_page)
        if a.action == "audit-images":
            from .similarity import compare

            result = compare(con, a.media_root, max_files=a.max_files)
            atomic(folder / "visual.json", encode(result) + "\n")
            return result
        if a.action == "board":
            from .board import render

            page, summary = render(con, folder, a.cases, a.logo, a.media_root)
            target = folder / "TAPE.html"
            atomic(target, page)
            return dict(summary, file=str(target))


def main(argv=None):
    result = run(cli().parse_args(argv))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, dict) and (
        result.get("changed")
        or result.get("errors")
        or (
            "sources" in result
            and any(x["status"] == "error" for x in result["sources"] + result["images"])
        )
    ):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
