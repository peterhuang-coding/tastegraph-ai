"""Evidence about *bytes*, independent of a press item's publication permission."""

import re
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from .identity import clean_url
from .transport import MIB, Unavailable

MAX_BYTES = 12 * MIB
MAX_PIXELS = 36_000_000
COMMONS = "upload.wikimedia.org"
OPEN = "openaccess-cdn.clevelandart.org"
FEED_MEDIA = "www.yankodesign.com"
BRAND_CDN = "nmp.about.nike.com"
PRESS_CDN = "prcdn.freetls.fastly.net"
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def feed_media_matches(article, image):
    """Accept only links actually found in this item's dated directory."""
    owner = urlsplit(clean_url(article))
    asset = urlsplit(clean_url(image))
    match = re.fullmatch(r"/(20\d{2})/(0[1-9]|1[0-2])/\d{2}/([a-z0-9-]{1,180})/", owner.path)
    if (
        not match
        or owner.scheme != "https"
        or owner.hostname != FEED_MEDIA
        or owner.query
        or asset.hostname != FEED_MEDIA
        or asset.query
        or asset.scheme != "https"
        or image != clean_url(image)
    ):
        return False
    path = "/images/design_news/{}/{}/{}/".format(*match.groups())
    return asset.path.startswith(path) and bool(
        re.fullmatch(
            r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,145}\.(?:jpe?g|png|webp)", asset.path[len(path) :], re.I
        )
    )


def can_probe(url, policy):
    """Only static public illustrations on known hosts. No archive/handler URLs."""
    u = urlsplit(clean_url(url))
    if u.scheme != "https":
        return False
    if policy == "editorial_review" and u.hostname == "about.puma.com":
        return not u.query and bool(
            re.fullmatch(
                r"/sites/default/files/media/media-download/files/[a-zA-Z0-9._-]+\.(?:jpe?g|png)",
                u.path,
                re.I,
            )
        )
    if policy == "check_terms" and u.hostname == "www.fastretailing.com":
        return not u.query and bool(
            re.fullmatch(r"/(?:jp|eng)/group/news/images/[0-9]{10}_image[0-9]{2}\.jpg", u.path, re.I)
        )
    if policy == "check_terms" and u.hostname == BRAND_CDN:
        return bool(
            re.fullmatch(
                r"/about/prod/[a-fA-F0-9-]{36}/[a-zA-Z0-9._-]+\.(?:jpe?g|png|webp)", u.path, re.I
            )
        )
    if policy == "attribution_review" and u.hostname == COMMONS:
        return not u.query and bool(
            re.fullmatch(
                r"/wikipedia/commons/([a-f0-9])/\1[a-f0-9]/[a-zA-Z0-9_.,()-]{1,180}\.(?:jpe?g|png|webp)",
                u.path,
                re.I,
            )
        )
    if policy == "cc0" and u.hostname == OPEN:
        return bool(re.fullmatch(r"/[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+_web\.jpg", u.path))
    if policy == "editorial_review" and u.hostname == PRESS_CDN:
        return bool(
            re.fullmatch(
                r"/release_image/[0-9]+/[0-9]+/[a-zA-Z0-9._-]+\.(?:jpe?g|png|webp)", u.path, re.I
            )
        )
    return False


def inspect_response(data: bytes, mime: str) -> dict:
    if mime not in FORMATS.values():
        raise Unavailable("no supported image MIME")
    return inspect_image(data, mime)


def inspect_image(data: bytes, mime="") -> dict:
    if not data or len(data) > MAX_BYTES:
        raise Unavailable("invalid image size")
    with Image.open(BytesIO(data), formats=list(FORMATS)) as im:
        if im.width * im.height > MAX_PIXELS or getattr(im, "n_frames", 1) != 1:
            raise Unavailable("over pixel budget or animated image")
        actual = FORMATS[im.format]
        if mime and actual != mime.lower().partition(";")[0].strip():
            raise Unavailable("image MIME mismatch")
        result = dict(
            sha256=sha256(data).hexdigest(),
            size=len(data),
            mime=actual,
            width=im.width,
            height=im.height,
        )
        im.verify()
    with Image.open(BytesIO(data), formats=list(FORMATS)) as im:
        im.load()
    return result


def save_original(folder, info, data):
    """Store exact original bytes by digest with no transforms or public hosting."""
    if sha256(data).hexdigest() != info["sha256"] or info["mime"] not in FORMATS.values():
        raise Unavailable("inconsistent original")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.is_symlink():
        raise Unavailable("unexpected original directory")
    target = folder / (info["sha256"] + "." + info["mime"].split("/")[1])
    try:
        with target.open("xb") as f:
            target.chmod(0o600)
            f.write(data)
    except FileExistsError:
        if target.is_symlink() or sha256(target.read_bytes()).hexdigest() != info["sha256"]:
            raise Unavailable("unexpected existing bytes")
    return target


def asset_family(url):
    """Group only size variants from CDNs with object IDs. Do not infer identical bytes."""
    url = clean_url(url)
    host = urlsplit(url).hostname
    if host in {BRAND_CDN, PRESS_CDN} and any(
        can_probe(url, p) for p in ("check_terms", "editorial_review")
    ):
        return url.partition("?")[0]
    return url
