"""Private, offline evidence browser. Only approved local roots can supply files."""

import base64
import gzip
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote

from .assets import MAX_BYTES, inspect_image
from .bridges import (
    band,
    bridge_claims,
    claims_index,
    comparisons,
    facts,
    source_breakdown,
)
from .citations import feed_links
from .graph import require_current
from .identity import clean_url, story_key
from .leads import prioritize
from .store import encode, stats


def _photos(con, folder, roots):
    """No remote hotlinking and no bare local paths supplied by a source."""
    valid = [Path(root).resolve(strict=True) for root in roots]
    links, assets, issues = defaultdict(list), {}, Counter()
    query = """SELECT DISTINCT o.doc,c.sha256,c.private_path,a.policy,
                  a.credit,c.width,c.height,c.nbytes,a.license_url,o.url FROM checks c JOIN assets a USING(url)
                  JOIN observations o ON a.obs=o.id WHERE c.status='verified'
            UNION SELECT doc,sha256,path,'local',credit,width,height,nbytes,NULL,NULL FROM local_photos
            ORDER BY 2,1"""
    for doc, sha, raw, policy, credit, w, h, n, license_url, source in con.execute(query):
        row = dict(
            sha=sha,
            source=clean_url(source or ""),
            license=clean_url(license_url or ""),
            policy=policy,
            w=w,
            h=h,
            n=n,
            credit=(credit or "")[:140],
        )
        if raw and valid:
            try:
                p = Path(raw).resolve(strict=True)
                if not any(p.is_relative_to(base) for base in valid) or not p.is_file():
                    raise ValueError("outside media root")
                if p.stat().st_size > MAX_BYTES or p.suffix.lower() not in {
                    ".jpeg",
                    ".png",
                    ".jpg",
                    ".webp",
                }:
                    raise ValueError("invalid media type")
                data = p.read_bytes()
                if sha256(data).hexdigest() != sha:
                    raise ValueError("media changed")
                verified = inspect_image(data)
                if (w, h, n) != (verified["width"], verified["height"], verified["size"]):
                    raise ValueError("unexpected metadata")
                row["src"] = quote(os.path.relpath(p, folder))
            except (OSError, ValueError) as exc:
                issues[type(exc).__name__] += 1
        if sha not in links[doc]:
            links[doc].append(sha)
        # An unknown-rights observation must not silently inherit a CC0 grant.
        if sha in assets:
            if assets[sha]["policy"] != policy:
                row.update(policy="check_terms", license="", source="")
            if not row.get("src") and assets[sha].get("src"):
                row["src"] = assets[sha]["src"]
        assets[sha] = row
    return links, assets, dict(issues)


def _cases(path, positions, images, doc_photos, by_index):
    if not path:
        return {"label": datetime.now().astimezone().date().isoformat(), "stories": [], "limits": []}
    data = json.loads(Path(path).read_text())
    for story in data["stories"]:
        present = set()
        for source in story["sources"]:
            key = story_key(source[3])
            if not key or key not in positions:
                raise ValueError("source not indexed: " + source[3])
            source[3] = positions[key]
            present.update(doc_photos.get(by_index[source[3]], []))
        if not 0 <= story["lead"] < len(story["sources"]):
            raise ValueError("invalid lead article")
        if story.get("extra") and not clean_url(story["extra"][1]):
            raise ValueError("invalid supporting URL")
        for sha, caption in story["photos"]:
            if sha not in present or not images.get(sha, {}).get("src") or not caption:
                raise ValueError("check media roots, digest and source for " + sha[:12])
    if data.get("focus"):
        f = data["focus"]
        f["lead"] = positions[story_key(f["lead"])]
        if f.get("portrait"):
            pic = f["portrait"]
            source = positions[story_key(pic["source"])]
            sha = pic["sha"]
            if sha not in doc_photos.get(by_index[source], []) or not images.get(sha, {}).get("src"):
                raise ValueError("invalid portrait attachment")
            pic["source"] = source
        for row in f["prior"]:
            row[2] = positions[story_key(row[2])]
        if f.get("extra") and not clean_url(f["extra"][1]):
            raise ValueError("invalid supporting URL")
    return data


def _get(folder, name):
    p = folder / name
    return json.loads(p.read_bytes()) if p.is_file() and not p.is_symlink() else None


