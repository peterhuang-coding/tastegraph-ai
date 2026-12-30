"""Offline crawler fixtures and isolated SQLite regressions (no network/model calls)."""
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


crawl = load_script("crawl_loop_6h")
ingest = load_script("daily_ingestion")
migrations = load_script("migrations")

HTML = """<html><head><title>A chair study</title>
<link rel="canonical" href="/works/chair-study">
<meta name="author" content="Page editor"><meta property="og:type" content="article">
<meta property="article:published_time" content="2026-09-10">
</head><body><header><img src="/static/site-logo.png" alt="Site logo" width="200"></header>
<article><img src="/media/unlabelled.jpg" alt="" width="800">
<figure><img src="/media/chair.jpg" alt="Oak chair in the studio" width="800" data-credit="Photographer A">
<figcaption>Chair study, photographed by Photographer A.</figcaption></figure>
<img src="relative-study.jpg" alt="An independent study" width="800">
<img src="/media/catalog/product-hero.jpg" alt="A product study" width="800">
<img src="/media/logo-design.jpg" alt="Identity design work" width="800">
<a href="/works/next-study">Next study</a></article></body></html>"""


def fixture_fetch(monkeypatch, html=HTML):
    client = SimpleNamespace(get=lambda url: SimpleNamespace(
        status_code=200, text=html, url="https://design.example/works/chair-study?ref=home"))
    monkeypatch.setattr(crawl, "_get_http", lambda: client)
    monkeypatch.setattr(crawl, "_rotate_ua", lambda: None)
    return crawl.fetch_page("https://design.example/redirect")


