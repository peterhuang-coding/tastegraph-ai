"""Private visual review signals. Compare verified bytes; never auto-merge photos."""

from hashlib import sha256
from io import BytesIO
from itertools import combinations
from pathlib import Path

import numpy as np
from PIL import Image

from .assets import FORMATS, MAX_BYTES, MAX_PIXELS

# First eight cosine frequencies on each axis. Discard DC (average brightness).
COSINE = np.cos((np.arange(32) + 0.5) * np.pi * np.arange(8)[:, None] / 32)


def features(path, expected):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("visual input too large")
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("changed file")
    with Image.open(BytesIO(data), formats=list(FORMATS)) as im:
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("visual input too large")
        a = np.asarray(im.convert("L").resize((32, 32)), dtype=float)
    coeff = (COSINE @ a @ COSINE.T).ravel()[1:]
    fingerprint = int.from_bytes(np.packbits(coeff > np.median(coeff)).tobytes(), "big")
    a -= a.mean()
    scale = np.linalg.norm(a)
    return fingerprint, a.ravel() / scale if scale else np.zeros(a.size)


def compare(con, roots, *, max_files=200):
    if not 2 <= max_files <= 500:
        raise ValueError("review 2–500 files at once")
    roots = [Path(r).resolve(strict=True) for r in roots]
    query = """SELECT sha256,private_path FROM checks WHERE status='verified' AND private_path IS NOT NULL
               UNION SELECT sha256,path FROM local_photos ORDER BY 1,2"""
    items, errors = {}, []
    for sha, raw in con.execute(query):
        if sha in items:
            continue
        if len(items) >= max_files:
            raise ValueError("narrow the study or increase the explicit review limit")
        try:
            path = Path(raw).resolve(strict=True)
            if not any(path.is_relative_to(root) for root in roots):
                raise ValueError("untrusted folder")
            items[sha] = features(path, sha)
        except (ValueError, OSError) as exc:
            errors.append({"sha256": sha, "error": type(exc).__name__})
    pairs = []
    for (a, (p, x)), (b, (q, y)) in combinations(items.items(), 2):
        distance = (p ^ q).bit_count()
        corr = float(x @ y)
        if distance <= 12 and corr >= 0.90:
            pairs.append({"a": a, "b": b, "distance63": distance, "correlation": round(corr, 4)})
    return {
        "images": len(items),
        "comparisons": len(items) * (len(items) - 1) // 2,
        "review_only": True,
        "pairs": pairs,
        "errors": errors,
    }
