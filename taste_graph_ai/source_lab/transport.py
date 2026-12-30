"""Small, explicitly budgeted reader for the public research catalog.

No discovery URL gets fetched implicitly. Never follow redirects, replay cookies,
supply credentials, ignore TLS, or retry a denied/failed request in the same run.
"""

import ipaddress
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from protego import Protego

from taste_graph_ai.services.source_policy import is_skipped_domain

from .identity import clean_url, utcnow

AGENT = "TAPE-Research/1.0 (editorial source verification)"
MIB = 1024 * 1024


class Unavailable(ValueError):
    pass


@dataclass(frozen=True)
class Response:
    url: str
    at: str
    code: int
    data: bytes
    mime: str
    etag: str = ""
    modified: str = ""


def check_host(url, hosts):
    normal = clean_url(url)
    u = urlsplit(url)
    if (
        not normal
        or u.scheme != "https"
        or u.hostname not in hosts
        or is_skipped_domain(u.hostname)
        or u.fragment
    ):
        raise Unavailable("outside public HTTPS allowlist")
    addresses = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(x[4][0]).is_global for x in addresses):
        raise Unavailable("host is not publicly routable")
    return u.hostname


class Reader:
    max_budget = 40

    def __init__(self, hosts, *, budget=24, client=None, clock=time.monotonic, sleep=time.sleep):
        if not 1 <= budget <= self.max_budget:
            raise ValueError(f"budget must be 1–{self.max_budget} requests, including robots")
        self.hosts = frozenset(hosts)
        self.client = client or httpx
        self.budget = budget
        self.clock, self.sleep = clock, sleep
        self.robot, self.next, self.delay = {}, {}, {}
        self.blocked, self.seen, self.log = set(), set(), []
        self.next_any = 0

    def _once(self, url, limit, validators):
        host = check_host(url, self.hosts)
        if host in self.blocked or url in self.seen:
            raise Unavailable("source paused or URL already requested")
        if self.budget <= 0:
            raise Unavailable("request budget exhausted")
        wait = max(self.next_any, self.next.get(host, 0)) - self.clock()
        if wait > 0:
            self.sleep(wait)
        self.seen.add(url)
        self.budget -= 1
        headers = {"User-Agent": AGENT, "Accept-Encoding": "identity"}
        for key in ("If-None-Match", "If-Modified-Since"):
            if validators.get(key):
                headers[key] = validators[key]
        entry = {"at": utcnow(), "url": url, "code": None, "bytes": 0}
        self.log.append(entry)
        start = self.clock()
        try:
            with self.client.stream(
                "GET", url, timeout=12, headers=headers, follow_redirects=False
            ) as raw:
                code = entry["code"] = raw.status_code
                data = bytearray()
                if code == 200:
                    if raw.headers.get("content-encoding", "identity").lower() != "identity":
                        raise Unavailable("unexpected HTTP encoding")
                    if int(raw.headers.get("content-length") or 0) > limit:
                        raise Unavailable("body too large")
                    for piece in raw.iter_bytes(65536):
                        if self.clock() - start > 35 or len(data) + len(piece) > limit:
                            raise Unavailable("body time or size exceeded")
                        data.extend(piece)
                elif code in {401, 403, 429, 451} or code >= 500:
                    self.blocked.add(host)
                entry["bytes"] = len(data)
                return Response(
                    url,
                    entry["at"],
                    code,
                    bytes(data),
                    raw.headers.get("content-type", "").split(";")[0].lower().strip(),
                    raw.headers.get("etag", ""),
                    raw.headers.get("last-modified", ""),
                )
        except Exception as exc:
            entry["error"] = type(exc).__name__
            self.blocked.add(host)
            raise
        finally:
            self.next_any = self.clock() + 1.2
            self.next[host] = self.clock() + self.delay.get(host, 6)

    def get(self, url, *, limit=2 * MIB, validators=None):
        host = check_host(url, self.hosts)
        if host not in self.robot:
            raw = self._once(f"https://{host}/robots.txt", 512000, {})
            if raw.code != 404 and (raw.code != 200 or (raw.data and raw.mime != "text/plain")):
                self.blocked.add(host)
                raise Unavailable(f"robots unavailable ({raw.code})")
            rules = Protego.parse(raw.data.decode("utf-8-sig"))
            rate = rules.request_rate(AGENT)
            delay = max(
                6,
                rules.crawl_delay(AGENT) or 0,
                rate.seconds / rate.requests if rate and rate.requests else 0,
            )
            if delay > 120:
                self.blocked.add(host)
                raise Unavailable("site delay outside pilot limits")
            self.next[host] = self.clock() + delay
            self.robot[host], self.delay[host] = rules, delay
        if not self.robot[host].can_fetch(url, AGENT):
            raise Unavailable("excluded by robots.txt")
        return self._once(url, limit, validators or {})
