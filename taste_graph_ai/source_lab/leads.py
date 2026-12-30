"""Prioritize bounded newsroom reading, independently of the publication queue."""

import json
import re
from collections import Counter
from datetime import timedelta

from .catalog import source_for
from .identity import instant, story_key, utcnow
from .vocabulary import mentions

HOURS = 48
CATEGORY = {
    "clothing": re.compile(
        "ファッション|シューズ|スニーカー|ブーツ|衣料|ジュエリー|服飾|時計|バッグ|ストリート|Tシャツ",
        re.I,
    ),
    "design": re.compile(
        "インテリア|家具|建築|デザイン展|空間デザイン|プロダクトデザイン|工芸|アート・カルチャー",
        re.I,
    ),
    "music": re.compile("レコード|音楽|アルバム|バンド|ヒップホップ|カセット|ラッパー", re.I),
}
DOCUMENT = re.compile(
    "回顧展|企画展|アーカイブ|exhibition|原画|ポスター|デザイン史|artwork|アートワーク", re.I
)
RELEASE = re.compile(
    "限定|コラボ|新作|発売|干支|ポップアップ|初公開|デビュー|発表|reveal|launch|debut", re.I
)
PROMO = re.compile("クーポン|割引|送料無料|%OFF|キャンペーン|福袋|抽選で|セール会場", re.I)


def prioritize(con, *, at=None, origins=None, limit=20):
    """Score actual titles and source tags. No traffic metric and no unseen URL guessing."""
    now = instant(at or utcnow())
    if now is None or not 1 <= limit <= 100:
        raise ValueError("require explicit timezone and a limit of 1–100")
    results = []
    details = {
        r[0]
        for r in con.execute(
            "SELECT DISTINCT doc FROM observations WHERE role IN ('release','brand')"
        )
    }
    processed = {story_key(r[0]) for r in con.execute("SELECT DISTINCT url FROM fetches")}
    stats = Counter()
    seen = set()
    rows = con.execute("""SELECT doc,origin,url,title,payload,published_at,last_seen FROM observations
        WHERE role IN ('release_index','brand_index','media') ORDER BY last_seen DESC,id""")
    for doc, origin, url, title, raw, published, captured in rows:
        if doc in seen or (origins is not None and origin not in origins):
            continue
        seen.add(doc)
        stats["unique_indexed"] += 1
        stamp = instant(published)
        if (
            not stamp
            or not timedelta(0) <= now - stamp <= timedelta(hours=HOURS)
            or stamp > instant(captured)
        ):
            stats["no_recent_timestamp"] += 1
            continue
        stats["recent"] += 1
        data = json.loads(raw)
        context = " ".join([title, *data.get("tags", [])])
        if PROMO.search(title):
            stats["sales_only_review"] += 1
            continue
        signals = mentions([("title", title)])
        names = sorted(
            t for t, (k, *_) in signals.items() if k in {"person", "series", "brand", "sku"}
        )
        motifs = sorted(t for t, (k, *_) in signals.items() if k == "motif")
        cats = [key for key, pattern in CATEGORY.items() if pattern.search(context)]
        if origin == "yanko" and not cats:
            cats = ["design"]
        if origin == "nike":
            cats.append("clothing")
        if not cats or not (names or motifs or DOCUMENT.search(title) or len(cats) > 1):
            stats["outside_focus"] += 1
            continue
        # Explain each ordinal point. Marketing terms alone never confer priority.
        why = {}
        if DOCUMENT.search(title):
            why["archive_material"] = 3
        if names:
            why["named_subject"] = 2
        if motifs:
            why["design_element"] = 2
        if len(cats) > 1:
            why["cross_category"] = 2
        if RELEASE.search(title):
            why["announcement"] = 1
        if not why:
            stats["outside_focus"] += 1
            continue
        try:
            fetchable = source_for(url).adapter == "story"
        except ValueError:
            fetchable = False
        status = (
            "read"
            if doc in details
            else "held"
            if story_key(url) in processed
            else "eligible"
            if fetchable
            else "reference"
        )
        key = story_key(url)
        publisher = "pr-" + key.split(".")[-1] if key.startswith("prtimes:") else origin
        results.append(
            dict(
                id=doc,
                title=title,
                url=url,
                published_at=published,
                origin=origin,
                score=sum(why.values()),
                signals=why,
                names=names,
                motifs=motifs,
                categories=cats,
                issuer=publisher,
                status=status,
            )
        )
    # Group by issuer and rotate so a flurry of nearly identical announcements
    # cannot fill the first reading pass. References are never fed to HTTP.
    ranked = sorted(results, key=lambda r: (r["score"], r["published_at"], r["id"]), reverse=True)
    order = Counter()
    for row in ranked:
        row["round"] = order[row["issuer"]] + 1
        order[row["issuer"]] += 1
    ranked.sort(key=lambda r: r["round"])
    stats["matched"] = len(ranked)
    return {"as_of": now.isoformat(), "hours": HOURS, "counts": dict(stats), "items": ranked[:limit]}


def to_read(leads, count):
    if not 0 <= count <= 4:
        raise ValueError("follow 0–4 original stories")
    used, urls = set(), []
    for row in leads["items"]:
        if len(urls) >= count:
            break
        if row["status"] == "eligible" and row["issuer"] not in used:
            used.add(row["issuer"])
            urls.append(row["url"])
    return urls
