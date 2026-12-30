"""Hard source exclusions shared by crawlers, selectors and research adapters."""

SKIP_DOMAINS = {
    "www.ikea.com",
    "ikea.com",
    "www.taobao.com",
    "taobao.com",
    "www.tmall.com",
    "tmall.com",
    "www.jd.com",
    "jd.com",
    "www.amazon.com",
    "amazon.com",
    "www.ebay.com",
    "ebay.com",
    "www.aliexpress.com",
    "aliexpress.com",
    "www.pinterest.com",
    "pinterest.com",  # 80% bot-blocked + low editorial
    "www.facebook.com",
    "facebook.com",
    "www.instagram.com",
    "instagram.com",
    "www.twitter.com",
    "twitter.com",
    "x.com",
    "www.tiktok.com",
    "tiktok.com",
    "www.reddit.com",
    "reddit.com",
}


def is_skipped_domain(domain: str) -> bool:
    """True if domain (or any parent domain) is in SKIP_DOMAINS."""
    if domain in SKIP_DOMAINS:
        return True
    # Match subdomains: news.ikea.com → ikea.com
    parts = domain.split(".")
    for i in range(len(parts)):
        parent = ".".join(parts[i:])
        if parent in SKIP_DOMAINS:
            return True
    return False
