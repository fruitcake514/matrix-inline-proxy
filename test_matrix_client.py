"""Tests for the Matrix HTTP client and homeserver resolution."""

import io
import json
import unittest
from unittest import mock

import matrix_client
from matrix_client import MatrixClient, resolve_homeserver
from embed_resolver import _vimeo_video_id, _youtube_video_id, resolve_embed


class FakeResponse:
    def __init__(self, payload):
        self.data = json.dumps(payload).encode("utf-8") if payload is not None else b""

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestResolveHomeserver(unittest.TestCase):
    def test_uses_well_known_base_url(self):
        payload = {"m.homeserver": {"base_url": "https://matrix.example.org"}}
        with mock.patch.object(
            matrix_client.urllib.request, "urlopen", return_value=FakeResponse(payload)
        ) as urlopen:
            self.assertEqual(
                resolve_homeserver("https://example.org"),
                "https://matrix.example.org",
            )
        requested = urlopen.call_args[0][0].full_url
        self.assertEqual(requested, "https://example.org/.well-known/matrix/client")

    def test_falls_back_to_given_url(self):
        with mock.patch.object(
            matrix_client.urllib.request, "urlopen", side_effect=OSError("nope")
        ):
            self.assertEqual(
                resolve_homeserver("https://matrix.example.org/"),
                "https://matrix.example.org",
            )


class TestMatrixClientRequests(unittest.TestCase):
    def test_joined_rooms(self):
        client = MatrixClient("https://matrix.example.org", "TOKEN")
        payload = {"joined_rooms": ["!b:example.org", "!a:example.org"]}
        with mock.patch.object(
            matrix_client.urllib.request, "urlopen", return_value=FakeResponse(payload)
        ) as urlopen:
            self.assertEqual(
                client.joined_rooms(), ["!a:example.org", "!b:example.org"]
            )
        req = urlopen.call_args[0][0]
        self.assertEqual(
            req.full_url,
            "https://matrix.example.org/_matrix/client/v3/joined_rooms",
        )
        self.assertEqual(req.get_header("Authorization"), "Bearer TOKEN")

    def test_room_membership_reads_state_event(self):
        client = MatrixClient("https://matrix.example.org", "TOKEN")
        with mock.patch.object(
            matrix_client.urllib.request,
            "urlopen",
            return_value=FakeResponse({"membership": "join"}),
        ) as urlopen:
            self.assertEqual(
                client.room_membership("!room:example.org", "@me:example.org"),
                "join",
            )
        req = urlopen.call_args[0][0]
        self.assertEqual(
            req.full_url,
            "https://matrix.example.org/_matrix/client/v3/rooms/"
            "%21room%3Aexample.org/state/m.room.member/%40me%3Aexample.org",
        )

    def test_send_message_uses_put_send_endpoint(self):
        client = MatrixClient("https://matrix.example.org", "TOKEN")
        content = {"msgtype": "m.text", "body": "hi"}
        with mock.patch.object(
            matrix_client.urllib.request,
            "urlopen",
            return_value=FakeResponse({"event_id": "$evt"}),
        ) as urlopen:
            event_id = client.send_message("!room:example.org", content)
        self.assertEqual(event_id, "$evt")
        req = urlopen.call_args[0][0]
        self.assertEqual(req.get_method(), "PUT")
        self.assertTrue(
            req.full_url.startswith(
                "https://matrix.example.org/_matrix/client/v3/rooms/"
            )
        )
        self.assertIn("/send/m.room.message/", req.full_url)
        self.assertEqual(json.loads(req.data.decode("utf-8")), content)

    def test_sync_passes_since_and_filter(self):
        client = MatrixClient("https://matrix.example.org", "TOKEN")
        with mock.patch.object(
            matrix_client.urllib.request,
            "urlopen",
            return_value=FakeResponse({"next_batch": "b2"}),
        ) as urlopen:
            resp = client.sync(
                since="b1",
                filter_dict={"room": {"timeline": {"limit": 100}}},
            )
        self.assertEqual(resp["next_batch"], "b2")
        url = urlopen.call_args[0][0].full_url
        self.assertIn("/_matrix/client/v3/sync?", url)
        self.assertIn("since=b1", url)
        self.assertIn("filter=", url)

    def test_device_keys_query(self):
        client = MatrixClient("https://matrix.example.org", "TOKEN")
        payload = {"device_keys": {"@me:example.org": {}}}
        with mock.patch.object(
            matrix_client.urllib.request, "urlopen", return_value=FakeResponse(payload)
        ) as urlopen:
            self.assertEqual(
                client.device_keys("@me:example.org", ["DEV1"]), payload
            )
        req = urlopen.call_args[0][0]
        self.assertEqual(req.get_method(), "POST")
        self.assertTrue(
            req.full_url.endswith("/_matrix/client/v3/keys/query")
        )
        self.assertEqual(
            json.loads(req.data.decode("utf-8")),
            {"device_keys": {"@me:example.org": ["DEV1"]}},
        )

    def test_is_room_encrypted(self):
        client = MatrixClient("https://matrix.example.org", "TOKEN")
        with mock.patch.object(
            matrix_client.urllib.request,
            "urlopen",
            return_value=FakeResponse({"algorithm": "m.megolm.v1.aes-sha2"}),
        ) as urlopen:
            self.assertTrue(client.is_room_encrypted("!room:example.org"))
        self.assertIn(
            "/state/m.room.encryption", urlopen.call_args[0][0].full_url
        )

        error = matrix_client.urllib.error.HTTPError(
            "https://matrix.example.org", 404, "Not Found", {}, io.BytesIO(b"{}")
        )
        with mock.patch.object(
            matrix_client.urllib.request, "urlopen", side_effect=error
        ):
            self.assertFalse(client.is_room_encrypted("!room:example.org"))


