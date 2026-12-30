"""A deterministic, read-only selector for the existing ingestion_items table.

All rows stay in the backlog. Approval is a *source* flag, not a publication
license. Rediscovering a URL does not turn an old candidate into breaking news.
"""

import sqlite3
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import md5
from urllib.parse import urlsplit

from taste_graph_ai.services.provenance import is_site_asset
from taste_graph_ai.services.source_policy import is_skipped_domain

from .identity import clean_url, domain, instant

COLUMNS = "i.id, i.source_id, i.page_url, i.image_url, i.alt_text, i.attempt_count"
RECENT = timedelta(hours=48)
LIMIT = 400


def legacy_id(url):
    # Do not silently redefine deployed file/ID identities in a selector.
    key = (url or "").split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()
    return md5(key.encode()).hexdigest()


def fifo(con, limit, attempts):
    return con.execute(
        f"SELECT {COLUMNS} FROM ingestion_items i WHERE status IN ('discovered','failed') "
        "AND attempt_count < ? ORDER BY created_at LIMIT ?",
        (attempts, limit),
    ).fetchall()


@dataclass
class Candidate:
    row: tuple
    host: str
    page: str
    first_seen: datetime


@dataclass
class Plan:
    picks: list[Candidate]
    stats: dict

    @property
    def rows(self):
        return [item.row for item in self.picks]


def _scoped_ids(urls, host, page):
    path = urlsplit(page).path.rstrip("/").lower()
    candidates = urls.get(host, [])
    matches = [
        (len(prefix), sid)
        for prefix, sid in candidates
        if path == prefix or path.startswith(prefix + "/")
    ]
    if not matches:
        return {sid for _, sid in candidates} if len(candidates) == 1 else set()
    depth = max(length for length, _ in matches)
    return {sid for length, sid in matches if length == depth}


def _eligible(con, now, attempts, stats):
    scopes = defaultdict(list)
    for sid, url in con.execute("SELECT id, url FROM sources"):
        if clean_url(url):
            scopes[domain(url)].append((urlsplit(url).path.rstrip("/").lower(), sid))
    terminal = {r[0] for r in con.execute("SELECT id FROM images")}
    # Exhaustion and access refusals survive repeated discovery in other runs.
    for (url,) in con.execute(
        "SELECT image_url FROM ingestion_items WHERE "
        "status IN ('skipped','downloaded') OR attempt_count>=?",
        (attempts,),
    ):
        terminal.add(legacy_id(url))
    seen, conflicts, costs = {}, set(), Counter()
    sql = f"""SELECT {COLUMNS}, i.created_at
              FROM ingestion_items i JOIN sources s ON s.id=i.source_id
              WHERE s.status='approved' AND i.status IN ('discovered','failed')
                AND i.attempt_count < ?"""
    for *row, created in con.execute(sql, (attempts,)):
        stats["source_approved_rows"] += 1
        iid, sid, page_url, image_url, alt, tries = row
        uid = legacy_id(image_url)
        costs[uid] += tries
        if uid in terminal:
            stats["known_or_terminal_rows"] += 1
            continue
        page, image, when = clean_url(page_url), clean_url(image_url), instant(created)
        if not page or not image.startswith("https://") or when is None or when > now:
            stats["invalid_rows"] += 1
            continue
        host = domain(page)
        if (
            is_skipped_domain(host)
            or is_skipped_domain(domain(image))
            or is_site_asset(image, alt or "")
            or _scoped_ids(scopes, host, page) != {sid}
        ):
            stats["scope_or_asset_rows"] += 1
            continue
        prior = seen.get(uid)
        if prior:
            stats["repeat_rows"] += 1
            if clean_url(prior.row[3]) != image:
                conflicts.add(uid)
            if (when, iid) >= (prior.first_seen, prior.row[0]):
                continue
        seen[uid] = Candidate(tuple(row), host, page, when)
    stats["ambiguous_legacy_keys"] = len(conflicts)
    for uid, candidate in seen.items():
        if uid not in conflicts and costs[uid] < attempts:
            yield candidate
        elif costs[uid] >= attempts:
            stats["attempt_exhausted_keys"] += 1


def _fair(items, *, recent):
    """Serve one image per page per turn, then one page per host per turn."""
    by_host = defaultdict(lambda: defaultdict(deque))
    for item in sorted(items, key=lambda x: (x.first_seen, x.row[0]), reverse=recent):
        by_host[item.host][item.page].append(item)
    queue = deque(deque(pages.values()) for pages in by_host.values())
    while queue:
        host = queue.popleft()
        page = host.popleft()
        yield page.popleft()
        if page:
            host.append(page)
        if host:
            queue.append(host)


def balanced(con: sqlite3.Connection, limit: int, as_of: datetime, attempts=3) -> Plan:
    if not 0 <= limit <= LIMIT or as_of.tzinfo is None:
        raise ValueError("Use a timezone-aware as_of and a budget of 0–400.")
    now = as_of.astimezone(timezone.utc)
    recent, older, picks = [], [], []
    stats = Counter()
    for candidate in _eligible(con, now, attempts, stats):
        (recent if now - candidate.first_seen <= RECENT else older).append(candidate)
    stats.update(available_recent=len(recent), available_archive=len(older))
    lanes = {True: _fair(recent, recent=True), False: _fair(older, recent=False)}
    # Reserve 3 out of 5 positions for recent discoveries. Lend unused capacity.
    for i in range(limit):
        preferred = i % 5 in {0, 2, 4}
        item = next(lanes[preferred], None) or next(lanes[not preferred], None)
        if not item:
            break
        picks.append(item)
    stats["selected_recent"] = sum(now - c.first_seen <= RECENT for c in picks)
    stats["selected_archive"] = len(picks) - stats["selected_recent"]
    return Plan(picks, dict(stats))


def comparison(con, limit, as_of):
    """Compare item plans in one caller-owned snapshot. No downloads or writes."""
    plan = balanced(con, limit, as_of)
    rows = fifo(con, limit, 3)
    created = dict(
        con.execute(
            "SELECT id,created_at FROM ingestion_items WHERE id IN ("
            + ",".join("?" for _ in rows)
            + ")",
            [r[0] for r in rows],
        )
    )
    old = [Candidate(tuple(r), domain(r[2]), clean_url(r[2]), instant(created[r[0]])) for r in rows]

    def describe(picks):
        sources = Counter(i.host for i in picks)
        return {
            "rows": len(picks),
            "unique_urls": len({clean_url(i.row[3]) for i in picks}),
            "hosts": dict(sources.most_common()),
            "pages": len({i.page for i in picks}),
            "recent_48h": sum(
                1 for i in picks if i.first_seen and timedelta() <= as_of - i.first_seen <= RECENT
            ),
            "missing_source_id": sum(not i.row[1] for i in picks),
            "min_seen": min((i.first_seen.isoformat() for i in picks if i.first_seen), default=None),
            "max_seen": max((i.first_seen.isoformat() for i in picks if i.first_seen), default=None),
        }

    return {
        "as_of": as_of.isoformat(),
        "limit": limit,
        "fifo": describe(old),
        "balanced": describe(plan.picks),
        "filters": plan.stats,
        "selected_item_ids": [p.row[0] for p in plan.picks],
    }
