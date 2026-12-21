"""Tests for the plugin's event handling with a fake client."""

import unittest

from main import VideoInlinePlugin, attached_video_content


class FakeClient:
    def __init__(self, batches=None, user_id="@me:example.org"):
        self.batches = list(batches or [])
        self.user_id = user_id
        self.sent = []
        self.created_rooms = []
        self.account_data = {}
        self.sync_calls = []
        self.encrypted_rooms = set()
        self._token = 0

    def whoami(self):
        return {"user_id": self.user_id}

    def is_room_encrypted(self, room_id):
        return room_id in self.encrypted_rooms

    def get_account_data(self, user_id, data_type):
        if data_type in self.account_data:
            return self.account_data[data_type]
        raise RuntimeError("M_NOT_FOUND")

    def set_account_data(self, user_id, data_type, content):
        self.account_data[data_type] = content
        return {}

    def create_room(self, name, topic=None):
        room_id = "!embed:example.org"
        self.created_rooms.append((name, topic, room_id))
        return room_id

    def sync(self, since=None, timeout_ms=0, filter_dict=None):
        self.sync_calls.append((since, timeout_ms, filter_dict))
        rooms = self.batches.pop(0) if self.batches else {}
        join = {}
        for room_id, events in rooms.items():
            join[room_id] = {"timeline": {"events": list(events)}}
        self._token += 1
        return {"next_batch": "batch%d" % self._token, "rooms": {"join": join}}

    def send_message(self, room_id, content):
        self.sent.append((room_id, content))
        return "$sent"


def message_event(body, sender="@alice:example.org", event_id="$event1", **extra):
    content = {"msgtype": "m.text", "body": body}
    content.update(extra)
    return {
        "type": "m.room.message",
        "event_id": event_id,
        "sender": sender,
        "content": content,
    }