def render(con, folder, cases=None, logo=None, roots=()):
    folder = Path(folder)
    require_current(con)
    overview = stats(con)
    if overview["distinct_docs"] != overview["articles"]:
        raise ValueError("run index after syncing sources")
    by_doc, images, errors = _photos(con, folder, roots)
    matches = facts(con)
    prior = {
        doc for (doc,) in con.execute("SELECT DISTINCT doc FROM observations WHERE role='archive'")
    }
    external = {
        doc for (doc,) in con.execute("SELECT DISTINCT doc FROM receipts JOIN observations ON id=obs")
    }
    new = external - prior
    policies = defaultdict(Counter)
    for doc, label, amount in con.execute("""SELECT o.doc,a.policy,count(distinct family)
            FROM observations o JOIN assets a ON a.obs=o.id GROUP BY o.doc,a.policy"""):
        policies[doc][label] = amount
    docs, ids, positions, by_index = [], {}, {}, []
    details = {}
    refs = feed_links(con, folder)
    for row in con.execute("""SELECT a.id,a.title,a.url,a.host,a.role,a.published_at,
                   a.linked_images,a.aliases,o.first_seen,o.payload,o.id
                   FROM articles a JOIN observations o ON a.preferred=o.id
                   ORDER BY a.published_at DESC, a.id"""):
        doc, title, url, host, role, at, linked, aliases, seen, raw, obs = row
        idx = len(docs)
        positions[story_key(url)] = ids[doc] = idx
        by_index.append(doc)
        if role != "archive":
            record = json.loads(raw)
            extra = {
                k: record[k]
                for k in (
                    "object_date",
                    "object_id",
                    "published_raw",
                    "updated_raw",
                    "publisher",
                    "terms",
                    "sku",
                    "license_label",
                )
                if record.get(k)
            }
            if obs in refs:
                extra["references"] = refs[obs]
            if extra:
                details[idx] = extra
        docs.append(
            [
                title,
                clean_url(url),
                host,
                role,
                at,
                linked,
                aliases,
                seen[:10],
                matches.get(doc),
                by_doc.get(doc),
                policies.get(doc),
                int(doc in external),
            ]
        )
    context = claims_index(con)
    pairs = []
    counts, cross, live, linked_old = Counter(), Counter(), set(), set()
    for a, b, grade, raw in con.execute("SELECT * FROM links ORDER BY a,b"):
        evidence = json.loads(raw)
        tier = band(grade, evidence, matches[a], matches[b])
        if b in new and a in prior:
            a, b = b, a
        bridge = a in new and b in prior
        if bridge:
            cross[tier] += 1
            live.add(a)
            linked_old.add(b)
        counts[tier] += 1
        labels = bridge_claims(matches[a], matches[b], context)
        pairs.append(
            [
                ids[a],
                ids[b],
                tier,
                evidence["terms"],
                int(bridge),
                [[x["subject"], x["property"], x["target"], x["references"]] for x in labels] or None,
                evidence["file_sha256"],
            ]
        )
    direct = ((by_index[p[0]], by_index[p[1]]) for p in pairs if p[4])
    angles = comparisons(new, prior, matches, direct)
    for angle in angles:
        angle.update(a=ids[angle["a"]], b=ids[angle["b"]])
    overview.update(
        bridges=dict(cross),
        external=len(external),
        pairs=sum(cross.values()),
        live=len(live),
        older=len(linked_old),
        media=len(images),
        available=sum("src" in x for x in images.values()),
        bands=dict(counts),
    )
    overview["by_source"] = source_breakdown(con, live)
    comparison = _get(folder, "comparison.json")
    if comparison:
        comparison.pop("selected_item_ids", None)
    visual = _get(folder, "visual.json")
    if visual:
        visual["pairs"] = [
            p for p in visual["pairs"] if all(images.get(p[k], {}).get("src") for k in ("a", "b"))
        ]
    curated = _cases(cases, positions, images, by_doc, by_index)
    leads = prioritize(con, limit=32)
    for lead in leads["items"]:
        lead["pos"] = ids[lead["id"]]
    gaps = _get(folder, "gaps.json")
    scope = (
        dict(counts=gaps.get("discovery_evidence", {}), groups=gaps.get("host_scope_counts", {}))
        if gaps
        else None
    )
    payload = dict(
        angles=angles,
        scope=scope,
        leads=leads,
        docs=docs,
        detail=details,
        pairs=pairs,
        stats=overview,
        images=images,
        curated=curated,
        compare=comparison,
        visual=visual,
    )
    logo_tag = "TAPE"
    if logo:
        logo = Path(logo)
        if logo.stat().st_size > 500000 or logo.suffix.lower() != ".svg":
            raise ValueError("provide a small local SVG wordmark")
        src = base64.b64encode(logo.read_bytes()).decode()
        logo_tag = '<img alt="TAPE" src="data:image/svg+xml;base64,' + src + '">'
    compressed = gzip.compress(encode(payload).encode(), compresslevel=5, mtime=0)
    template = Path(__file__).with_name("board.html").read_text()
    page = template.replace("{{WORDMARK}}", logo_tag).replace(
        "{{DATA}}", base64.b64encode(compressed).decode()
    )
    return page, dict(
        articles=len(docs),
        stories=len(curated["stories"]),
        links=len(pairs),
        available=overview["available"],
        pictures=len(images),
        errors=errors,
    )
