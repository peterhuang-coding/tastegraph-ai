"""Offline research integration tests. No real traffic or production data."""

import base64
import json
import sqlite3
from datetime import datetime
from hashlib import sha256

import httpx
import pytest

from taste_graph_ai.source_lab import adapters, graph, transport
from taste_graph_ai.source_lab.__main__ import main, replay
from taste_graph_ai.source_lab.assets import asset_family, inspect_image, save_original
from taste_graph_ai.source_lab.catalog import source_for
from taste_graph_ai.source_lab.collector import collect, ingest_response
from taste_graph_ai.source_lab.frontier import balanced, comparison
from taste_graph_ai.source_lab.identity import clean_url, story_key
from taste_graph_ai.source_lab.store import (
    lab,
    observe,
    production_readonly,
    register_check,
    stats,
)
from taste_graph_ai.source_lab.transport import Reader, Response, Unavailable
from taste_graph_ai.source_lab.vocabulary import mentions

AT = "2026-01-10T16:00:00+08:00"
OLD = "2026-01-01T00:00:00+00:00"
NOW = datetime.fromisoformat(AT)
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
FEED = b"""<rss version="2.0"><channel><title>Design</title>
<item><title>One</title><link>https://www.yankodesign.com/example/one/</link></item>
<item><title>Outside</title><link>https://other.example/a</link></item></channel></rss>"""


def test_identity_keeps_real_differences():
    assert clean_url("https://Example.org/Shoe?utm_source=a&n=8#x") == "https://example.org/Shoe?n=8"
    assert clean_url("https://e.org/S") != clean_url("https://e.org/s")
    assert story_key("https://prtimes.jp/main/html/rd/p/00012.00022.html") == story_key(
        "https://prtimes.com/main/html/rd/p/00012.00022.html"
    )
    assert story_key("https://prtimes.jp/misc") != story_key("https://prtimes.com/misc")
    for raw in [
        None,
        "",
        "file:///tmp/a",
        "https://xx:4444/",
        "https://me@xx.org/",
        "https://example.org\\@host/",
        "https://[garbage",
        "javascript:alert(1)",
    ]:
        assert clean_url(raw) == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://about.puma.com/secret",
        "https://about.nike.com.fake/",
        "https://prtimes.com/",
        "https://www.fastretailing.com/admin",
        "wd:Q0",
        "cma:",
        "file:///abc",
    ],
)
def test_no_open_url_adapter(url):
    with pytest.raises(ValueError):
        source_for(url)


def test_ambiguous_names():
    def terms(s):
        return set(mentions([("title", s)]))

    assert "磁带" not in terms("A Bottega Veneta Cassette bag")
    assert "磁带" not in terms("Cassette facade with aluminum panels")
    assert "磁带" in terms("Cassette player for analog music")
    assert "GU" not in terms("Guitar for a Gucci installation")
    assert "New Era" not in terms("A new era of basketball")
    assert {"New Era"} <= terms("New Era 59FIFTY cap")


def test_sqlite_never_adopts_existing_unrelated_db(tmp_path):
    path = tmp_path / "lab.sqlite3"
    with sqlite3.connect(path) as con:
        con.execute("create table main_data(a text)")
    before = path.read_bytes()
    with pytest.raises(ValueError), lab(tmp_path):
        pass
    with production_readonly(path) as con, pytest.raises(sqlite3.OperationalError):
        con.execute("insert into main_data values ('x')")
    assert path.read_bytes() == before


