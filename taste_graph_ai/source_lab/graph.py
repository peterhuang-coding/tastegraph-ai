"""Materialized, explainable document links. No inferred endorsements or causes."""

import json
import re
from collections import Counter, defaultdict
from itertools import combinations, groupby

from .bridges import ANCHORS, BANDS, band, bridge_claims, claims_index
from .citations import snapshot
from .identity import digest, instant, story_key
from .store import encode
from .vocabulary import PARENTS, fold, mentions

# Resolve evidence *display* precedence without deleting any observation.
PRIORITY = [
    "release",
    "brand",
    "collection",
    "media",
    "entity",
    "archive",
    "brand_index",
    "release_index",
    "desk",
    "watch",
    "signal",
]
WEIGHTS = {"same_file": 5, "identifier": 4, "co_mention": 3, "same_actor": 2, "theme": 1}
MAX_GROUP = 80
# Useful as search filters. Too broad to connect two stories on their own.
WEAK_MOTIF = {"复刻", "单色", "波点", "褶裥"}


def _authority(row):
    key = story_key(row["url"])
    if key.startswith("prtimes:"):
        return "prtimes-issuer-" + key.split(".")[-1]
    return row["host"]


def _consolidate(rows):
    rows.sort(key=lambda x: x["last_seen"], reverse=True)
    rows.sort(key=lambda x: PRIORITY.index(x["role"]))
    top = rows[0]
    dated = next(
        (
            r
            for r in rows
            if r["published_at"] and instant(r["published_at"]) <= instant(r["last_seen"])
        ),
        None,
    )
    record = json.loads(top["payload"])
    fields = [("title", top["title"])]
    for f in ["brand", "sku"]:
        if record.get(f):
            fields.append((f, record[f]))
    # Do not use recommendations, sidebars, or publisher boilerplate for edges.
    if top["role"] in {"release", "brand"}:
        fields.append(("excerpt", record.get("summary", "")))
    if top["role"] == "entity":
        fields.append(("aliases", " ".join(record.get("tags", []))))
    linked = max(json.loads(r["payload"]).get("linked_images", 0) for r in rows)
    return (
        top["doc"],
        top["id"],
        top["title"],
        top["url"],
        top["host"],
        top["role"],
        dated["published_at"] if dated else None,
        dated["id"] if dated else None,
        _authority(top),
        linked,
        len(rows),
    ), mentions(fields)


def _edges(by_term, by_doc, titles, photos):
    """Bound clique expansion. Single-brand overlap is available as a search filter only."""
    buckets = defaultdict(list)
    for doc, terms in by_doc.items():
        filtered = sorted(x for x, kind in terms.items() if kind in ANCHORS or kind == "motif")
        # Cap high-density roundup headlines and ambiguous multi-brand SEO lists.
        if len(filtered) > 9:
            continue
        for t in filtered:
            kind = terms[t]
            if kind in ("person", "series", "sku", "motif") and t not in WEAK_MOTIF:
                buckets[(t,)].append(doc)
        for a, b in combinations(filtered, 2):
            if PARENTS.get(a) == b or PARENTS.get(b) == a:
                continue
            if terms[a] in ANCHORS or terms[b] in ANCHORS:
                buckets[(a, b)].append(doc)
    proofs = defaultdict(set)
    for terms, members in buckets.items():
        if len(members) > MAX_GROUP:
            continue
        for pair in combinations(sorted(members), 2):
            proofs[pair].update(terms)
    for sha, docs in photos.items():
        if 1 < len(docs) <= 8:  # recurring marks / page furniture are not stories
            for pair in combinations(sorted(docs), 2):
                proofs[pair].add("sha256:" + sha)
    for (a, b), proof in proofs.items():
        common = sorted(by_doc[a].keys() & by_doc[b].keys())
        exact = sorted(t.split(":", 1)[1] for t in proof if t.startswith("sha256:"))
        anchors = {t for t in common if by_doc[a][t] in ANCHORS}
        roots = anchors - {PARENTS[t] for t in anchors if t in PARENTS}
        roles = {by_doc[a][t] for t in common}
        if exact:
            grade = "same_file"
        elif "sku" in roles and "brand" in roles:
            grade = "identifier"
        elif len(roots) > 1:
            grade = "co_mention"
        elif "person" in roles or "series" in roles:
            grade = "same_actor"
        elif any(t not in WEAK_MOTIF and by_doc[a][t] == "motif" for t in common):
            grade = "theme"
        else:
            continue
        # One repeated title outside its source is a syndication lead only.
        repeated = titles[a] == titles[b]
        info = {
            "terms": common,
            "file_sha256": exact,
            "same_title": repeated,
            "mentions_per_term": {k: by_term[k] for k in common},
        }
        yield a, b, grade, encode(info)


