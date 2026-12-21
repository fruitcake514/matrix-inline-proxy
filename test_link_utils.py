"""Unit tests for link_utils and main.build_content."""

import unittest

from link_utils import extract_urls, is_video_link
from main import build_content


class TestExtractUrls(unittest.TestCase):
    def test_extracts_plain_urls(self):
        text = "check https://www.youtube.com/watch?v=abc and http://vimeo.com/123"
        urls = extract_urls(text)
        self.assertEqual(
            urls,
            ["https://www.youtube.com/watch?v=abc", "http://vimeo.com/123"],
        )

    def test_dedupes(self):
        text = "https://a.com https://a.com"
        self.assertEqual(extract_urls(text), ["https://a.com"])

    def test_empty(self):
        self.assertEqual(extract_urls(""), [])
        self.assertEqual(extract_urls(None), [])


class TestIsVideoLink(unittest.TestCase):
    def test_youtube(self):
        self.assertTrue(is_video_link("https://www.youtube.com/watch?v=abc"))

    def test_youtu_be(self):
        self.assertTrue(is_video_link("https://youtu.be/abc"))

    def test_vimeo(self):
        self.assertTrue(is_video_link("https://vimeo.com/12345"))

    def test_facebook(self):
        self.assertTrue(is_video_link("https://www.facebook.com/share/v/123"))

    def test_instagram_reel(self):
        self.assertTrue(is_video_link("https://www.instagram.com/reel/ABC"))

    def test_tiktok(self):
        self.assertTrue(is_video_link("https://www.tiktok.com/@user/video/123"))

    def test_twitch(self):
        self.assertTrue(is_video_link("https://clips.twitch.tv/abc"))

    def test_generic_site_is_not_video(self):
        self.assertFalse(is_video_link("https://example.com/page"))


class TestBuildContent(unittest.TestCase):
    def test_body_and_formatted_link(self):
        content = build_content("https://www.youtube.com/watch?v=abc", None)
        self.assertEqual(content["msgtype"], "m.text")
        self.assertEqual(content["format"], "org.matrix.custom.html")
        self.assertEqual(content["body"], "https://www.youtube.com/watch?v=abc")
        self.assertIn(
            '<a href="https://www.youtube.com/watch?v=abc"',
            content["formatted_body"],
        )
        self.assertNotIn("<iframe", content["formatted_body"])

    def test_body_and_formatted_iframe(self):
        content = build_content(
            "https://youtu.be/abc", {"src": "https://www.youtube.com/embed/abc"}
        )
        self.assertIn("<iframe", content["formatted_body"])
        self.assertIn(
            'src="https://www.youtube.com/embed/abc"', content["formatted_body"]
        )
        # The link is still present.
        self.assertIn('<a href="https://youtu.be/abc"', content["formatted_body"])

    def test_original_message_permalink(self):
        permalink = "https://matrix.to/#/!room:example.org/$evt?via=example.org"
        content = build_content(
            "https://youtu.be/abc",
            {"src": "https://www.youtube.com/embed/abc"},
            permalink,
        )
        self.assertIn(permalink, content["body"])
        self.assertIn(
            '<a href="%s">Open original message</a>' % permalink,
            content["formatted_body"],
        )


if __name__ == "__main__":
    unittest.main()
