"""Local, replayable sidecar. No attached production database, queue or credentials."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .assets import asset_family
from .identity import clean_url, digest, domain, instant, story_key

APP_ID = 0x54415045
VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS fetches(
    id INTEGER PRIMARY KEY, url TEXT NOT NULL, at TEXT NOT NULL, code INTEGER,
    sha256 TEXT, nbytes INTEGER, etag TEXT, modified TEXT, error TEXT, raw_name TEXT,
    UNIQUE(url,at));
CREATE INDEX IF NOT EXISTS fetch_url ON fetches(url,at DESC);
CREATE TABLE IF NOT EXISTS observations(
    id TEXT PRIMARY KEY, doc TEXT NOT NULL, origin TEXT NOT NULL, url TEXT NOT NULL,
    host TEXT NOT NULL, role TEXT NOT NULL, title TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    published_at TEXT, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS obs_doc ON observations(doc,role);
CREATE INDEX IF NOT EXISTS obs_host ON observations(host);
CREATE TABLE IF NOT EXISTS receipts(
    fetch INTEGER REFERENCES fetches(id), obs TEXT REFERENCES observations(id),
    PRIMARY KEY(fetch,obs));
CREATE TABLE IF NOT EXISTS assets(
    obs TEXT REFERENCES observations(id), url TEXT NOT NULL, family TEXT NOT NULL,
    policy TEXT NOT NULL, credit TEXT, license_url TEXT, alt TEXT, caption TEXT,
    PRIMARY KEY(obs,url));
CREATE INDEX IF NOT EXISTS family_idx ON assets(family);
CREATE INDEX IF NOT EXISTS asset_url ON assets(url);
CREATE TABLE IF NOT EXISTS checks(
    url TEXT NOT NULL, at TEXT NOT NULL, status TEXT NOT NULL, sha256 TEXT, nbytes INTEGER,
    mime TEXT, width INTEGER, height INTEGER, private_path TEXT, error TEXT,
    PRIMARY KEY(url,at));
CREATE TABLE IF NOT EXISTS local_photos(
    doc TEXT NOT NULL, reference TEXT NOT NULL, sha256 TEXT NOT NULL, width INTEGER NOT NULL,
    height INTEGER NOT NULL, nbytes INTEGER NOT NULL, path TEXT NOT NULL,
    credit TEXT, terms TEXT, checked_at TEXT NOT NULL,
    PRIMARY KEY(doc,reference,sha256));
CREATE TABLE IF NOT EXISTS statements(
    obs TEXT REFERENCES observations(id), subject TEXT NOT NULL, prop TEXT NOT NULL,
    target TEXT NOT NULL, fact TEXT NOT NULL, PRIMARY KEY(obs,prop,target,fact));
CREATE TABLE IF NOT EXISTS articles(
    id TEXT PRIMARY KEY, preferred TEXT REFERENCES observations(id), title TEXT,
    url TEXT, host TEXT, role TEXT, published_at TEXT, dated_by TEXT,
    authority TEXT, linked_images INTEGER, aliases INTEGER);
CREATE TABLE IF NOT EXISTS mentions(
    doc TEXT REFERENCES articles(id), term TEXT, kind TEXT, matched TEXT,
    field TEXT NOT NULL, PRIMARY KEY(doc,term));
CREATE INDEX IF NOT EXISTS term_idx ON mentions(term);
CREATE TABLE IF NOT EXISTS links(
    a TEXT REFERENCES articles(id), b TEXT REFERENCES articles(id),
    grade TEXT NOT NULL, evidence TEXT NOT NULL,
    PRIMARY KEY(a,b), CHECK(a<b));
CREATE INDEX IF NOT EXISTS link_b ON links(b);
"""


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def lab(folder, *, readonly=False):
    folder = Path(folder)
    if not readonly:
        folder.mkdir(parents=True, exist_ok=True)
    db = folder / "lab.sqlite3"
    if db.is_symlink():
        raise ValueError("refusing a symlinked sidecar")
    exists = db.exists()
    con = sqlite3.connect(
        db.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rwc"), uri=True, timeout=10
    )
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        if exists and (
            con.execute("PRAGMA application_id").fetchone()[0] != APP_ID
            or con.execute("PRAGMA user_version").fetchone()[0] != VERSION
        ):
            raise ValueError("not a compatible research database")
        if readonly:
            con.execute("PRAGMA query_only=ON")
            con.execute("BEGIN")
        elif not exists:
            con.executescript(
                f"BEGIN; PRAGMA application_id={APP_ID}; PRAGMA user_version={VERSION};"
                + SCHEMA
                + "COMMIT;"
            )
        with con:
            yield con
    finally:
        con.close()