def _body_matches(con, folder):
    """Derive additional terms from verified originals; store paragraph locations only."""
    if not folder:
        return {}
    from bs4 import BeautifulSoup

    found = {}
    sql = """SELECT o.id,f.raw_name,f.sha256 FROM fetches f JOIN receipts r ON r.fetch=f.id
             JOIN observations o ON r.obs=o.id WHERE f.raw_name IS NOT NULL
             AND o.origin='pr-story' ORDER BY f.at DESC"""
    for obs, name, expected in con.execute(sql):
        if obs in found:
            continue
        payload = snapshot(folder, name, expected)
        route = BeautifulSoup(payload, "html.parser", from_encoding="utf-8").select_one("article")
        fields = []
        for idx, para in enumerate(route.select("p")[:48] if route else [], 1):
            if para.find_parent(["aside", "footer", "nav", "figure"]):
                continue
            text = para.get_text(" ", strip=True)
            if text.startswith(("会社概要", "■会社情報", "お問い合わせ", "【お問い合わせ")):
                break
            if text:
                fields.append(("article/p[" + str(idx) + "]", text))
        found[obs] = mentions(fields)
    return found


def _mark_current(con):
    """Invalidate derived material when even an existing URL has new evidence."""
    con.execute("CREATE TABLE IF NOT EXISTS graph_state (revision INTEGER PRIMARY KEY)")
    for table in ("observations", "checks", "assets", "local_photos", "receipts"):
        for action in ("INSERT", "UPDATE", "DELETE"):
            # Constant identifiers only. These triggers live solely in the research file.
            con.execute(f"""CREATE TRIGGER IF NOT EXISTS dirty_{table}_{action} AFTER {action} ON {table}
                         BEGIN DELETE FROM graph_state; END""")
    con.execute("INSERT OR REPLACE INTO graph_state VALUES(1)")


def require_current(con):
    if (
        not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='graph_state'"
        ).fetchone()
        or not con.execute("SELECT 1 FROM graph_state WHERE revision=1").fetchone()
    ):
        raise ValueError("run index after syncing sources or checking images")