def test_observation_replay_dates_and_terms(tmp_path):
    with lab(tmp_path) as c:
        row = dict(
            url="https://a.example/page",
            title="PUMA x JJJJound",
            role="archive",
            published_at="2026-12-01T00:00:00Z",
        )
        a = observe(c, "a", AT, row)
        assert observe(c, "a", OLD, row) == a
        assert stats(c)["observations"] == 1
        b = observe(c, "b", AT, dict(row, url="https://b.example/page", role="brand"))
        observe(c, "c", AT, dict(row, url="https://c.example/page", title="PUMA style"))
        observe(c, "b", AT, dict(row, url="https://b.example/page?utm_medium=x", role="signal"))
        graph.rebuild(c)
        result = graph.explain(c, a)
        assert result["start"]["published_at"] is None
        assert len(result["related"]) == 1
        (link,) = result["related"]
        assert link["id"] == b and link["role"] == "brand" and link["aliases"] == 2
        assert link["grade"] == "co_mention" and link["evidence"]["same_title"]
        assert not link["evidence"]["same_authority"]
        assert graph.lookup(c, "%' OR 1=1 --") == []
        assert len(graph.lookup(c, "PUMA × JJJJound")) == 2
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_shared_bytes_require_verified_digest(tmp_path):
    with lab(tmp_path) as c:
        ids = []
        for i in range(2):
            url = f"https://photos.example/{i}"
            ids.append(
                observe(
                    c,
                    "test",
                    AT,
                    dict(
                        url=f"https://{i}.example/",
                        role="archive",
                        title=f"Untitled {i}",
                        images=[{"url": url}],
                    ),
                )
            )
            register_check(c, url, AT, inspect_image(PNG, "image/png"))
        graph.rebuild(c)
        (link,) = graph.explain(c, ids[0])["related"]
        assert link["grade"] == "same_file"
        assert link["evidence"]["file_sha256"] == [sha256(PNG).hexdigest()]


def test_museum_cc0_binding():
    work = {
        "title": "Object",
        "creation_date": "500s",
        "url": "https://www.clevelandart.org/art/1.2",
        "share_license_status": "CC0",
        "accession_number": "1.2",
        "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/1.2/1.2_web.jpg"}},
    }
    rows = [
        work,
        dict(work, share_license_status="Copyright"),
        dict(work, accession_number="1.3"),
        dict(work, url="https://other.example/1.2"),
    ]
    (r,) = adapters.extract(source_for("cma:sheep"), json.dumps({"data": rows}).encode())
    assert r["object_date"] == "500s" and r["policy"] == "cc0" and not r["published_at"]


def test_wikidata_keeps_limits_not_unqualified_edges():
    value = {
        "mainsnak": {"datavalue": {"value": {"id": "Q2"}}},
        "qualifiers": {"P582": [{"datavalue": {"value": {"time": "+1990-01-01"}}}]},
    }
    doc = {"id": "Q1", "claims": {"P749": [value, dict(value, rank="deprecated")]}}
    data = json.dumps({"entities": {"Q1": doc}}).encode()
    (row,) = adapters.extract(source_for("wd:Q1"), data)
    (rel,) = row["relations"]
    assert rel["end"] and not rel["references"] and rel["target"] == "Q2"


def test_release_body_binds_images_to_issuer_and_item():
    cdn = "https://prcdn.freetls.fastly.net/release_image/"
    link = cdn + "12/34/one.jpg?width=900"
    html = f"""<html><head><meta property="og:title" content="A jacket"></head>
        <body><article><h1>A jacket</h1><figure><img src="{link}"><figcaption>side</figcaption>
        </figure><figure><img src="{cdn}22/34/wrong.jpg"></figure>
        <figure><img src="{cdn}12/44/related.jpg"></figure></article>
        <img src="{cdn}12/34/footer.jpg"></body></html>"""
    source = source_for("https://prtimes.jp/main/html/rd/p/000034.00012.html")
    (article,) = adapters.extract(source, html.encode())
    (image,) = article["images"]
    assert image["url"] == link and image["caption"] == "side"
    assert asset_family(link) == asset_family(link.replace("900", "800"))
    assert asset_family("https://example.org/?id=2") != asset_family("https://example.org/?id=1")


def test_verified_bytes_not_mime_and_hash_alone(tmp_path):
    info = inspect_image(PNG, "image/png")
    with pytest.raises(Unavailable):
        inspect_image(PNG, "image/jpeg")
    with pytest.raises(OSError):
        inspect_image(b"<html>invalid</html>", "image/jpeg")
    path = save_original(tmp_path, info, PNG)
    assert save_original(tmp_path, info, PNG) == path
    path.write_bytes(b"unexpected")
    with pytest.raises(Unavailable):
        save_original(tmp_path, info, PNG)


