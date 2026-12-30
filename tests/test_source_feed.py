import json
import unittest

from taste_graph_ai.source_lab.feed import MAX_BYTES, parse_feed

BASE = "https://demo.example/feeds/index.xml"
KEYS = {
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


def rss(items: str, channel: str = "") -> str:
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{channel}{items}</channel></rss>'


class FeedTests(unittest.TestCase):
    def parse_xml(self, document: str, base: str = BASE):
        return parse_feed(document.encode("utf-8"), base)

    def test_rss_fields_html_query_and_exact_keys(self):
        document = rss(
            """
            <item>
              <title> Frame &amp; 1 </title>
              <link>/stories/1?a=1&amp;b=2#section</link>
              <description><![CDATA[<p>An <b>object</b></p><script>bad()</script>]]></description>
              <pubDate>Fri, 19 Dec 2025 00:00:00 GMT</pubDate>
              <author>writer@demo.example (J Doe)</author>
              <category>winter</category>
              <enclosure url="/photo.jpg?x=1#fragment" type="image/jpeg"/>
            </item>
            """,
            "<title>A journal</title>",
        )
        stories = self.parse_xml(document)
        self.assertEqual(len(stories), 1)
        story = stories[0]
        self.assertEqual(set(story), KEYS)
        self.assertEqual(story["url"], "https://demo.example/stories/1?a=1&b=2")
        self.assertEqual(story["title"], "Frame & 1")
        self.assertEqual(story["summary"], "An object")
        self.assertEqual(story["published_at"], "2025-12-19T00:00:00+00:00")
        self.assertEqual(story["published_raw"], "Fri, 19 Dec 2025 00:00:00 GMT")
        self.assertEqual(story["authors"], ["J Doe"])
        self.assertEqual(story["publisher"], "A journal")
        self.assertEqual(story["tags"], ["winter"])
        self.assertEqual(
            story["images"],
            [
                {
                    "url": "https://demo.example/photo.jpg?x=1",
                    "alt": "",
                    "credit": "",
                    "license_url": "",
                }
            ],
        )
        self.assertEqual((story["sku"], story["brand"]), ("", ""))

    def test_atom_alternate_self_iso_date_and_image_link(self):
        document = """
        <feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://cdn.example/">
          <title>Atom journal</title>
          <entry xml:base="stories/">
            <link rel="self" href="https://api.example/feed"/>
            <link rel="alternate" href="1?x=1#part"/>
            <title>Atom story</title>
            <published>2025-12-19T03:04:05+02:00</published>
            <author><name>A Writer</name></author>
            <category term="science"/>
            <link rel="enclosure" href="/img.png" type="image/png" title="Alt"/>
          </entry>
        </feed>
        """
        story = self.parse_xml(document)[0]
        self.assertEqual(story["url"], "https://cdn.example/stories/1?x=1")
        self.assertEqual(story["published_at"], "2025-12-19T03:04:05+02:00")
        self.assertEqual(story["authors"], ["A Writer"])
        self.assertEqual(story["tags"], ["science"])
        self.assertEqual(story["publisher"], "Atom journal")
        self.assertEqual(story["images"][0]["url"], "https://cdn.example/img.png")
        self.assertEqual(story["images"][0]["alt"], "Alt")

    def test_namespaced_content_dc_creator_and_media_metadata(self):
        document = """
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"
             xmlns:dc="http://purl.org/dc/elements/1.1/"
             xmlns:media="http://search.yahoo.com/mrss/">
          <channel>
            <title>Media journal</title>
            <item>
              <link>https://demo.example/media</link>
              <title>Media</title>
              <description><![CDATA[<img src="/html.jpg" alt="HTML"><p>Caption</p>]]></description>
              <content:encoded><![CDATA[<img src="/encoded.jpg">]]></content:encoded>
              <dc:creator>DC Writer</dc:creator>
              <media:content url="/video.mp4" type="video/mp4"/>
              <media:content url="/photo.jpg" medium="image">
                <media:title>Media alt</media:title>
                <media:credit>P</media:credit>
                <media:license>https://license.example/by</media:license>
              </media:content>
              <enclosure url="/audio.mp3" type="audio/mpeg"/>
            </item>
          </channel>
        </rss>
        """
        story = self.parse_xml(document)[0]
        self.assertEqual(story["summary"], "Caption")
        self.assertEqual(story["authors"], ["DC Writer"])
        self.assertEqual(
            [image["url"] for image in story["images"]],
            [
                "https://demo.example/html.jpg",
                "https://demo.example/encoded.jpg",
                "https://demo.example/photo.jpg",
            ],
        )
        self.assertEqual(story["images"][2]["alt"], "Media alt")
        self.assertEqual(story["images"][2]["credit"], "P")
        self.assertEqual(story["images"][2]["license_url"], "https://license.example/by")

    def test_xml_base_linkless_items_and_per_item_image_isolation(self):
        document = rss(
            """
            <item xml:base="/root/"><guid>ignored</guid><link>one</link>
              <description><![CDATA[<img src="one.jpg">]]></description></item>
            <item><title>No link</title><guid>story-2</guid>
              <enclosure url="https://demo.example/audio.mp3" type="audio/mpeg"/></item>
            <item><link>javascript:alert(1)</link><title>Unsafe</title></item>
            <item xml:base="/root/"><link>two</link><title>Two</title></item>
            """
        )
        stories = self.parse_xml(document)
        self.assertEqual(
            [story["url"] for story in stories],
            [
                "https://demo.example/root/one",
                "https://demo.example/root/two",
            ],
        )
        self.assertEqual(len(stories[0]["images"]), 1)
        self.assertEqual(stories[1]["images"], [])

    def test_malformed_feeds_and_wrong_roots_raise_value_error(self):
        bad_documents = [
            b"<rss><channel>",
            b"<html/>",
            b"not a feed",
            b'{"items": "wrong"}',
            b"{not json}",
            b"[]",
        ]
        for payload in bad_documents:
            with self.subTest(payload=payload[:30]), self.assertRaises(ValueError):
                parse_feed(payload, BASE)

    def test_well_formed_empty_feeds(self):
        self.assertEqual(self.parse_xml(rss("")), [])
        self.assertEqual(self.parse_xml('<feed xmlns="http://www.w3.org/2005/Atom"/>'), [])
        empty = {"version": "https://jsonfeed.org/version/1.1", "title": "Empty", "items": []}
        self.assertEqual(parse_feed(json.dumps(empty).encode(), BASE), [])

    def test_dtd_and_entity_declarations_rejected_in_utf8_and_utf16(self):
        xml = rss("")
        variants = [
            xml.replace("<rss", '<!DOCTYPE rss [<!ENTITY x "y">]><rss').encode(),
            xml.replace("<rss", '<!ENTITY x "y"><rss').encode("utf-16"),
        ]
        for payload in variants:
            with self.subTest(encoding=len(payload)), self.assertRaises(ValueError):
                parse_feed(payload, BASE)

    def test_feed_size_limit(self):
        with self.assertRaises(ValueError):
            parse_feed(b" " * (MAX_BYTES + 1), BASE)

    def test_json_external_url_authors_tags_and_image_attachments(self):
        document = {
            "version": "https://jsonfeed.org/version/1.1",
            "title": "JSON journal",
            "items": [
                {
                    "id": "1",
                    "external_url": "../external?a=1#part",
                    "title": "JSON story",
                    "summary": "Summary",
                    "date_published": "2025-12-19T00:00:00Z",
                    "authors": [{"name": "J Doe"}],
                    "tags": ["winter"],
                    "image": "/main.jpg",
                    "attachments": [
                        {"url": "/pic.png", "mime_type": "image/png", "title": "Alt"},
                        {"url": "/audio.mp3", "mime_type": "audio/mpeg"},
                    ],
                },
                {"id": "linkless", "title": "Skipped"},
            ],
        }
        story = parse_feed(json.dumps(document).encode(), BASE)[0]
        self.assertEqual(set(story), KEYS)
        self.assertEqual(story["url"], "https://demo.example/external?a=1")
        self.assertEqual(story["published_at"], "2025-12-19T00:00:00+00:00")
        self.assertEqual(story["published_raw"], "2025-12-19T00:00:00Z")
        self.assertEqual(story["authors"], ["J Doe"])
        self.assertEqual(story["publisher"], "JSON journal")
        self.assertEqual(story["tags"], ["winter"])
        self.assertEqual(
            [image["url"] for image in story["images"]],
            [
                "https://demo.example/main.jpg",
                "https://demo.example/pic.png",
            ],
        )
        self.assertEqual(story["images"][1]["alt"], "Alt")

    def test_missing_timezone_is_null_but_raw_is_kept(self):
        document = rss(
            """
            <item><link>https://demo.example/a</link>
              <pubDate>Fri, 19 Dec 2025 00:00:00</pubDate></item>
            <item><link>https://demo.example/b</link>
              <published>2025-12-19T00:00:00</published></item>
            """
        )
        stories = self.parse_xml(document)
        self.assertIsNone(stories[0]["published_at"])
        self.assertEqual(stories[0]["published_raw"], "Fri, 19 Dec 2025 00:00:00")
        self.assertIsNone(stories[1]["published_at"])
        self.assertEqual(stories[1]["published_raw"], "2025-12-19T00:00:00")

    def test_only_safe_absolute_http_story_urls(self):
        links = [
            "https://user:secret@demo.example/story",
            "http:///missing-host",
            "ftp://demo.example/story",
            "javascript:alert(1)",
            "//demo.example/valid?x=1",
        ]
        items = "".join(f"<item><link>{link}</link></item>" for link in links)
        stories = self.parse_xml(rss(items))
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0]["url"], "https://demo.example/valid?x=1")

    def test_record_title_summary_and_image_caps(self):
        images = "".join(f'<img src="/{index}.jpg" alt="{index}">' for index in range(25))
        document = rss(
            f"<item><link>/one</link><title>{'T' * 500}</title>"
            f"<description><![CDATA[{'S' * 2500}{images}]]></description></item>"
        )
        story = self.parse_xml(document)[0]
        self.assertEqual(len(story["title"]), 400)
        self.assertEqual(len(story["summary"]), 2000)
        self.assertEqual(len(story["images"]), 20)
        self.assertEqual(len({image["url"] for image in story["images"]}), 20)

        many = "".join(f"<item><link>/{index}</link></item>" for index in range(160))
        self.assertEqual(len(self.parse_xml(rss(many))), 150)

    def test_duplicate_images_and_bad_json_field_types_are_safe(self):
        document = rss(
            "<item><link>/x</link><description><![CDATA["
            '<img src="/same.jpg" alt="first"><img src="/same.jpg" alt="second">'
            "]]></description></item>"
        )
        story = self.parse_xml(document)[0]
        self.assertEqual(len(story["images"]), 1)
        self.assertEqual(story["images"][0]["alt"], "first")

        payload = json.dumps(
            {
                "version": "https://jsonfeed.org/version/1.1",
                "title": 123,
                "items": [
                    None,
                    {"url": 42},
                    {
                        "url": "/ok",
                        "title": ["not", "text"],
                        "authors": [None, {"name": "A"}],
                        "tags": "not-a-list",
                        "attachments": [None, {"url": "/x.mp4"}],
                    },
                ],
            }
        ).encode()
        stories = parse_feed(payload, BASE)
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0]["title"], "")
        self.assertEqual(stories[0]["authors"], ["A"])
        self.assertEqual(stories[0]["tags"], [])


if __name__ == "__main__":
    unittest.main()