@contextmanager
def production_readonly(path):
    # Do not use immutable=1 on a live WAL database.
    con = sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=6)
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("BEGIN")
        yield con
    finally:
        con.close()


def register_fetch(con, *, url, at, code, data=b"", etag="", modified="", error="", raw_name=None):
    at = instant(at).isoformat()
    sha = hashlib.sha256(data).hexdigest() if data else None
    con.execute(
        """INSERT OR IGNORE INTO fetches(url,at,code,sha256,nbytes,etag,modified,error,raw_name)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
        (url, at, code, sha, len(data), etag, modified, error, raw_name),
    )
    row = con.execute("SELECT id,sha256,code FROM fetches WHERE url=? AND at=?", (url, at)).fetchone()
    if (row[1], row[2]) != (sha, code):
        raise ValueError("conflicting fetch identity")
    return row[0]


def observe(con, origin, observed_at, row, fetch_id=None):
    key = story_key(row["url"])
    at = instant(observed_at)
    if not key or not at or not row.get("title"):
        raise ValueError("observation requires URL, title and actual capture timestamp")
    doc = digest(key)
    published = instant(row.get("published_at"))
    payload = encode(row)
    obs = digest(origin + "\n" + payload)
    when = at.isoformat(timespec="microseconds")
    con.execute(
        """INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                    first_seen=min(first_seen,excluded.first_seen),
                    last_seen=max(last_seen,excluded.last_seen)""",
        (
            obs,
            doc,
            origin,
            row["url"],
            domain(row["url"]),
            row["role"],
            row["title"],
            when,
            when,
            published.isoformat() if published else None,
            payload,
        ),
    )
    if fetch_id is not None:
        con.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (fetch_id, obs))
    for im in row.get("images", []):
        if not clean_url(im.get("url")):
            continue
        con.execute(
            "INSERT OR IGNORE INTO assets VALUES (?,?,?,?,?,?,?,?)",
            (
                obs,
                im["url"],
                asset_family(im["url"]),
                row.get("policy", "lead_only"),
                im.get("credit", ""),
                im.get("license_url", ""),
                im.get("alt", ""),
                im.get("caption", ""),
            ),
        )
    for fact in row.get("relations", []):
        con.execute(
            "INSERT OR IGNORE INTO statements VALUES (?,?,?,?,?)",
            (obs, row["object_id"], fact["property"], fact["target"], encode(fact)),
        )
    return doc


def register_check(con, url, at, info=None, *, path=None, error=None):
    if not error and not info:
        raise ValueError("missing image result")
    info = info or {}
    con.execute(
        "INSERT OR IGNORE INTO checks VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            url,
            instant(at).isoformat(),
            "error" if error else "verified",
            info.get("sha256"),
            info.get("size"),
            info.get("mime"),
            info.get("width"),
            info.get("height"),
            str(path) if path else None,
            error,
        ),
    )


def stats(con):
    counts = {
        k: con.execute("SELECT count(*) FROM " + k).fetchone()[0]
        for k in (
            "observations",
            "fetches",
            "assets",
            "checks",
            "local_photos",
            "articles",
            "mentions",
            "links",
        )
    }
    counts["distinct_docs"] = con.execute("SELECT count(distinct doc) FROM observations").fetchone()[
        0
    ]
    for name, sql in {
        "role": "SELECT role,count(distinct doc) FROM observations GROUP BY role",
        "links_by_grade": "SELECT grade,count(*) FROM links GROUP BY grade",
        "candidate_families": "SELECT policy,count(distinct family) FROM assets GROUP BY policy",
        "verified_bytes": """SELECT policy,count(distinct sha256) FROM checks JOIN assets USING(url)
                              WHERE status='verified' GROUP BY policy""",
    }.items():
        counts[name] = dict(con.execute(sql))
    return counts