def run_one_cycle(monkeypatch, tmp_path, seeds, queue, metadata):
    monkeypatch.setattr(crawl, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(crawl, "SHARED_DEDUP_FILE", tmp_path / "dedup.json")
    monkeypatch.setattr(crawl, "DISCOVERY_QUEUE_FILE", tmp_path / "queue.json")
    monkeypatch.setattr(crawl, "load_seeds", lambda: seeds)
    monkeypatch.setattr(crawl, "load_discovery_queue", lambda: queue)
    monkeypatch.setattr(crawl.RateLimiter, "wait", lambda self, domain: None)
    monkeypatch.setattr(crawl, "_shutdown", False)
    fetched = []

    def fetch(url):
        fetched.append(url)
        crawl._shutdown = True
        return metadata

    monkeypatch.setattr(crawl, "fetch_page", fetch)
    monkeypatch.setattr(sys, "argv", ["crawl", "--duration-hours", "0.01"])
    assert crawl.main() == 0
    records = [json.loads(line) for p in tmp_path.glob("loop_*/output.jsonl")
               for line in p.read_text().splitlines()]
    return fetched, records, json.loads((tmp_path / "queue.json").read_text())


def test_fixture_keeps_explicit_image_context_and_canonical_page(monkeypatch):
    meta = fixture_fetch(monkeypatch)
    chair = next(im for im in meta["images"] if im["src"].endswith("chair.jpg"))
    assert chair.get("caption") == "Chair study, photographed by Photographer A."
    assert chair.get("image_author") == "Photographer A"
    assert meta.get("page_url") == "https://design.example/works/chair-study?ref=home"
    assert meta.get("canonical_url") == "https://design.example/works/chair-study"
    assert meta.get("page_kind") == "detail"
    assert meta.get("page_published_at") == "2026-09-10"
    assert not chair.get("original_date_text")  # Publication is not a photo/object date.


def test_fixture_excludes_chrome_without_excluding_editorial_products(monkeypatch):
    meta = fixture_fetch(monkeypatch)
    urls = [im["src"] for im in meta["images"]]
    assert not any("site-logo" in url for url in urls)
    assert "https://design.example/works/relative-study.jpg" in urls
    assert any("product-hero" in url for url in urls)
    assert any("logo-design" in url for url in urls)


def test_main_retains_each_images_own_alt_beyond_first_five(monkeypatch, tmp_path):
    images = [{"src": f"https://media.example/{i}.jpg", "alt": "" if i == 0 else f"Image {i}"}
              for i in range(8)]
    metadata = {"images": images, "alt_texts": ["wrong filtered alt"], "child_links": [],
                "canonical_url": "https://design.example/works/one", "page_kind": "detail"}
    _, records, _ = run_one_cycle(monkeypatch, tmp_path,
        [{"url": "https://design.example/works/one", "_seed": True}], [], metadata)
    assert [im["alt"] for im in records[0]["images"]] == [im["alt"] for im in images]
    assert records[0].get("canonical_url") == metadata["canonical_url"]


def test_queued_details_precede_homepage_refresh_and_unprocessed_queue_survives(monkeypatch, tmp_path):
    home = {"url": "https://design.example/", "_seed": True}
    queued = [{"url": f"https://design.example/works/{slug}", "parent_url": home["url"]}
              for slug in ("one", "two")]
    fetched, _, remaining = run_one_cycle(monkeypatch, tmp_path, [home], queued,
                                         {"images": [], "child_links": []})
    assert fetched == [queued[0]["url"]]
    assert queued[1]["url"] in [item["url"] for item in remaining]


@pytest.fixture
def con(tmp_path):
    db = sqlite3.connect(tmp_path / "fixture.db")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""CREATE TABLE sources (id TEXT PRIMARY KEY, url TEXT);
    CREATE TABLE images (id TEXT PRIMARY KEY, source_id TEXT REFERENCES sources(id),
      url TEXT, page_url TEXT, local_path TEXT, thumbnail_path TEXT, keywords_json TEXT,
      graph_score REAL, visual_score REAL, final_score REAL, status TEXT, created_at TEXT,
      content_hash TEXT);
    CREATE TABLE daily_packs (id TEXT PRIMARY KEY);""")
    assert not [m for m in migrations.apply_migrations(db) if m["status"] == "failed"]
    db.execute("INSERT INTO sources VALUES ('source-design', 'https://www.design.example/archive')")
    db.commit()
    yield db
    db.close()


def persist_record(con, tmp_path, monkeypatch, record):
    loop = tmp_path / "loop-fixture"
    loop.mkdir(exist_ok=True)
    (loop / "output.jsonl").write_text(json.dumps(record) + "\n")
    monkeypatch.setattr(ingest, "RUNS_DIR", tmp_path)
    return ingest.stage_persist(con, con.execute("SELECT id,url FROM sources").fetchall(),
                                {"id": "run-fixture"}, [str(loop)], {})


def test_source_resolution_uses_domain_without_url_prefix_spoofing():
    sources = [("generic", "https://www.design.example/archive"),
               ("work", "https://design.example/works")]
    assert ingest.resolve_source("https://design.example/works/chair", sources) == "work"
    assert ingest.resolve_source("http://design.example/article/chair", sources) is None
    assert ingest.resolve_source("https://design.example/article/chair", sources[:1]) == "generic"
    assert ingest.resolve_source("https://www.design.example.evil.test/archive", sources) is None
    assert ingest.resolve_source("https://unknown.example/chair", sources) is None


def test_persist_provenance_before_download_is_additive_and_never_invents_dates(con, tmp_path, monkeypatch):
    record = {"status": "fetched", "url": "https://design.example/works/chair?ref=home",
        "parent_url": "https://design.example/", "canonical_url": "https://design.example/works/chair",
        "page_kind": "detail", "page_title": "Chair study", "page_author": "Page editor",
        "page_published_at": "2026-09-10", "collected_at": "2026-09-12T12:00:00Z",
        "images": [{"url": "https://media.example/1995/product.jpg", "alt": "Chair study",
                    "caption": "Studio view", "image_author": "Photographer A"}]}
    assert persist_record(con, tmp_path, monkeypatch, record)["discovered"] == 1
    assert persist_record(con, tmp_path, monkeypatch, record)["discovered"] == 0
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "image_provenance" in tables
    cur = con.execute("SELECT * FROM image_provenance")
    rows = [dict(zip([c[0] for c in cur.description], row)) for row in cur]
    assert len(rows) == 1
    row = rows[0]
    assert row["source_id"] == "source-design"
    assert row["discovery_url"] == "https://design.example/"
    assert row["canonical_url"] == record["canonical_url"]
    assert row["alt_text"] == "Chair study" and row["caption"] == "Studio view"
    assert row["page_published_at"] == "2026-09-10"
    assert row["original_date_text"] == row["date_evidence"] == ""
    assert con.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 0


def test_legacy_unpaired_alts_are_not_reassigned_and_product_media_survives(con, tmp_path, monkeypatch):
    record = {"status": "fetched", "url": "https://design.example/works/chair",
        "image_urls": ["https://media.example/site-logo.png", "https://media.example/product-hero.jpg",
                       "https://media.example/logo-design.jpg"], "alt_texts": ["Someone else's alt"]}
    out = persist_record(con, tmp_path, monkeypatch, record)
    assert out["discovered"] == 2
    assert con.execute("SELECT DISTINCT alt_text FROM ingestion_items").fetchall() == [("",)]


def test_stage_download_finishes_job_but_does_not_mark_full_daily_job_succeeded(con, tmp_path, monkeypatch):
    db_path = Path(con.execute("PRAGMA database_list").fetchone()[2])
    monkeypatch.setattr(ingest, "DB_PATH", db_path)
    monkeypatch.setattr(ingest, "BASE_DIR", tmp_path)
    monkeypatch.setattr(ingest, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(ingest, "LOCK_PATH", tmp_path / "ingestion.lock")
    monkeypatch.setattr(ingest, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(ingest, "MIN_FREE_BYTES", 0)
    monkeypatch.setitem(sys.modules, "migrations", migrations)
    monkeypatch.setattr(sys, "argv", ["daily_ingestion", "--stage", "download", "--max", "0"])
    assert ingest.main() == 0
    job = con.execute("SELECT status,finished_at,summary_json,job_name FROM job_runs").fetchone()
    assert job[0] in ("succeeded", "partial") and job[1]
    assert json.loads(job[2])["requested_stage"] == "download"
    assert not ingest.job_succeeded_today(con, ingest.datetime.now().strftime("%Y-%m-%d"))


def test_403_does_not_retry_or_rotate_after_refusal(monkeypatch):
    calls = []
    client = SimpleNamespace(get=lambda url: (calls.append(url) or SimpleNamespace(status_code=403)))
    monkeypatch.setattr(crawl, "_get_http", lambda: client)
    monkeypatch.setattr(crawl.random, "random", lambda: 1)
    assert crawl.fetch_page("https://design.example/work")["_error"] == "403 anti-bot"
    assert len(calls) == 1


def test_download_links_new_and_content_duplicate_provenance_without_orphan_sources(con, tmp_path, monkeypatch):
    image_dir = tmp_path / "cached-images"
    image_dir.mkdir()
    monkeypatch.setattr(ingest, "IMAGES_DIR", image_dir)
    monkeypatch.setattr(ingest.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ingest.urllib.request, "urlopen", lambda *a, **k: pytest.fail("Network forbidden"))
    record = {"status": "fetched", "url": "https://design.example/works/chair",
              "images": [{"url": "https://media.example/chair.jpg", "alt": "Chair"}]}
    persist_record(con, tmp_path, monkeypatch, record)
    uid = ingest._md5(ingest._norm_url(record["images"][0]["url"]))
    cached = b"fixture-image-content" * 200
    (image_dir / f"{uid}.jpg").write_bytes(cached)
    con.execute("UPDATE ingestion_items SET source_id='historical-orphan'")
    con.commit()
    assert ingest.stage_download(con, {"id": "run-fixture"}, 10)["inserted"] == 1
    assert con.execute("SELECT source_id FROM images WHERE id=?", (uid,)).fetchone()[0] == "source-design"
    assert con.execute("SELECT p.image_id FROM image_provenance p JOIN images i ON i.id=p.image_id").fetchall() == [(uid,)]

    record["url"] = "https://design.example/works/another-view"
    record["images"][0]["url"] = "https://media.example/duplicate-content.jpg"
    persist_record(con, tmp_path, monkeypatch, record)
    duplicate_uid = ingest._md5(ingest._norm_url(record["images"][0]["url"]))
    (image_dir / f"{duplicate_uid}.jpg").write_bytes(cached)
    assert ingest.stage_download(con, {"id": "run-fixture"}, 10)["inserted"] == 0
    assert con.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 1
    assert con.execute("SELECT image_id FROM image_provenance").fetchall() == [(uid,), (uid,)]
    persist_record(con, tmp_path, monkeypatch, record)
    assert con.execute("SELECT DISTINCT image_id FROM image_provenance").fetchall() == [(uid,)]


def test_only_explicit_figure_creation_date_is_preserved(monkeypatch):
    html = HTML.replace('<figcaption>', '<time itemprop="dateCreated" datetime="1998">1998</time><figcaption>')
    meta = fixture_fetch(monkeypatch, html)
    chair = next(im for im in meta["images"] if im["src"].endswith("chair.jpg"))
    unlabelled = next(im for im in meta["images"] if im["src"].endswith("unlabelled.jpg"))
    assert chair["original_date_text"] == "1998" and chair["date_evidence"]
    assert unlabelled["original_date_text"] == unlabelled["date_evidence"] == ""


def test_page_hints_and_asset_filter_keep_content_images():
    from taste_graph_ai.services.provenance import classify_page, is_site_asset
    assert classify_page("https://design.example/") == "entry"
    assert classify_page("https://design.example/projects") == "entry"
    assert classify_page("https://design.example/category/furniture") == "entry"
    assert classify_page("https://design.example/works/chair") == "detail"
    assert classify_page("") == "unknown"
    assert is_site_asset("https://design.example/static/chrome/menu.png")
    assert is_site_asset("https://design.example/site-logo.png?width=400")
    for image in ("product-hero.jpg", "media/ogp-photo.jpg", "logo-design.jpg", "iconic-chair.jpg"):
        assert not is_site_asset("https://design.example/" + image)


def test_download_preserves_original_webp_bytes(con, tmp_path, monkeypatch):
    image_dir=tmp_path/'originals'; image_dir.mkdir()
    monkeypatch.setattr(ingest,'IMAGES_DIR',image_dir)
    monkeypatch.setattr(ingest.time,'sleep',lambda _:None)
    monkeypatch.setattr(ingest.urllib.request,'urlopen',lambda *a,**k:pytest.fail('Network forbidden'))
    monkeypatch.setattr(ingest.subprocess,'run',lambda *a,**k:pytest.fail('Original must not be transcoded'))
    record={'status':'fetched','url':'https://design.example/works/chair','images':[{'url':'https://media.example/chair.webp','alt':'Chair'}]}
    persist_record(con,tmp_path,monkeypatch,record)
    uid=ingest._md5(ingest._norm_url(record['images'][0]['url']))
    content=b'original-webp-fixture'*200
    path=image_dir/f'{uid}.webp'; path.write_bytes(content)
    assert ingest.stage_download(con,{'id':'run-fixture'},1)['inserted']==1
    assert path.read_bytes()==content
    assert con.execute('SELECT local_path FROM images WHERE id=?',(uid,)).fetchone()[0]==str(path)


@pytest.mark.parametrize('code', [401, 403, 404, 410, 429, 503])
def test_download_http_terminal_failures_are_not_retried(con, tmp_path, monkeypatch, code):
    from urllib.error import HTTPError
    monkeypatch.setattr(ingest, 'IMAGES_DIR', tmp_path)
    record = {'status': 'fetched', 'url': 'https://design.example/works/test',
              'images': [{'url': 'https://media.example/test.jpg', 'alt': 'Test'}]}
    persist_record(con, tmp_path, monkeypatch, record)
    calls = []

    def fail(req, **kwargs):
        calls.append(req.full_url)
        raise HTTPError(req.full_url, code, 'fixture', None, None)

    monkeypatch.setattr(ingest.urllib.request, 'urlopen', fail)
    result = ingest.stage_download(con, {}, 10)
    terminal = code in (401, 403, 404, 410)
    status, attempts, error = con.execute(
        'SELECT status,attempt_count,last_error FROM ingestion_items').fetchone()
    assert status == ('skipped' if terminal else 'failed')
    assert attempts == 1 and str(code) in error
    assert result['permanent_failed'] == int(terminal)
    assert result['transient_failed'] == int(not terminal)
    ingest.stage_download(con, {}, 10)
    assert len(calls) == (1 if terminal else 2)


@pytest.mark.parametrize(('original', 'transport'), [
    ('https://media.example/二十周年/封面 图.jpg',
     'https://media.example/%E4%BA%8C%E5%8D%81%E5%91%A8%E5%B9%B4/%E5%B0%81%E9%9D%A2%20%E5%9B%BE.jpg'),
    ('https://media.example/a\u202fb.jpg?name=夏 天&sig=a%2Fb+c',
     'https://media.example/a%E2%80%AFb.jpg?name=%E5%A4%8F%20%E5%A4%A9&sig=a%2Fb+c'),
    ('https://media.example/a%20b.jpg?sig=x%2Fy&size=800',
     'https://media.example/a%20b.jpg?sig=x%2Fy&size=800'),
])
def test_download_encodes_transport_but_preserves_source_url(con, tmp_path, monkeypatch, original, transport):
    from io import BytesIO
    monkeypatch.setattr(ingest, 'IMAGES_DIR', tmp_path)
    monkeypatch.setattr(ingest.time, 'sleep', lambda _: None)
    record = {'status': 'fetched', 'url': 'https://design.example/works/example',
              'images': [{'url': original, 'alt': 'Source image'}]}
    persist_record(con, tmp_path, monkeypatch, record)
    requested = []
    def response(req, **kwargs):
        requested.append(req.full_url)
        return BytesIO(b'original-fixture-bytes' * 200)
    monkeypatch.setattr(ingest.urllib.request, 'urlopen', response)
    assert ingest.stage_download(con, {}, 1)['downloaded'] == 1
    assert requested == [transport]
    assert con.execute('SELECT url FROM images').fetchone()[0] == original
    assert con.execute('SELECT image_url FROM ingestion_items').fetchone()[0] == original


def test_balanced_reserves_before_network_and_resumes_without_replay(con, tmp_path, monkeypatch):
    """Test the real stage and migrations, with transport replaced by a fake."""
    from taste_graph_ai.source_lab.daily import DailyReader
    con.execute("ALTER TABLE sources ADD COLUMN status TEXT DEFAULT 'approved'")
    dest = tmp_path / "isolated"
    dest.mkdir()
    monkeypatch.setattr(ingest, "IMAGES_DIR", dest)
    monkeypatch.setattr(ingest.time, "sleep", lambda t: None)
    record = {"status": "fetched", "url": "https://design.example/works/test",
              "images": [{"url": f"https://media.example/unique-{n}.jpg", "alt":"chair"}
                         for n in range(4)]}
    persist_record(con, tmp_path, monkeypatch, record)
    run = dict(id="run-fixture", scheduled_for=ingest.now_iso(), started_at=ingest.now_iso(),
               finished_at=None, status="running", pages_attempted=0, pages_fetched=0,
               pages_failed=0, images_discovered=4, images_downloaded=0, backlog_count=4,
               error_summary="", stages={})
    calls = []

    def fetch(reader, url):
        calls.append(url)
        persisted = ingest.run_row(con, run["id"])["stages"]["balanced_plan"]
        assert persisted["cursor"] == len(calls)
        assert persisted["requests_reserved"] >= 2
        reader.budget -= 2
        if len(calls)==2:
            raise KeyboardInterrupt("simulate process interruption")
        return (url.encode() + b"valid-test-payload") * 100

    monkeypatch.setattr(DailyReader, "image", fetch)
    with pytest.raises(KeyboardInterrupt):
        ingest.stage_download(con, run, 3, "balanced")
    assert len(calls) == 2
    resume = ingest.run_row(con, run["id"])
    assert len(resume["stages"]["balanced_plan"]["ids"]) == 3
    result = ingest.stage_download(con,resume,400,"balanced")
    assert result["selection"]["already_inserted"] == 1
    assert result["downloaded"] == 1
    assert len(set(calls)) == len(calls) == 3
    assert len(list(dest.iterdir())) == 2
    assert con.execute("SELECT count(*) FROM images").fetchone()[0] == 2
    assert con.execute("SELECT count(*) FROM ingestion_items WHERE status='discovered'").fetchone()[0] == 2
    assert ingest.stage_download(con,ingest.run_row(con,run["id"]),400,"balanced")["downloaded"] == 0
    assert len(calls)==3


def test_balanced_reader_rechecks_source_and_request_budget(con, tmp_path, monkeypatch):
    from taste_graph_ai.source_lab.daily import DailyReader
    con.execute("ALTER TABLE sources ADD COLUMN status TEXT DEFAULT 'approved'")
    persist_record(con,tmp_path,monkeypatch,
                   {"status":"fetched","url":"https://design.example/works/test",
                    "images":[{"url":"https://media.example/media.jpg","alt":"chair"}]})
    row = con.execute("select id,source_id,page_url,image_url from ingestion_items").fetchone()
    run = {"stages":{"balanced_plan":{"ids":[row[0]], "cursor":0, "filters":{},
                                      "bindings":[ingest.selection_binding(row)],
                                      "requests_reserved":399}}}
    monkeypatch.setattr(DailyReader,"image",lambda *args:pytest.fail("No request allowed"))
    assert ingest.stage_download(con,run,400,"balanced")["selection"]["held"] == 1
    con.execute("UPDATE sources SET status='rejected'")
    run["stages"]["balanced_plan"].update(cursor=0,requests_reserved=0)
    assert ingest.stage_download(con,run,400,"balanced")["selection"]["held"] == 1
    con.execute("UPDATE sources SET status='approved'")
    con.execute("UPDATE ingestion_items SET image_url=image_url || '?version=changed'")
    run["stages"]["balanced_plan"].update(cursor=0)
    changed = ingest.stage_download(con,run,400,"balanced")["selection"]
    assert changed["held"] == changed["changed"] == 1
    assert con.execute("SELECT attempt_count FROM ingestion_items").fetchone()[0] == 0


def test_balanced_400_slot_transport_with_repeated_original(con, tmp_path, monkeypatch):
    """Two origins share a 400-request budget. All synthetic images have identical bytes."""
    import base64
    import httpx
    from taste_graph_ai.source_lab import transport
    from taste_graph_ai.source_lab.daily import DailyReader

    con.execute("ALTER TABLE sources ADD COLUMN status TEXT DEFAULT 'approved'")
    payload = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    ) + b"fixture" * 300
    dest = tmp_path / "shadow"
    dest.mkdir()
    monkeypatch.setattr(ingest, "IMAGES_DIR", dest)
    monkeypatch.setattr(ingest.time, "sleep", lambda t: None)
    monkeypatch.setattr(transport.socket, "getaddrinfo",
                        lambda *a, **kw: [(None, None, None, None, ("8.8.8.8", 443))])
    persist_record(con, tmp_path, monkeypatch, {
        "status": "fetched", "url": "https://design.example/archive/one",
        "images": [{"url": f"https://cdn{n%2}.example/scene-{n}.png", "alt": "scene"}
                   for n in range(400)],
    })
    assert con.execute("SELECT count(*) FROM ingestion_items").fetchone()[0] == 400
    calls = []
    ticks = [0]

    def reply(req):
        calls.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nAllow: /", headers={"content-type":"text/plain"})
        return httpx.Response(200, content=payload, headers={"content-type":"image/png"})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        def fake_reader(cls, rows):
            return cls({"cdn0.example", "cdn1.example"}, budget=400, client=client,
                       clock=lambda: ticks[0], sleep=lambda t: ticks.__setitem__(0, ticks[0] + t))
        monkeypatch.setattr(DailyReader, "for_selected", classmethod(fake_reader))
        run = {"stages": {}}
        r = ingest.stage_download(con, run, 400, "balanced")
        assert r["selection"]["network_requests"] == r["selection"]["reserved_across_resume"] == 400
        assert len(calls) == len(set(calls)) == 400
        assert sum(url.endswith("/robots.txt") for url in calls) == 2
        assert r["downloaded"] == r["inserted"] == 1
        assert r["selection"]["held"] == 2
        assert dict(con.execute("SELECT status,count(*) FROM ingestion_items GROUP BY status")) == {
            "downloaded": 1, "skipped": 397, "discovered": 2
        }
        assert len(list(dest.iterdir())) == 1
        assert ingest.stage_download(con, run, 400, "balanced")["selection"]["network_requests"] == 0
        assert len(calls) == 400