class TestPluginHandling(unittest.TestCase):
    def make_plugin(self, client, **kwargs):
        return VideoInlinePlugin(client, user_id="@me:example.org", **kwargs)

    def test_youtube_link_sends_embed_to_private_room(self):
        client = FakeClient(
            [{
                "!room:example.org": [
                    message_event(
                        "look https://www.youtube.com/watch?v=abc123 please"
                    )
                ]
            }]
        )
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(len(client.created_rooms), 1)
        self.assertEqual(client.created_rooms[0][0], "Video embeds")
        self.assertEqual(
            client.account_data["org.matrix.video_embed"],
            {"room_id": "!embed:example.org"},
        )
        self.assertEqual(len(client.sent), 1)
        room_id, content = client.sent[0]
        self.assertEqual(room_id, "!embed:example.org")
        self.assertEqual(content["msgtype"], "m.text")
        self.assertEqual(content["format"], "org.matrix.custom.html")
        self.assertIn("<iframe", content["formatted_body"])
        self.assertIn(
            "https://www.youtube.com/embed/abc123", content["formatted_body"]
        )
        self.assertTrue(content["body"].startswith("https://www.youtube.com/watch?v=abc123\n\n"))
        link = "https://matrix.to/#/!room:example.org/$event1?via=example.org"
        self.assertIn(link, content["body"])
        self.assertIn('href="%s"' % link, content["formatted_body"])
        self.assertIn("Open original message", content["formatted_body"])

    def test_no_video_link_no_message(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("hello https://example.com")]}]
        )
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(client.sent, [])

    def test_own_message_is_processed(self):
        client = FakeClient(
            [{
                "!room:example.org": [
                    message_event(
                        "https://www.youtube.com/watch?v=abc",
                        sender="@me:example.org",
                    )
                ]
            }]
        )
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)

    def test_duplicate_event_not_resent(self):
        event = message_event("https://youtu.be/abc", event_id="$dup")
        client = FakeClient(
            [
                {"!room:example.org": [event]},
                {"!room:example.org": [event]},
            ]
        )
        plugin = self.make_plugin(client)
        plugin.run_once()
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)

    def test_message_with_external_url(self):
        event = {
            "type": "m.room.message",
            "event_id": "$event2",
            "sender": "@alice:example.org",
            "content": {
                "msgtype": "m.text",
                "body": "link",
                "external_url": "https://www.youtube.com/watch?v=xyz",
            },
        }
        client = FakeClient([{"!room:example.org": [event]}])
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)
        self.assertIn(
            "https://www.youtube.com/embed/xyz",
            client.sent[0][1]["formatted_body"],
        )

    def test_attached_video_is_forwarded_without_download(self):
        video_event = {
            "type": "m.room.message",
            "event_id": "$vid1",
            "sender": "@instagram_bridge:example.org",
            "content": {
                "msgtype": "m.video",
                "body": "clip.mp4",
                "url": "mxc://example.org/abc123",
                "info": {"mimetype": "video/mp4", "w": 720, "h": 1280},
            },
        }
        client = FakeClient([{"!room:example.org": [video_event]}])
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)
        room_id, content = client.sent[0]
        self.assertEqual(room_id, "!embed:example.org")
        self.assertEqual(content["msgtype"], "m.video")
        self.assertEqual(content["url"], "mxc://example.org/abc123")
        self.assertEqual(content["info"]["mimetype"], "video/mp4")
        link = "https://matrix.to/#/!room:example.org/$vid1?via=example.org"
        self.assertIn("clip.mp4", content["body"])
        self.assertIn(link, content["body"])
        self.assertEqual(content["format"], "org.matrix.custom.html")
        self.assertIn('href="%s"' % link, content["formatted_body"])
        self.assertIn("Open original message", content["formatted_body"])

    def test_existing_embed_room_reused(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        client.account_data["org.matrix.video_embed"] = {
            "room_id": "!existing:example.org"
        }
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(client.created_rooms, [])
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(client.sent[0][0], "!existing:example.org")

    def test_configured_embed_room_used(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        plugin = self.make_plugin(client, embed_room="!configured:example.org")
        plugin.run_once()
        self.assertEqual(client.sent[0][0], "!configured:example.org")

    def test_stale_account_data_embed_room_is_replaced(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        client.account_data["org.matrix.video_embed"] = {
            "room_id": "!deleted:example.org"
        }
        client.joined_rooms = lambda: ["!room:example.org", "!embed:example.org"]
        plugin = self.make_plugin(client)
        plugin.run_once()
        self.assertEqual(len(client.created_rooms), 1)
        self.assertEqual(
            client.account_data["org.matrix.video_embed"],
            {"room_id": "!embed:example.org"},
        )
        self.assertEqual(client.sent[0][0], "!embed:example.org")

    def test_configured_embed_room_not_joined_is_not_created(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        client.joined_rooms = lambda: ["!room:example.org"]
        plugin = self.make_plugin(client, embed_room="!configured:example.org")
        plugin.run_once()
        self.assertEqual(client.created_rooms, [])
        self.assertEqual(client.sent, [])

    def test_configured_embed_room_uses_membership_state_fallback(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        client.joined_rooms = lambda: ["!room:example.org"]
        seen = {}

        def membership(room_id, user_id):
            seen["args"] = (room_id, user_id)
            return "join"

        client.room_membership = membership
        plugin = self.make_plugin(client, embed_room="!configured:example.org")
        plugin.run_once()
        self.assertEqual(
            seen["args"], ("!configured:example.org", "@me:example.org")
        )
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(client.sent[0][0], "!configured:example.org")

    def test_encrypted_embed_room_is_refused_without_e2ee(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        client.encrypted_rooms.add("!encrypted:example.org")
        plugin = self.make_plugin(client, embed_room="!encrypted:example.org")
        plugin.run_once()
        self.assertEqual(client.sent, [])
        self.assertEqual(client.created_rooms, [])

    def test_encrypted_embed_room_allowed_with_e2ee(self):
        client = FakeClient(
            [{"!room:example.org": [message_event("https://youtu.be/abc")]}]
        )
        client.supports_e2ee = True
        client.encrypted_rooms.add("!encrypted:example.org")
        plugin = self.make_plugin(client, embed_room="!encrypted:example.org")
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(client.sent[0][0], "!encrypted:example.org")

    def test_embed_room_messages_are_not_scanned(self):
        client = FakeClient(
            [{
                "!embed:example.org": [
                    message_event("https://youtu.be/abc", event_id="$embedmsg")
                ]
            }]
        )
        plugin = self.make_plugin(client, embed_room="!embed:example.org")
        plugin.run_once()
        self.assertEqual(client.sent, [])

    def test_initial_history_skipped_in_daemon_mode(self):
        first = message_event("https://youtu.be/old", event_id="$old")
        second = message_event("https://youtu.be/new", event_id="$new")
        client = FakeClient(
            [
                {"!room:example.org": [first]},
                {"!room:example.org": [second]},
            ]
        )
        plugin = self.make_plugin(client)
        plugin.run_once(process_initial=False)  # baseline only
        self.assertEqual(client.sent, [])
        self.assertIsNotNone(plugin.since)
        plugin.run_once(process_initial=False)
        self.assertEqual(len(client.sent), 1)
        self.assertTrue(client.sent[0][1]["body"].startswith("https://youtu.be/new\n\n"))

    def test_rooms_filter(self):
        client = FakeClient(
            [{
                "!watched:example.org": [
                    message_event("https://youtu.be/abc", event_id="$a")
                ],
                "!other:example.org": [
                    message_event("https://youtu.be/def", event_id="$b")
                ],
            }]
        )
        plugin = self.make_plugin(client, rooms=["!watched:example.org"])
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)
        self.assertTrue(client.sent[0][1]["body"].startswith("https://youtu.be/abc\n\n"))
        self.assertIn("!watched:example.org", client.sent[0][1]["body"])

    def test_main_daemon_does_not_create_embed_room_when_configured(self):
        client = FakeClient([{}])
        plugin = self.make_plugin(client, embed_room="!mine:example.org")
        plugin.run_once(process_initial=False)
        self.assertEqual(client.created_rooms, [])
        self.assertEqual(client.account_data, {})

    def test_message_permalink(self):
        from main import message_permalink

        self.assertEqual(
            message_permalink("!room:example.org", "$evt"),
            "https://matrix.to/#/!room:example.org/$evt?via=example.org",
        )
        self.assertIsNone(message_permalink("!room:example.org", ""))
        self.assertIsNone(message_permalink(None, "$evt"))

    def test_attached_video_content_requires_mxc(self):
        self.assertIsNone(
            attached_video_content(
                {
                    "content": {
                        "msgtype": "m.video",
                        "body": "clip",
                        "url": "https://example.com/clip.mp4",
                    }
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
