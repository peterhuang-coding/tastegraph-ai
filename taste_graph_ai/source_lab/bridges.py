"""Compare newly observed documents with the archive. No network or LLM."""

import json
from collections import Counter, defaultdict

from .vocabulary import PARENTS

ANCHORS = {"brand", "series", "person", "sku"}

# Stable, explicitly reviewed identifiers. A name match is never a statement.
ENTITY_TERMS = {"Nike": "Q483915", "Converse": "Q319515", "Adidas": "Q3895"}
BANDS = ("same_bytes", "two_headlines", "named_subject", "background", "motif", "repeat")


def band(grade, evidence, left, right):
    if evidence["same_title"]:
        return "repeat"
    if grade == "same_file":
        return "same_bytes"
    common = {t for t in evidence["terms"] if left[t][1] == right[t][1] == "title"}
    anchors = {t for t in common if left[t][0] in ANCHORS}
    roots = anchors - {PARENTS[t] for t in anchors if t in PARENTS}
    if len(roots) >= 2:
        # Lists and corporate announcements often share several labels but
        # leave out the actual designer or model that distinguishes the story.
        if all(left[t][0] == "brand" for t in roots):
            for fields in (left, right):
                if any(
                    k not in common and v[0] in ANCHORS and v[1] == "title" for k, v in fields.items()
                ):
                    return "background"
        return "two_headlines"
    if any(left[t][0] in {"person", "series"} for t in roots):
        return "named_subject"
    return "motif" if grade == "theme" else "background"


def claims_index(con):
    result = defaultdict(list)
    for row in con.execute("""SELECT s.subject,s.target,s.fact,o.url,o.last_seen,
                         o.payload FROM statements s JOIN observations o ON o.id=s.obs"""):
        subject, target, fact, url, at, data = row
        if not {subject, target} <= set(ENTITY_TERMS.values()):
            continue
        claim = json.loads(fact)
        result[tuple(sorted((subject, target)))].append(
            {
                **claim,
                "subject": subject,
                "source": url,
                "checked": at,
                "revision": json.loads(data).get("revision"),
                "hint_only": True,
            }
        )
    return dict(result)


def bridge_claims(left, right, claims):
    """Context for an existing link only. Never construct one from company ownership."""
    only_a = {ENTITY_TERMS[k] for k in left if k in ENTITY_TERMS and k not in right}
    only_b = {ENTITY_TERMS[k] for k in right if k in ENTITY_TERMS and k not in left}
    return [
        item
        for a in sorted(only_a)
        for b in sorted(only_b)
        for item in claims.get(tuple(sorted((a, b))), [])
    ]


def facts(con):
    values = defaultdict(dict)
    for doc, term, kind, field, matched in con.execute(
        "SELECT doc,term,kind,field,matched FROM mentions ORDER BY doc,term"
    ):
        values[doc][term] = (kind, field, matched)
    return values


# Explicit editorial comparisons, separate from graph links and shared evidence.
# Both sides require literal title matches. These prompts make no historical claims.
CONTRASTS = (
    (
        ("音乐播放器", "物理按键"),
        ("iPod", "手袋"),
        "同一个转盘，什么时候从操作部件变成了包上的装饰？",
    ),
    (("购物车", "椅子"), ("折叠椅", "Supreme"), "从超市到街头，谁会把一把公共空间的椅子带回家？"),
    (("音乐播放器", "物理按键"), ("Walkman", "Sony"), "离开手机听音乐，手指还需要做哪些动作？"),
    (("生肖羊", "鞋履"), ("绒毛", "夹克"), "不画一只羊，什么样的表面能让人摸到冬天？"),
    (("Bow Wow Wow",), ("Walkman", "耳机"), "一盘磁带的两端，谁在录，谁在听？"),
)


def comparisons(current, prior, matches, direct):
    """Return bounded analogies. A shared term, duplicate or direct edge belongs elsewhere."""
    result = []
    needed = {term for lhs, rhs, _ in CONTRASTS for term in (*lhs, *rhs)}
    titles = defaultdict(set)
    for item, data in matches.items():
        for term in needed.intersection(data):
            if data[term][1] == "title":
                titles[term].add(item)
    seen = set(direct)
    for lhs, rhs, question in CONTRASTS:
        a = sorted(current.intersection(*(titles[t] for t in lhs)))
        b = sorted(prior.intersection(*(titles[t] for t in rhs)))
        for start in a[:12]:
            for end in b[:6]:
                if (start, end) in seen or matches[start].keys() & matches[end].keys():
                    continue
                seen.add((start, end))
                result.append(
                    dict(
                        a=start,
                        b=end,
                        question=question,
                        left={t: matches[start][t][2] for t in lhs},
                        right={t: matches[end][t][2] for t in rhs},
                    )
                )
    return result