def rebuild(con, folder=None):
    """Atomic derived replacement. Roll back to the previous graph on failure."""
    counts, by_doc, titles, photos = Counter(), {}, {}, defaultdict(set)
    with con:
        if not con.in_transaction:
            con.execute("BEGIN IMMEDIATE")
        extra = _body_matches(con, folder)
        con.execute("DELETE FROM links")
        con.execute("DELETE FROM mentions")
        con.execute("DELETE FROM articles")
        cursor = con.execute("SELECT * FROM observations ORDER BY doc,id")
        for doc, docs in groupby(cursor, key=lambda x: x["doc"]):
            row, matches = _consolidate(list(docs))
            for term, proof in extra.get(row[1], {}).items():
                matches.setdefault(term, proof)
            con.execute("INSERT INTO articles VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)
            if row[5] == "entity":
                continue  # use qualified WD statements, not title co-mentions
            con.executemany(
                "INSERT INTO mentions VALUES(?,?,?,?,?)", ((doc, t, *v) for t, v in matches.items())
            )
            if matches:
                by_doc[doc] = {t: data[0] for t, data in matches.items()}
                counts.update(matches.keys())
                titles[doc] = re.sub(r"\W+", "", fold(row[2]))
        for row in (
            con.execute("""SELECT doc,sha256 FROM local_photos
              UNION SELECT DISTINCT o.doc,c.sha256 FROM observations o
                JOIN assets a ON a.obs=o.id JOIN checks c ON c.url=a.url WHERE c.status='verified'""")
        ):
            doc, sha = row
            if sha and doc in titles:
                photos[sha].add(doc)
            elif sha:
                article = con.execute("SELECT title FROM articles WHERE id=?", (doc,)).fetchone()
                if article:
                    by_doc[doc] = {}
                    titles[doc] = re.sub(r"\W+", "", fold(article[0]))
                    photos[sha].add(doc)
        con.executemany("INSERT INTO links VALUES (?,?,?,?)", _edges(counts, by_doc, titles, photos))
        _mark_current(con)
    return {
        "docs_with_terms": sum(bool(v) for v in by_doc.values()),
        "terms": dict(counts.most_common()),
    }


def lookup(con, query, limit=12):
    """Substring and cross-language lookup, without interpolating search syntax into SQL."""
    if not query.strip():
        return []
    terms = list(mentions([("title", query)]))
    if not terms:
        terms = [query]
    pattern = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    marks = ",".join("?" for _ in terms)
    rows = con.execute(
        f"""SELECT a.* FROM articles a WHERE
        a.id=? OR a.id=? OR a.title LIKE ? ESCAPE '\\' OR a.id IN (
          SELECT doc FROM mentions WHERE term IN ({marks}) GROUP BY doc HAVING count(*)=?
        ) ORDER BY (a.id=? OR a.id=?) DESC, (a.title LIKE ? ESCAPE '\\') DESC,
           a.published_at DESC, a.id LIMIT ?""",
        (
            query,
            digest(story_key(query)),
            "%" + pattern + "%",
            *terms,
            len(terms),
            query,
            digest(story_key(query)),
            "%" + pattern + "%",
            min(max(limit, 1), 100),
        ),
    )
    return [dict(r) for r in rows]


def explain(con, doc, limit=10):
    root = con.execute("SELECT * FROM articles WHERE id=?", (doc,)).fetchone()
    if not root:
        raise KeyError(doc)

    def signals(item):
        return {
            row["term"]: {"field": row["field"], "literal": row["matched"], "kind": row["kind"]}
            for row in con.execute("SELECT * FROM mentions WHERE doc=?", (item,))
        }

    answers = []
    rows = con.execute(
        """SELECT l.grade,l.evidence,d.* FROM links l JOIN articles d
           ON d.id=CASE WHEN l.a=? THEN l.b ELSE l.a END WHERE l.a=? OR l.b=?""",
        (doc, doc, doc),
    )
    for row in rows:
        target = dict(row)
        detail = json.loads(target.pop("evidence"))
        detail["same_authority"] = root["authority"] == target["authority"]
        target["evidence"] = detail
        answers.append(target)
    claims = claims_index(con)

    def shape(values):
        return {k: (v["kind"], v["field"]) for k, v in values.items()}

    start = shape(signals(doc))
    for answer in answers:
        answer["matches"] = signals(answer["id"])
        other = shape(answer["matches"])
        answer["band"] = band(answer["grade"], answer["evidence"], start, other)
        answer["statement_context"] = bridge_claims(start, other, claims)

    def rank(item):
        d = item["evidence"]
        return (
            -BANDS.index(item["band"]),
            WEIGHTS[item["grade"]],
            not d["same_authority"],
            len(d["terms"]),
            item["published_at"] or "",
            item["id"],
        )

    answers = sorted(answers, key=rank, reverse=True)[:limit]
    return {"start": dict(root), "matches": signals(doc), "related": answers}
