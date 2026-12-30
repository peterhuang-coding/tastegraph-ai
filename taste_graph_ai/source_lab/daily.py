"""Optional transport policy for the existing daily worker, never a second worker."""

from urllib.error import HTTPError
from urllib.parse import urlsplit

from .assets import MAX_BYTES, inspect_response
from .identity import clean_url
from .transport import Reader, Unavailable


class DailyReader(Reader):
    max_budget = 400  # includes robots reads; never increase the worker ceiling

    @classmethod
    def for_selected(cls, rows):
        return cls(
            {urlsplit(clean_url(row[3])).hostname for row in rows if clean_url(row[3])},
            budget=cls.max_budget,
        )

    def has_capacity(self, url):
        if not clean_url(url).startswith("https://"):
            return False
        host = urlsplit(url).hostname
        return host not in self.blocked and self.budget >= (1 if host in self.robot else 2)

    def image(self, url):
        raw = self.get(url, limit=MAX_BYTES)
        if raw.code != 200:
            if raw.code == 429 or 300 <= raw.code < 400:
                raise Unavailable(f"held HTTP {raw.code}")
            raise HTTPError(url, raw.code, "image unavailable", {}, None)
        inspect_response(raw.data, raw.mime)
        return raw.data

    @staticmethod
    def deferred(exc):
        return isinstance(exc, (Unavailable, FileExistsError))