def source_breakdown(con, connected):
    """Separate document coverage, attribution, and actual photo results by landing host."""
    docs, linked = defaultdict(set), defaultdict(set)
    for host, doc in con.execute(
        "SELECT DISTINCT o.host,o.doc FROM receipts JOIN observations o ON o.id=obs"
    ):
        docs[host].add(doc)
        if doc in connected:
            linked[host].add(doc)
    photos = {
        host: (refs, ok, kept)
        for host, refs, ok, kept in con.execute("""
        SELECT o.host,COUNT(DISTINCT a.url),COUNT(DISTINCT c.sha256),
               COUNT(DISTINCT CASE WHEN c.private_path IS NOT NULL THEN c.sha256 END)
        FROM receipts r JOIN observations o ON o.id=r.obs JOIN assets a ON o.id=a.obs
        LEFT JOIN checks c ON c.url=a.url AND c.status='verified' GROUP BY o.host""")
    }
    return [
        dict(
            host=h,
            documents=len(docs[h]),
            connected=len(linked[h]),
            image_urls=photos.get(h, (0, 0, 0))[0],
            verified=photos.get(h, (0, 0, 0))[1],
            private_files=photos.get(h, (0, 0, 0))[2],
        )
        for h in sorted(docs, key=lambda h: (-len(docs[h]), h))
    ]


def compare_sources(con):
    """A separate confidence breakdown limited to actual snapshot ↔ archive links."""
    prior = {r[0] for r in con.execute("SELECT DISTINCT doc FROM observations WHERE role='archive'")}
    external = {
        r[0]
        for r in con.execute("""SELECT DISTINCT doc FROM receipts
                                               JOIN observations ON id=obs""")
    }
    current = external - prior
    names = {
        doc: dict(id=doc, url=url, title=title, host=host, published_at=at, role=role)
        for doc, url, title, host, at, role in con.execute(
            "SELECT id,url,title,host,published_at,role FROM articles"
        )
    }
    matches = facts(con)
    claims = claims_index(con)
    rows = []
    for a, b, grade, raw in con.execute("SELECT a,b,grade,evidence FROM links"):
        if b in current and a in prior:
            a, b = b, a
        if a not in current or b not in prior:
            continue
        evidence = json.loads(raw)
        tier = band(grade, evidence, matches[a], matches[b])
        details = {t: dict(new=matches[a][t], archive=matches[b][t]) for t in evidence["terms"]}
        rows.append(
            dict(
                new=names[a],
                archive=names[b],
                band=tier,
                grade=grade,
                proof=details,
                same_host=names[a]["host"] == names[b]["host"],
                statements=bridge_claims(matches[a], matches[b], claims),
            )
        )
    rows.sort(
        key=lambda r: (BANDS.index(r["band"]), r["new"]["host"], r["new"]["id"], r["archive"]["id"])
    )
    counts = dict(
        external_docs=len(external),
        previously_in_archive=len(external & prior),
        archive_docs=len(prior),
        pairs=len(rows),
        new_docs_linked=len({r["new"]["id"] for r in rows}),
        archive_docs_linked=len({r["archive"]["id"] for r in rows}),
        cross_host=sum(not r["same_host"] for r in rows),
        with_statement_context=sum(bool(r["statements"]) for r in rows),
        bands=dict(Counter(r["band"] for r in rows)),
    )
    angles = comparisons(
        current, prior, matches, ((p["new"]["id"], p["archive"]["id"]) for p in rows)
    )
    for row in angles:
        row.update(new=names[row["a"]], archive=names[row["b"]])
    buckets = Counter(
        (r["band"], tuple(sorted(r["proof"])))
        for r in rows
        if r["band"] not in {"same_bytes", "two_headlines", "repeat"}
    )
    counts["first_read_rows"] = len(rows) - sum(n - 1 for n in buckets.values())
    counts["editorial_comparisons_separate"] = len(angles)
    by_source = source_breakdown(con, {r["new"]["id"] for r in rows})
    return {
        "summary": counts,
        "pairs": rows,
        "editorial_comparisons": angles,
        "by_source": by_source,
        "recurring_signals": [
            dict(band=k[0], terms=k[1], count=n) for k, n in buckets.most_common() if n > 1
        ],
    }
