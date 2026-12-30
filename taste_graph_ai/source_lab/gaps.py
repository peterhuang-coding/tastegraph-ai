"""Read-only source attribution diagnostics. No domain-only fixes or production writes."""

from collections import Counter, defaultdict
from functools import lru_cache
from urllib.parse import urlsplit

from .identity import clean_url, domain, utcnow


def audit(con):
    """Count each unassigned pending item once; keep partial explanations separate."""
    at = utcnow()
    scopes = defaultdict(list)
    status = {}
    for sid, raw, flag in con.execute("SELECT id,url,status FROM sources"):
        if clean_url(raw):
            scopes[domain(raw)].append((urlsplit(raw).path.rstrip("/"), sid))
            status[sid] = flag

    @lru_cache(maxsize=16384)
    def source_page(page):
        host = domain(page)
        if not host:
            return "", frozenset()
        path = urlsplit(page).path.rstrip("/")
        m = [
            (len(prefix), sid)
            for prefix, sid in scopes.get(host, [])
            if path == prefix or path.startswith(prefix + "/")
        ]
        best = max((n for n, _ in m), default=-1)
        return host, frozenset(sid for n, sid in m if n == best)

    def classify(host):
        options = scopes.get(host, ())
        if not options:
            return "unregistered"
        if len(options) > 1:
            return "multiple_scopes"
        return "one_" + str(status[options[0][1]])

    missing, group, hosts, reasons, eligible_by_source = (
        {},
        Counter(),
        Counter(),
        Counter(),
        Counter(),
    )
    for iid, page in con.execute("""SELECT id,page_url FROM ingestion_items WHERE
                 status in ('discovered','failed') AND (source_id IS NULL OR source_id='')"""):
        host, _ = source_page(page)
        group[classify(host)] += 1
        hosts[host] += 1
        if host not in scopes:
            reasons["no_registered_site"] += 1
        else:
            missing[iid] = page
    parents = defaultdict(set)
    if missing:
        for iid, landing, referrer in con.execute("""SELECT ingestion_item_id,page_url,discovery_url
                FROM image_provenance WHERE ingestion_item_id IS NOT NULL AND discovery_url<>''"""):
            if iid not in missing:
                continue
            page = missing[iid]
            host, _ = source_page(page)
            other, ids = source_page(referrer)
            if host == other and clean_url(page) == clean_url(landing) and len(ids) == 1:
                parents[iid].update(ids)
            elif host == other and len(ids) > 1:
                parents[iid].add(None)
    for iid in missing:
        refs = parents.get(iid, set())
        if not refs:
            reasons["no_precise_referrer"] += 1
        elif len(refs) > 1 or None in refs:
            reasons["conflicting_referrers"] += 1
        else:
            candidate = next(iter(refs))
            reasons["review_only_" + str(status[candidate])] += 1
            if status[candidate] == "approved":
                eligible_by_source[candidate] += 1
    imgs = Counter(
        classify(source_page(page)[0])
        for (page,) in con.execute(
            "SELECT page_url FROM images WHERE source_id IS NULL OR source_id=''"
        )
    )
    return {
        "observed_at": at,
        "queue_unknown": sum(group.values()),
        "host_scope_counts": dict(group),
        "by_host": dict(hosts.most_common()),
        "discovery_evidence": dict(reasons),
        "possible_approved_referrer": dict(eligible_by_source),
        "images_unknown": sum(imgs.values()),
        "image_scope_counts": dict(imgs),
        "review_only": True,
        "changes": 0,
    }