class TestEmbedResolverIds(unittest.TestCase):
    def test_youtube_ids(self):
        self.assertEqual(
            _youtube_video_id("https://www.youtube.com/watch?v=abc123&t=5"),
            "abc123",
        )
        self.assertEqual(_youtube_video_id("https://youtu.be/xyz"), "xyz")
        self.assertEqual(
            _youtube_video_id("https://www.youtube.com/shorts/sh1"), "sh1"
        )

    def test_direct_embeds(self):
        self.assertEqual(
            resolve_embed("https://youtu.be/abc"),
            {"src": "https://www.youtube.com/embed/abc"},
        )
        self.assertEqual(
            resolve_embed("https://vimeo.com/12345"),
            {"src": "https://player.vimeo.com/video/12345"},
        )
        self.assertEqual(
            resolve_embed("https://player.vimeo.com/video/12345"),
            {"src": "https://player.vimeo.com/video/12345"},
        )

    def test_vimeo_id(self):
        self.assertEqual(_vimeo_video_id("https://vimeo.com/12345"), "12345")
        self.assertEqual(
            _vimeo_video_id("https://player.vimeo.com/video/12345"), "12345"
        )

    def test_facebook_direct_embed(self):
        result = resolve_embed("https://www.facebook.com/reel/1206339331831979/")
        self.assertIn(
            "https://www.facebook.com/plugins/video.php?",
            result["src"],
        )
        self.assertIn(
            "href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1206339331831979%2F",
            result["src"],
        )

    def test_facebook_share_link_follows_redirect(self):
        with mock.patch(
            "embed_resolver._final_url",
            return_value=(
                "https://www.facebook.com/reel/1206339331831979/"
                "?fs=e&rdid=abc&share_url=xyz"
            ),
        ) as final_url:
            result = resolve_embed("https://www.facebook.com/share/v/18iNLgt6Xy/")
        final_url.assert_called_once_with("https://www.facebook.com/share/v/18iNLgt6Xy/")
        self.assertIn(
            "href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1206339331831979%2F",
            result["src"],
        )
        self.assertNotIn("rdid", result["src"])

    def test_facebook_watch_url_keeps_video_id(self):
        result = resolve_embed("https://www.facebook.com/watch/?v=12345")
        self.assertIn("v%3D12345", result["src"])


if __name__ == "__main__":
    unittest.main()
