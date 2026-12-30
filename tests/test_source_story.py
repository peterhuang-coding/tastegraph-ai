import json
import unittest

from taste_graph_ai.source_lab.story import MAX_PAYLOAD, parse_story

BASE = "https://demo.example/stories/1?ref=front#fragment"
RESULT_KEYS = {
    "url",
    "title",
    "summary",
    "published_at",
    "published_raw",
    "authors",
    "publisher",
    "tags",
    "images",
    "sku",
    "brand",
}


def html_document(head: str = "", body: str = "", title: str = "") -> bytes:
    return (
        "<!doctype html><html><head>"
        + (f"<title>{title}</title>" if title else "")
        + head
        + "</head><body>"
        + body
        + "</body></html>"
    ).encode("utf-8")


def json_document(data: object, head: str = "") -> bytes:
    script = '<script type="application/ld+json">' + json.dumps(data) + "</script>"
    return html_document(head=head + script, title="HTML fallback")


class StoryParserTests(unittest.TestCase):
    def test_article_json_ld_graph_and_image_object(self):
        data = {
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "WebPage", "name": "Page wrapper"},
                {
                    "@type": "NewsArticle",
                    "url": "https://demo.example/stories/1?utm_source=x",
                    "headline": "Frame &amp; <b>One</b>",
                    "description": "An <span>object</span>",
                    "datePublished": "2025-12-19T00:00:00Z",
                    "dateModified": "2025-12-20T00:00:00Z",
                    "author": [
                        {"@type": "Person", "name": "J Doe"},
                        {"@type": "Organization", "name": "Desk"},
                    ],
                    "publisher": {"@type": "Organization", "name": "A journal"},
                    "keywords": ["winter", "snow"],
                    "image": [
                        {
                            "@type": "ImageObject",
                            "contentUrl": "/photo.jpg",
                            "caption": "coat",
                            "creditText": "P",
                            "license": "https://demo.example/image-license",
                        }
                    ],
                },
            ],
        }
        head = (
            '<link rel="canonical" href="/stories/1?utm_source=x#section">'
            '<meta property="og:url" content="https://og.example/wrong">'
        )
        result = parse_story(json_document(data, head), BASE)
        self.assertEqual(set(result), RESULT_KEYS)
        self.assertEqual(result["url"], "https://demo.example/stories/1?utm_source=x")
        self.assertEqual(result["title"], "Frame & One")
        self.assertEqual(result["summary"], "An object")
        self.assertEqual(result["published_at"], "2025-12-19T00:00:00+00:00")
        self.assertEqual(result["published_raw"], "2025-12-19T00:00:00Z")
        self.assertEqual(result["authors"], ["J Doe", "Desk"])
        self.assertEqual(result["publisher"], "A journal")
        self.assertEqual(result["tags"], ["winter", "snow"])
        self.assertEqual(
            result["images"],
            [
                {
                    "url": "https://demo.example/photo.jpg",
                    "alt": "coat",
                    "credit": "P",
                    "license_url": "https://demo.example/image-license",
                }
            ],
        )
        self.assertEqual(result["sku"], "")
        self.assertEqual(result["brand"], "")

    def test_open_graph_only_with_rfc_date_and_image_alt(self):
        head = """
        <meta property="og:title" content="OG title &amp; more">
        <meta property="og:description" content="OG summary">
        <meta property="og:site_name" content="A journal">
        <meta property="article:published_time" content="Fri, 19 Dec 2025 00:00:00 GMT">
        <meta property="article:author" content="J Doe">
        <meta property="article:tag" content="winter">
        <meta property="og:image" content="/og.jpg">
        <meta property="og:image:alt" content="coat">
        """
        result = parse_story(html_document(head, title="HTML title"), BASE)
        self.assertEqual(result["title"], "OG title & more")
        self.assertEqual(result["summary"], "OG summary")
        self.assertEqual(result["published_at"], "2025-12-19T00:00:00+00:00")
        self.assertEqual(result["published_raw"], "Fri, 19 Dec 2025 00:00:00 GMT")
        self.assertEqual(result["authors"], ["J Doe"])
        self.assertEqual(result["publisher"], "A journal")
        self.assertEqual(result["tags"], ["winter"])
        self.assertEqual(result["images"][0]["alt"], "coat")
        self.assertEqual(result["url"], "https://demo.example/stories/1?ref=front")

    def test_product_array_extracts_sku_and_brand(self):
        data = [
            {
                "@type": "Product",
                "name": "Warm coat",
                "description": "A product",
                "sku": "COAT-1",
                "brand": {"@type": "Brand", "name": "Demo Goods"},
                "image": "https://cdn.example/coat.jpg",
            }
        ]
        result = parse_story(json_document(data), BASE)
        self.assertEqual(result["title"], "Warm coat")
        self.assertEqual(result["sku"], "COAT-1")
        self.assertEqual(result["brand"], "Demo Goods")
        self.assertEqual(result["publisher"], "")
        self.assertEqual(result["images"][0]["credit"], "")
        self.assertEqual(result["images"][0]["license_url"], "")

    def test_malformed_json_ld_is_ignored(self):
        head = (
            '<script type="application/ld+json">{not json</script>'
            '<script type="application/ld+json">'
            '{"@type":"BlogPosting","headline":"Valid headline"}'
            "</script>"
        )
        result = parse_story(html_document(head, title="Fallback"), BASE)
        self.assertEqual(result["title"], "Valid headline")

    def test_escaped_html_and_scripts_become_plain_text(self):
        head = (
            '<meta name="description" '
            'content="&lt;script&gt;alert(1)&lt;/script&gt;Safe &amp; sound">'
        )
        payload = html_document(head, title="A &amp; B &lt;em&gt;C&lt;/em&gt;")
        result = parse_story(payload, BASE)
        self.assertEqual(result["title"], "A & B C")
        self.assertEqual(result["summary"], "Safe & sound")
        self.assertNotIn("alert", result["summary"])

    def test_malformed_html_article_images_skip_navigation_and_support_lazy(self):
        body = """
        <nav><img src="/nav.jpg" alt="menu"></nav>
        <aside class="related-stories"><img src="/related.jpg"></aside>
        <h1>Malformed article</h1>
        <article><p>Unclosed paragraph
        <img data-src="/lazy.jpg" alt="lazy coat">
        <img srcset="/small.jpg 1x, /large.jpg 2x" alt="responsive">
        <img src="/normal.jpg" alt="normal">
        </article>
        <article><img src="/recommended-card.jpg" alt="unrelated"></article>
        """
        result = parse_story(html_document(body=body), BASE)
        self.assertEqual(result["title"], "Malformed article")
        self.assertEqual(
            [image["url"] for image in result["images"]],
            [
                "https://demo.example/lazy.jpg",
                "https://demo.example/small.jpg",
                "https://demo.example/normal.jpg",
            ],
        )

    def test_oversize_payload_raises_value_error(self):
        payload = b"<title>Too large</title>" + b" " * MAX_PAYLOAD
        with self.assertRaises(ValueError):
            parse_story(payload, BASE)

    def test_empty_and_metadata_free_bodies_raise(self):
        for payload in (b"", b" \n\t", b"<html><body><p>Just body text</p></body></html>"):
            with self.subTest(payload=payload[:20]):
                with self.assertRaises(ValueError):
                    parse_story(payload, BASE)

    def test_invalid_base_and_page_urls_are_rejected_or_ignored(self):
        with self.assertRaises(ValueError):
            parse_story(b"<title>X</title>", "javascript:alert(1)")
        with self.assertRaises(ValueError):
            parse_story(b"<title>X</title>", "https://user:secret@demo.example/story")
        head = (
            '<link rel="canonical" href="https://other.example/stolen">'
            '<meta property="og:url" content="https://demo.example/og?x=1#top">'
            '<meta property="og:image" content="javascript:alert(1)">'
            '<meta property="og:image" content="https://user:pass@cdn.example/a.jpg">'
            '<meta property="og:image" content="//cdn.example/b.jpg">'
        )
        result = parse_story(html_document(head, title="URLs"), BASE)
        self.assertEqual(result["url"], "https://demo.example/og?x=1")
        self.assertEqual([image["url"] for image in result["images"]], ["https://cdn.example/b.jpg"])

    def test_unknown_timezone_and_updated_dates_are_not_guessed(self):
        data = {
            "@type": "Article",
            "headline": "Naive date",
            "datePublished": "2025-12-19T10:00:00",
            "dateModified": "2025-12-20T10:00:00Z",
        }
        result = parse_story(json_document(data), BASE)
        self.assertIsNone(result["published_at"])
        self.assertEqual(result["published_raw"], "2025-12-19T10:00:00")

        updated_only = {
            "@type": "Article",
            "headline": "Updated only",
            "dateModified": "2025-12-20T10:00:00Z",
        }
        result = parse_story(json_document(updated_only), BASE)
        self.assertIsNone(result["published_at"])
        self.assertEqual(result["published_raw"], "")

    def test_graph_recommended_item_is_not_merged_with_main_item(self):
        data = {
            "@graph": [
                {
                    "@type": "NewsArticle",
                    "url": "https://other.example/related",
                    "headline": "Related story",
                    "author": "Other Author",
                    "image": "https://other.example/related.jpg",
                },
                {
                    "@type": "NewsArticle",
                    "url": "https://demo.example/stories/1",
                    "headline": "Main story",
                    "author": "Main Author",
                    "image": "https://demo.example/main.jpg",
                },
            ]
        }
        result = parse_story(json_document(data), BASE)
        self.assertEqual(result["title"], "Main story")
        self.assertEqual(result["authors"], ["Main Author"])
        self.assertEqual(
            [image["url"] for image in result["images"]], ["https://demo.example/main.jpg"]
        )

    def test_image_limit_and_duplicate_metadata_merge(self):
        images = ['<img src="/i0.jpg">', '<img src="/i0.jpg" alt="Coat">']
        images.extend(f'<img src="/i{index}.jpg">' for index in range(1, 25))
        result = parse_story(
            html_document(body="<article>" + "".join(images) + "</article>", title="Many"), BASE
        )
        self.assertEqual(len(result["images"]), 20)
        self.assertEqual(result["images"][0]["alt"], "Coat")
        self.assertEqual(result["images"][-1]["url"], "https://demo.example/i19.jpg")

    def test_windows_1252_and_unknown_charset(self):
        payload = ('<meta charset="windows-1252"><title>Crunchy ’ title</title>').encode("cp1252")
        result = parse_story(payload, BASE)
        self.assertEqual(result["title"], "Crunchy ’ title")

        payload = ('<meta charset="not-a-real-codec"><title>Fallback charset</title>').encode("utf-8")
        result = parse_story(payload, BASE)
        self.assertEqual(result["title"], "Fallback charset")

    def test_string_image_does_not_inherit_article_credit_or_license(self):
        data = {
            "@type": "Article",
            "headline": "Credit scope",
            "image": "https://cdn.example/string.jpg",
            "creditText": "Article-wide credit",
            "license": "https://example.test/article-license",
        }
        result = parse_story(json_document(data), BASE)
        self.assertEqual(result["images"][0]["credit"], "")
        self.assertEqual(result["images"][0]["license_url"], "")

    def test_title_and_summary_are_capped(self):
        head = f'<meta property="og:description" content="{"D" * 2500}">'
        payload = html_document(head, title="T" * 500)
        result = parse_story(payload, BASE)
        self.assertEqual(len(result["title"]), 400)
        self.assertEqual(len(result["summary"]), 2000)


if __name__ == "__main__":
    unittest.main()