def local_reader(monkeypatch, handler, budget=3, address="8.8.8.8"):
    now = [0]
    monkeypatch.setattr(
        transport.socket, "getaddrinfo", lambda *a, **kw: [(None, None, None, None, (address, 443))]
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Reader(
        {"www.yankodesign.com"},
        budget=budget,
        client=client,
        clock=lambda: now[0],
        sleep=lambda t: now.__setitem__(0, now[0] + t),
    )


@pytest.mark.parametrize(
    "code,body", [(403, b""), (200, b"User-agent: *\nDisallow: /feed/"), (301, b"")]
)
def test_robots_first_failure_cached_no_retry(monkeypatch, tmp_path, code, body):
    def handle(req):
        assert req.url.path == "/robots.txt"
        return httpx.Response(code, content=body, headers={"content-type": "text/plain"})

    r = local_reader(monkeypatch, handle)
    with lab(tmp_path) as c:
        a = collect(c, tmp_path, ["yanko"], reader=r)
        assert a["sources"][0]["status"] == "error"
        b = collect(c, tmp_path, ["yanko"], reader=r, refresh=True)
        assert b["sources"][0]["status"] == "held_after_error"
        assert len(r.log) == 1 and stats(c)["observations"] == 0


def test_304_replay_offline_and_detect_corruption(monkeypatch, tmp_path):
    source = source_for("yanko")

    def handle(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        assert req.headers["If-None-Match"] == '"first"'
        return httpx.Response(304)

    r = local_reader(monkeypatch, handle)
    with lab(tmp_path) as c:
        raw = Response(source.url, OLD, 200, FEED, "application/rss+xml", '"first"')
        for i in range(2):
            assert ingest_response(c, tmp_path, source, raw)["items"] == 1
        assert collect(c, tmp_path, ["yanko"], reader=r)["sources"][0]["status"] == "cached"
        assert not r.log
        assert (
            collect(c, tmp_path, ["yanko"], refresh=True, reader=r)["sources"][0]["status"]
            == "not_modified"
        )
        assert len(r.log) == 2 and r.clock() >= 6
        assert stats(c)["observations"] == 1
        assert replay(c, tmp_path)["changed"] == 0
        (tmp_path / "snapshots" / sha256(FEED).hexdigest()).write_bytes(b"corruption")
        with pytest.raises(ValueError):
            replay(c, tmp_path)


def test_local_hosts_budgets_and_payload_fail_closed(monkeypatch, tmp_path):
    url = source_for("yanko").url
    r = local_reader(monkeypatch, lambda r: pytest.fail("network"), address="127.0.0.1")
    with pytest.raises(Unavailable):
        r.get(url)
    with pytest.raises(ValueError):
        Reader({"example.org"}, budget=41)
    r = local_reader(
        monkeypatch,
        lambda req: httpx.Response(404)
        if req.url.path == "/robots.txt"
        else httpx.Response(200, content=b"12345"),
        budget=2,
    )
    with pytest.raises(Unavailable):
        r.get(url, limit=4)
    assert r.budget == 0 and "www.yankodesign.com" in r.blocked
    with lab(tmp_path) as c, pytest.raises(ValueError):
        collect(c, tmp_path, [], images=8, press_images=3)


def test_balanced_frontier_dry_run():
    con = sqlite3.connect(":memory:")
    con.executescript("""CREATE TABLE sources(id,url,status);
        CREATE TABLE images(id);
        CREATE TABLE ingestion_items(id,source_id,page_url,image_url,alt_text,
          attempt_count,status,created_at);""")
    con.executemany(
        "INSERT INTO sources VALUES(?,?,?)",
        [
            ("a", "https://a.example/", "approved"),
            ("b", "https://b.example/", "approved"),
            ("c", "https://c.example/", "pending"),
        ],
    )

    def add(i, sid, seen, url=None, tries=0):
        con.execute(
            "INSERT INTO ingestion_items VALUES (?,?,?,?,?,?,?,?)",
            (
                str(i),
                sid,
                f"https://{sid}.example/p/{i % 2}",
                url or f"https://cdn.example/a{i}.jpg",
                "",
                tries,
                "discovered",
                seen,
            ),
        )

    for i in range(10):
        add(i, "a" if i % 3 else "b", AT if i < 5 else OLD)
    add(10, "c", AT)
    add(11, "a", AT, "https://cdn.example/C.jpg?image=1")
    add(12, "a", AT, "https://cdn.example/C.jpg?image=2")
    add(13, "a", AT, "https://cdn.example/retry.jpg", 2)
    add(14, "a", AT, "https://cdn.example/retry.jpg", 1)
    add(15, "a", AT, "https://cdn.example/a6.jpg")
    amount = con.total_changes
    result = comparison(con, 5, NOW)
    assert result["balanced"]["recent_48h"] == 3
    assert len(result["balanced"]["hosts"]) == 2
    assert set(result["selected_item_ids"]).isdisjoint({"10", "11", "12", "13", "14", "15"})
    assert result["filters"]["ambiguous_legacy_keys"] == 1
    assert result["filters"]["attempt_exhausted_keys"] == 1
    assert result["filters"]["available_recent"] == 5
    assert len(balanced(con, 400, NOW).rows) == 10
    assert con.total_changes == amount
    with pytest.raises(ValueError):
        balanced(con, 401, NOW)


def test_empty_image_audit_cli(tmp_path):
    with lab(tmp_path):
        pass
    assert main(["--work", str(tmp_path), "audit-images", "--media-root", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "visual.json").read_bytes())["images"] == 0


def test_exclude_recommendations_before_page_cap_and_preserve_links():
    from bs4 import BeautifulSoup

    from taste_graph_ai.source_lab.scope import focus_images

    url = "https://style.example/food"
    html = """<body><header><img src="mark"></header><main><article>
        <div class="related-stories"><a href="/unrelated"><img src="bad"></a></div>
        <h1>Scene</h1><a href="/hero.jpg"><img src="lead"></a>
        <aside><img src="ad"></aside>
        <a href="/article"><h2>Next</h2><img src="other"></a>
        <figure><img src="body"></figure></article></main></body>"""
    tree = BeautifulSoup(html, "html.parser")
    items, report = focus_images(tree, True, url, url)
    assert [i["src"] for i in items] == ["lead", "body"]
    assert tree.select_one('a[href="/unrelated"] img')["src"] == "bad"
    assert report["excluded"] == {
        "outside_item": 1,
        "recommendations": 1,
        "other_story_card": 1,
        "page_furniture": 1,
    }


def test_missing_source_diagnostics_never_backfill():
    from taste_graph_ai.source_lab.gaps import audit

    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE sources(id,url,status);
        INSERT INTO sources VALUES('s1','https://design.example/a','approved'),('s2','https://design.example/b','pending');
        CREATE TABLE ingestion_items(id,page_url,status,source_id);
        INSERT INTO ingestion_items VALUES(1,'https://design.example/x','discovered',null),
          (2,'https://design.example/y','failed',''),(3,'https://archive.example/x','discovered',NULL),
          (4,'https://design.example/z','discovered',null),(5,'https://design.example/i','downloaded',null);
        CREATE TABLE image_provenance(ingestion_item_id,page_url,discovery_url);
        INSERT INTO image_provenance VALUES(1,'https://design.example/x','https://design.example/a'),
          (1,'https://design.example/x','https://design.example/a'),
          (2,'https://design.example/y','https://design.example/a'),
          (2,'https://design.example/y','https://design.example/b'),
          (4,'https://design.example/wrong','https://design.example/a');
        CREATE TABLE images(page_url,source_id);
        PRAGMA query_only=ON;
    """)
    r = audit(con)
    assert r["queue_unknown"] == 4 and r["changes"] == 0
    assert r["discovery_evidence"] == dict(
        review_only_approved=1, conflicting_referrers=1, no_registered_site=1, no_precise_referrer=1
    )
    assert r["possible_approved_referrer"] == {"s1": 1}
    con.close()


@pytest.mark.parametrize(
    "valid,credit,label,templates",
    [
        (True, "A. Photo", "CC BY-SA 4.0", 1),
        (False, "", "CC BY-SA 4.0", 1),
        (False, "A. Photo", "CC BY 4.0", 1),
        (False, "A. Photo", "CC BY-SA 4.0", 2),
    ],
)
def test_commons_requires_exact_original_and_single_license(valid, credit, label, templates):
    source = source_for("https://commons.wikimedia.org/wiki/File:Photo.jpg")
    license_url = "https://creativecommons.org/licenses/by-sa/4.0"
    info = f"""<span class="licensetpl"><i class="licensetpl_short">{label}</i>
       <i class="licensetpl_link">{license_url}</i></span>"""
    body = f"""<h1 id="firstHeading">File:Photo.jpg</h1>
        <div class="fullImageLink"><a href="https://upload.wikimedia.org/wikipedia/commons/a/ae/Photo.jpg"></a></div>
        <table><tr><td id="fileinfotpl_aut"></td><td>{credit}</td></tr></table>{info * templates}"""
    (parsed,) = adapters.extract(source, body.encode())
    assert bool(parsed["images"]) == valid
    if valid:
        assert parsed["images"][0]["credit"] == credit
        assert parsed["images"][0]["license_url"] == license_url
    with pytest.raises(ValueError):
        adapters.extract(source, body.replace("ae/Photo", "ae/Wrong").encode())


@pytest.mark.parametrize("budget,expected", [(2, 0), (3, 0), (4, 1)])
def test_follow_shares_robots_budget_and_preserves_paragraph_proof(
    tmp_path, monkeypatch, budget, expected
):
    from taste_graph_ai.source_lab.identity import utcnow
    from taste_graph_ai.source_lab.leads import prioritize

    item = "https://prtimes.com/main/html/rd/p/000001.000004.html"
    release_title = "音楽アートワークの企画展"
    payload = f"""<urlset xmlns:n="urn:news"><url><loc>{item}</loc><n:news>
         <n:title>{release_title}</n:title><n:publication_date>{utcnow()}</n:publication_date>
         <n:keywords>音楽,Tシャツ</n:keywords></n:news></url>
         <url><loc>https://other.example/path</loc><n:news><n:title>bad</n:title></n:news></url>
         </urlset>"""

    def handle(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if str(req.url) == source_for("pr-news").url:
            return httpx.Response(200, content=payload.encode(), headers={"content-type": "text/xml"})
        assert str(req.url) == item
        feed = f"""<html><head><meta property="og:title" content="{release_title}"></head>
             <body><article><h1>{release_title}</h1><p>{"x" * 720}</p><p>Vivienne Westwood</p>
             <p>会社概要</p><p>Nike</p></article></body></html>"""
        return httpx.Response(200, content=feed.encode(), headers={"content-type": "text/html"})

    reader = local_reader(monkeypatch, handle, budget)
    reader.hosts = frozenset(["prtimes.jp", "prtimes.com"])
    with lab(tmp_path) as c:
        result = collect(c, tmp_path, ["pr-news"], reader=reader, follow=1)
        assert result["follow"]["selected"] == [item]
        assert len(reader.log) == 2 + 2 * expected
        assert result["sources"][-1]["status"] == ("parsed" if expected else "budget_deferred")
        assert replay(c, tmp_path)["changed"] == 0
        graph.rebuild(c, tmp_path)
        assert prioritize(c)["counts"]["matched"] == 1
        assert prioritize(c, at=OLD)["counts"]["matched"] == 0
        assert stats(c)["articles"] == 1
        terms = dict(c.execute("select term,field from mentions"))
        if expected:
            assert terms["Vivienne Westwood"] == "article/p[2]" and "Nike" not in terms
            last = c.execute("select raw_name from fetches order by id desc limit 1").fetchone()[0]
            (tmp_path / "snapshots" / last).write_bytes(b"changed")
            with pytest.raises(ValueError, match="snapshot"):
                graph.rebuild(c, tmp_path)
            assert dict(c.execute("select term,field from mentions")) == terms
        else:
            assert "Vivienne Westwood" not in terms


def test_feed_photos_bound_to_exact_article_and_never_rehosted(monkeypatch, tmp_path):
    from taste_graph_ai.source_lab.assets import feed_media_matches, inspect_response

    source = source_for("yanko")
    article = "https://www.yankodesign.com/2026/02/03/radio/"
    url = "https://www.yankodesign.com/images/design_news/2026/02/radio/desk.png"
    wrong = url.replace("/radio/", "/other/")
    assert feed_media_matches(article + "?utm_source=rss", url)
    for excluded in (
        wrong,
        url + "?o=a",
        url.replace("/02/", "/01/"),
        url.replace("desk", "../desk"),
        url.replace("www.", "cdn."),
    ):
        assert not feed_media_matches(article, excluded)
    with pytest.raises(Unavailable):
        inspect_response(PNG, "")
    xml = f"""<rss version="2.0"><channel><title>Test</title><item>
       <title>Music Player</title><link>{article}</link><description><![CDATA[
       <img src="{wrong}"><img src="{url}">]]></description></item></channel></rss>"""

    def handle(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        assert str(req.url) == url
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    reader = local_reader(monkeypatch, handle)
    with lab(tmp_path) as c:
        ingest_response(
            c, tmp_path, source, Response(source.url, AT, 200, xml.encode(), "application/rss+xml")
        )
        with pytest.raises(ValueError):
            collect(c, tmp_path, [], feed_images=1, reader=reader)
        with pytest.raises(ValueError):
            collect(c, tmp_path, [], media_for=article, feed_images=5, press_images=6, reader=reader)
        empty = collect(c, tmp_path, [], media_for=article + "other", feed_images=2, reader=reader)
        assert not empty["images"] and not reader.log
        result = collect(c, tmp_path, [], media_for=article, feed_images=2, reader=reader)
        (one,) = result["images"]
        assert one["status"] == "verified" and one["stored"] is False
        assert one["sha256"] == sha256(PNG).hexdigest() and not (tmp_path / "originals").exists()
        assert len(reader.log) == 2
        again = collect(c, tmp_path, [], media_for=article, feed_images=2, reader=reader)
        assert again["images"] == [] and len(reader.log) == 2


def test_compare_cross_category_evidence_does_not_invent_links(tmp_path):
    from taste_graph_ai.source_lab.bridges import compare_sources

    with lab(tmp_path) as c:
        source = source_for("yanko")
        feed = FEED.replace(b">One<", b">Physical controls on a music player<")
        ingest_response(
            c, tmp_path, source, Response(source.url, AT, 200, feed, "application/rss+xml")
        )
        observe(
            c,
            "archive",
            OLD,
            dict(
                url="https://style.example/purse", role="archive", title="A purse shaped like an iPod"
            ),
        )
        observe(
            c,
            "archive",
            OLD,
            dict(url="https://style.example/app", role="archive", title="An iPod App"),
        )
        graph.rebuild(c, tmp_path)
        result = compare_sources(c)
        assert not result["pairs"]
        (contrast,) = result["editorial_comparisons"]
        assert contrast["right"] == {"iPod": "ipod", "手袋": "purse"}
        assert contrast["left"]["音乐播放器"] == "music player"
        assert c.execute("select count(*) from links").fetchone()[0] == 1


def test_co_mentions_without_two_independent_actors_are_not_strong():
    from taste_graph_ai.source_lab.bridges import band

    def factor(a, b, grade="co_mention"):
        left = {k: ("brand", "title", "") for k in a}
        right = {k: ("brand", "title", "") for k in b}
        return band(grade, {"terms": left.keys() & right.keys(), "same_title": False}, left, right)

    assert factor(["PUMA", "JJJJound"], ["PUMA", "JJJJound"]) == "two_headlines"
    assert factor(["PUMA", "JJJJound", "Sony"], ["PUMA", "JJJJound"]) == "background"
    assert factor(["Nike", "Nike SB"], ["Nike", "Nike SB"]) == "background"
    assert factor(["PUMA"], ["PUMA"], "same_file") == "same_bytes"


def test_board_rejects_unverified_images_and_escapes_payload(tmp_path):
    from taste_graph_ai.source_lab.board import render

    with lab(tmp_path) as c:
        payload = "</script><script>alert(1234)</script>"
        doc = observe(
            c, "archive", AT, dict(role="archive", title=payload, url="https://style.example/story")
        )
        graph.rebuild(c, tmp_path)
        root = tmp_path / "safe"
        root.mkdir()
        photo = tmp_path / "outside.png"
        photo.write_bytes(PNG)
        h = sha256(PNG).hexdigest()
        c.execute(
            "insert into local_photos values (?,?,?,?,?,?,?,?,?,?)",
            (doc, "https://style.example/x.png", h, 1, 1, len(PNG), str(photo), "", "", AT),
        )
        with pytest.raises(ValueError, match="index"):
            render(c, tmp_path, roots=[root])
        graph.rebuild(c, tmp_path)
        content, results = render(c, tmp_path, roots=[root])
        assert results["available"] == 0 and results["errors"] == {"ValueError": 1}
        assert payload not in content and str(photo) not in content
        assert "connect-src 'none'" in content and "{{DATA}}" not in content
        _, results = render(c, tmp_path, roots=[tmp_path])
        assert results["available"] == 1
        photo.write_bytes(b"changed")
        _, results = render(c, tmp_path, roots=[tmp_path])
        assert results["available"] == 0


def test_review_copy_requires_named_article_and_reference_never_fetches_external(
    monkeypatch, tmp_path
):
    from taste_graph_ai.source_lab.citations import feed_links

    key = "https://www.yankodesign.com/2026/12/10/trolley/"
    file = "https://www.yankodesign.com/images/design_news/2026/12/trolley/cart.png"
    xml = f"""<rss xmlns:c="urn:content" version="2.0"><channel><title>Desk</title><item>
        <title>Shopping cart chair</title><link>{key}</link><c:encoded><![CDATA[
        <a href="https://maker.example/design/">Maker</a>
        <a href="https://maker.example/design/">See here</a>
        <a href="https://www.instagram.com/example">Profile</a>
        <a href="https://shop.example/page?ref=unknown">Affiliate</a>
        <a href="http://other.example/invalid">Other</a>
        <img src="{file}">]]></c:encoded></item></channel></rss>"""

    def get(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        assert str(req.url) == file
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    source = source_for("yanko")
    reader = local_reader(monkeypatch, get)
    with lab(tmp_path) as c:
        ingest_response(
            c, tmp_path, source, Response(source.url, AT, 200, xml.encode(), "application/rss+xml")
        )
        graph.rebuild(c, tmp_path)
        (refs,) = feed_links(c, tmp_path).values()
        assert refs == [
            {"label": "Maker", "url": "https://maker.example/design/", "host": "maker.example"}
        ]
        with pytest.raises(ValueError):
            collect(c, tmp_path, [], review_copies=True, reader=reader, feed_images=4)
        assert not reader.log
        result = collect(
            c, tmp_path, [], review_copies=True, reader=reader, feed_images=4, media_for=key
        )
        (one,) = result["images"]
        assert one["review_only"] and one["stored"] and one["policy"] == "lead_only"
        p = tmp_path / "private-review" / (one["sha256"] + ".png")
        assert p.read_bytes() == PNG
        assert p.stat().st_mode & 0o077 == 0
        assert len(reader.log) == 2
        (tmp_path / "snapshots" / sha256(xml.encode()).hexdigest()).write_bytes(b"changed")
        with pytest.raises(ValueError, match="snapshot"):
            feed_links(c, tmp_path)


def test_index_invalidated_existing_url(tmp_path):
    """A corrected headline must invalidate edges even at constant document count."""
    with lab(tmp_path) as c:
        row = dict(url="https://style.example/story", title="PUMA x JJJJound", role="archive")
        doc = observe(c, "archive", OLD, row)
        graph.rebuild(c, tmp_path)
        graph.require_current(c)
        assert observe(c, "archive", AT, dict(row, title="ASICS x Kiko Kostadinov")) == doc
        counts = stats(c)
        assert counts["articles"] == counts["distinct_docs"] == 1
        assert counts["observations"] == 2
        with pytest.raises(ValueError, match="index"):
            graph.require_current(c)
        graph.rebuild(c, tmp_path)
        graph.require_current(c)
        assert c.execute("SELECT title FROM articles WHERE id=?", (doc,)).fetchone()[0] == (
            "ASICS x Kiko Kostadinov"
        )
