"""Tests for the plugin's event handling with a fake client."""

import unittest

import main
from main import VideoInlinePlugin


class FakeClient:
    def __init__(self, events_by_room=None):
        self.events_by_room = events_by_room or {}
        self.sent = []

    def joined_rooms(self):
        return list(self.events_by_room.keys())

    def sync_room(self, room_id):
        events = self.events_by_room.get(room_id, [])
        return list(events), None

    def send_message(self, room_id, content):
        self.sent.append((room_id, content))
        return "eventid"


def message_event(body, sender="@alice:example.org", room_id="!room:example.org"):
    return {
        "type": "m.room.message",
        "event_id": "$event1",
        "room_id": room_id,
        "sender": sender,
        "content": {"msgtype": "m.message", "body": body},
    }


class TestPluginHandling(unittest.TestCase):
    def test_youtube_link_sends_embed_message(self):
        client = FakeClient()
        client.events_by_room["!room:example.org"] = [
            message_event("look https://www.youtube.com/watch?v=abc123 please")
        ]
        plugin = VideoInlinePlugin(client, user_id="@bot:example.org")
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)
        room_id, content = client.sent[0]
        self.assertEqual(room_id, "!room:example.org")
        self.assertEqual(content["format"], "org.matrix.custom.html")
        self.assertIn("<iframe", content["formatted_body"])
        self.assertIn("https://www.youtube.com/embed/abc123", content["formatted_body"])

    def test_no_video_link_no_message(self):
        client = FakeClient()
        client.events_by_room["!room:example.org"] = [
            message_event("hello https://example.com")
        ]
        plugin = VideoInlinePlugin(client, user_id="@bot:example.org")
        plugin.run_once()
        self.assertEqual(len(client.sent), 0)

    def test_own_message_ignored(self):
        client = FakeClient()
        client.events_by_room["!room:example.org"] = [
            message_event(
                "https://www.youtube.com/watch?v=abc",
                sender="@bot:example.org",
            )
        ]
        plugin = VideoInlinePlugin(client, user_id="@bot:example.org")
        plugin.run_once()
        self.assertEqual(len(client.sent), 0)

    def test_duplicate_event_not_resent(self):
        client = FakeClient()
        event = message_event("https://youtu.be/abc")
        client.events_by_room["!room:example.org"] = [event]
        plugin = VideoInlinePlugin(client, user_id="@bot:example.org")
        plugin.run_once()
        plugin.run_once()  # replay same event
        self.assertEqual(len(client.sent), 1)

    def test_message_with_external_url(self):
        client = FakeClient()
        event = {
            "type": "m.room.message",
            "event_id": "$event2",
            "room_id": "!room:example.org",
            "sender": "@alice:example.org",
            "content": {
                "msgtype": "m.message",
                "body": "link",
                "external_url": "https://www.youtube.com/watch?v=xyz",
            },
        }
        client.events_by_room["!room:example.org"] = [event]
        plugin = VideoInlinePlugin(client, user_id="@bot:example.org")
        plugin.run_once()
        self.assertEqual(len(client.sent), 1)
        self.assertIn("https://www.youtube.com/embed/xyz", client.sent[0][1]["formatted_body"])


if __name__ == "__main__":
    unittest.main()
