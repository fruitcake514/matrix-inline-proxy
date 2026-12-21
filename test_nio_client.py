"""Tests for the matrix-nio backed client (conversion, E2EE store, sync)."""

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

try:
    import nio
    from nio_client import NioMatrixClient
except ImportError:  # pragma: no cover - depends on optional install
    nio = None
    NioMatrixClient = None

import matrix_client
from matrix_client import MatrixClientError


def make_http_client():
    client = object.__new__(NioMatrixClient)
    client.homeserver = "https://matrix.example.org"
    client.access_token = "TOKEN"
    client.user_id = "@me:example.org"
    client.device_id = "PLUGINDEV"
    client.store_path = "/tmp/unused"
    client.pickle_key = "test-key"
    client._http = matrix_client.MatrixClient(
        "https://matrix.example.org", "TOKEN", "@me:example.org"
    )
    client._client = None
    client._pending_encrypted = []
    client._warned_encrypted = set()
    client._key_request_attempts = {}
    client._abandoned_rooms = set()
    client._loop = asyncio.new_event_loop()
    return client


@unittest.skipIf(NioMatrixClient is None, "matrix-nio is not installed")
class TestNioMatrixClient(unittest.TestCase):
    def tearDown(self):
        for client in getattr(self, "_clients", []):
            try:
                if not client._loop.is_closed():
                    client._loop.close()
            except Exception:
                pass

    def track(self, client):
        self._clients = getattr(self, "_clients", [])
        self._clients.append(client)
        return client

    def test_event_to_raw_plain_and_decrypted(self):
        plain_dict = {
            "type": "m.room.message",
            "event_id": "$e1",
            "sender": "@alice:example.org",
            "origin_server_ts": 123,
            "content": {
                "msgtype": "m.text",
                "body": "watch https://youtu.be/abc",
            },
        }
        event = nio.RoomMessageText.from_dict(plain_dict)
        raw = NioMatrixClient._event_to_raw(event, "!room:example.org")
        self.assertEqual(raw["type"], "m.room.message")
        self.assertEqual(raw["event_id"], "$e1")
        self.assertEqual(raw["sender"], "@alice:example.org")
        self.assertEqual(raw["origin_server_ts"], 123)
        self.assertEqual(raw["content"]["body"], "watch https://youtu.be/abc")
        self.assertEqual(raw["room_id"], "!room:example.org")

        # Decrypted nio events have the plaintext event as their source and
        # event_id/sender/timestamp patched onto it.
        decrypted_dict = {
            "type": "m.room.message",
            "event_id": "$e2",
            "sender": "@bob:example.org",
            "origin_server_ts": 456,
            "content": {"msgtype": "m.text", "body": "https://vimeo.com/42"},
        }
        decrypted = nio.RoomMessageText.from_dict(decrypted_dict)
        decrypted.decrypted = True
        raw2 = NioMatrixClient._event_to_raw(decrypted, "!enc:example.org")
        self.assertEqual(raw2["content"]["body"], "https://vimeo.com/42")
        self.assertEqual(raw2["room_id"], "!enc:example.org")

    def test_sync_converts_response_and_passes_since_filter(self):
        client = self.track(make_http_client())
        event = nio.RoomMessageText.from_dict(
            {
                "type": "m.room.message",
                "event_id": "$e1",
                "sender": "@alice:example.org",
                "origin_server_ts": 1,
                "content": {"msgtype": "m.text", "body": "https://youtu.be/abc"},
            }
        )
        response = SimpleNamespace(
            next_batch="batch2",
            rooms=SimpleNamespace(
                join={
                    "!room:example.org": SimpleNamespace(
                        timeline=SimpleNamespace(events=[event])
                    )
                }
            ),
        )
        calls = {}

        class FakeNio:
            should_upload_keys = False
            should_query_keys = False
            should_claim_keys = False
            outgoing_to_device_messages = []
            olm = None

            async def sync(self, timeout=0, sync_filter=None, since=None):
                calls["sync"] = (timeout, sync_filter, since)
                return response

        client._client = FakeNio()
        raw = client.sync(
            since="batch1",
            filter_dict={"room": {"timeline": {"limit": 100}}},
        )
        self.assertEqual(
            calls["sync"],
            (0, {"room": {"timeline": {"limit": 100}}}, "batch1"),
        )
        self.assertEqual(raw["next_batch"], "batch2")
        events = raw["rooms"]["join"]["!room:example.org"]["timeline"]["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_id"], "$e1")
        self.assertEqual(events[0]["type"], "m.room.message")

    def test_sync_runs_key_maintenance(self):
        client = self.track(make_http_client())
        calls = []
        requests = []

        class FakeOlm:
            def __init__(self):
                self.users_for_key_query = {
                    "@alice:example.org",
                    "@bob:example.org",
                }

            def share_keys(self):
                return {"one_time_keys": {"signed_curve25519:AAA": {}}}

        olm = FakeOlm()

        class FakeNio:
            should_upload_keys = True
            should_query_keys = True
            should_claim_keys = True

            @property
            def outgoing_to_device_messages(self):
                return ["queued"]

            @property
            def users_for_key_query(self):
                return self.olm.users_for_key_query

            async def sync(self, timeout=0, sync_filter=None, since=None):
                return SimpleNamespace(
                    next_batch="b2",
                    rooms=SimpleNamespace(join={}),
                )

            def get_users_for_key_claiming(self):
                return {"@alice:example.org": ["DEV"]}

            async def receive_response(self, response):
                if isinstance(response, nio.KeysUploadResponse):
                    calls.append(
                        ("upload", response.signed_curve25519_count)
                    )
                elif isinstance(response, nio.KeysQueryResponse):
                    calls.append(("query", response.device_keys))
                elif isinstance(response, nio.KeysClaimResponse):
                    calls.append(("claim", response.one_time_keys))

            async def send_to_device_messages(self):
                calls.append("to_device")
                return []

        def fake_request(method, path, body=None, timeout=None):
            requests.append((method, path, body))
            if path.endswith("keys/upload"):
                return {
                    "one_time_key_counts": {
                        "curve25519": 0,
                        "signed_curve25519": 49,
                    }
                }
            if path.endswith("keys/query"):
                # Homeserver omits device_keys when it has no keys to return.
                return {"failures": {}}
            if path.endswith("keys/claim"):
                # Homeserver omits one_time_keys when nothing was claimed.
                return {}
            raise AssertionError(path)

        fake = FakeNio()
        fake.olm = olm
        client._client = fake
        with mock.patch.object(
            matrix_client.MatrixClient, "_request", side_effect=fake_request
        ):
            raw = client.sync()
        self.assertEqual(raw["next_batch"], "b2")
        self.assertEqual(
            calls,
            [
                ("upload", 49),
                ("query", {}),
                ("claim", {}),
                "to_device",
            ],
        )
        self.assertEqual(
            [(m, p) for m, p, _ in requests],
            [
                ("POST", "/_matrix/client/v3/keys/upload"),
                ("POST", "/_matrix/client/v3/keys/query"),
                ("POST", "/_matrix/client/v3/keys/claim"),
            ],
        )
        self.assertEqual(
            requests[1][2],
            {
                "device_keys": {
                    "@alice:example.org": [],
                    "@bob:example.org": [],
                }
            },
        )
        self.assertEqual(
            requests[2][2],
            {"one_time_keys": {"@alice:example.org": {"DEV": "signed_curve25519"}}},
        )
        # Queried users are cleared even though the server omitted them.
        self.assertEqual(olm.users_for_key_query, set())

    def test_keys_upload_missing_counts_uses_uploaded_key_count(self):
        client = self.track(make_http_client())

        class FakeOlm:
            def __init__(self):
                self.users_for_key_query = set()

            def share_keys(self):
                return {
                    "one_time_keys": {
                        "signed_curve25519:AAA": {},
                        "signed_curve25519:BBB": {},
                    }
                }

        recorded = []

        class FakeNio:
            should_upload_keys = True
            should_query_keys = False
            should_claim_keys = False
            outgoing_to_device_messages = []

            async def sync(self, timeout=0, sync_filter=None, since=None):
                return SimpleNamespace(
                    next_batch="b2", rooms=SimpleNamespace(join={})
                )

            async def receive_response(self, response):
                recorded.append(response)

        fake = FakeNio()
        fake.olm = FakeOlm()
        client._client = fake
        with mock.patch.object(
            matrix_client.MatrixClient, "_request", return_value={}
        ):
            client.sync()
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0].signed_curve25519_count, 2)

    def test_trusts_own_devices_for_forwarded_keys(self):
        client = self.track(make_http_client())
        verified = []

        class FakeDevice:
            def __init__(self, device_id, verified=False):
                self.device_id = device_id
                self.verified = verified

        class FakeDeviceStore:
            def active_user_devices(self, user_id):
                self.user_id = user_id
                return iter(
                    [FakeDevice("PLUGINDEV"), FakeDevice("ELEMENTDEV")]
                )

        store = FakeDeviceStore()

        class FakeOlm:
            device_store = store

            def verify_device(self, device):
                device.verified = True
                verified.append(device.device_id)
                return True

        class FakeNio:
            should_upload_keys = False
            should_query_keys = False
            should_claim_keys = False
            outgoing_to_device_messages = []
            olm = FakeOlm()

        client._client = FakeNio()
        client._run(client._maintain_e2ee())
        self.assertEqual(store.user_id, "@me:example.org")
        self.assertEqual(verified, ["ELEMENTDEV"])

    def test_undecrypted_events_are_cached_and_retried(self):
        client = self.track(make_http_client())
        encrypted_dict = {
            "type": "m.room.encrypted",
            "event_id": "$enc1",
            "sender": "@alice:example.org",
            "origin_server_ts": 10,
            "room_id": "!enc:example.org",
            "content": {
                "algorithm": "m.megolm.v1.aes-sha2",
                "sender_key": "senderkey",
                "ciphertext": "cipher",
                "session_id": "session",
                "device_id": "ALICEDEV",
            },
        }
        megolm = nio.MegolmEvent.from_dict(encrypted_dict)
        decrypted = nio.RoomMessageText.from_dict(
            {
                "type": "m.room.message",
                "event_id": "$enc1",
                "sender": "@alice:example.org",
                "origin_server_ts": 10,
                "content": {
                    "msgtype": "m.text",
                    "body": "https://youtu.be/secret",
                },
            }
        )

        class FakeOlm:
            inbound_group_store = SimpleNamespace(get=lambda *args: object())
            outgoing_key_requests = {}

            def decrypt_megolm_event(self, event, room_id):
                return decrypted

        response = SimpleNamespace(
            next_batch="b2",
            rooms=SimpleNamespace(
                join={
                    "!enc:example.org": SimpleNamespace(
                        timeline=SimpleNamespace(events=[megolm])
                    )
                }
            ),
        )

        class FakeNio:
            should_upload_keys = False
            should_query_keys = False
            should_claim_keys = False
            outgoing_to_device_messages = []
            olm = FakeOlm()

            async def sync(self, timeout=0, sync_filter=None, since=None):
                return response

        client._client = FakeNio()
        raw = client.sync(since="b1")
        events = raw["rooms"]["join"]["!enc:example.org"]["timeline"]["events"]
        # The original encrypted placeholder is still present, plus the
        # decrypted event recovered once the key became available.
        self.assertEqual(len(events), 2)
        bodies = [
            ev.get("content", {}).get("body")
            for ev in events
            if ev.get("type") == "m.room.message"
        ]
        self.assertIn("https://youtu.be/secret", bodies)
        self.assertEqual(client._pending_encrypted, [])

    def test_missing_room_key_is_requested_twice_then_room_abandoned(self):
        client = self.track(make_http_client())
        encrypted_dict = {
            "type": "m.room.encrypted",
            "event_id": "$enc2",
            "sender": "@lnk_bot:remote.example.org",
            "origin_server_ts": 20,
            "room_id": "!enc:example.org",
            "content": {
                "algorithm": "m.megolm.v1.aes-sha2",
                "sender_key": "senderkey",
                "ciphertext": "cipher",
                "session_id": "MISSINGSESSION",
                "device_id": "BOTDEV",
            },
        }
        megolm = nio.MegolmEvent.from_dict(encrypted_dict)
        requested = []
        decrypt_calls = []

        class FakeOlm:
            inbound_group_store = SimpleNamespace(get=lambda *args: None)
            outgoing_key_requests = {}

            def decrypt_megolm_event(self, event, room_id):
                decrypt_calls.append(event.event_id)
                return None

        response = SimpleNamespace(
            next_batch="b2",
            rooms=SimpleNamespace(
                join={
                    "!enc:example.org": SimpleNamespace(
                        timeline=SimpleNamespace(events=[megolm])
                    )
                }
            ),
        )

        class FakeNio:
            should_upload_keys = False
            should_query_keys = False
            should_claim_keys = False
            outgoing_to_device_messages = []
            olm = FakeOlm()

            async def sync(self, timeout=0, sync_filter=None, since=None):
                return response

            async def request_room_key(self, event):
                requested.append((event.room_id, event.session_id))
                self.olm.outgoing_key_requests[event.session_id] = object()
                return SimpleNamespace()

        client._client = FakeNio()
        client.sync(since="b1")
        self.assertEqual(
            requested, [("!enc:example.org", "MISSINGSESSION")]
        )
        self.assertEqual(len(client._pending_encrypted), 1)
        self.assertEqual(client._key_request_attempts, {"!enc:example.org": 1})

        client.sync(since="b2")
        self.assertEqual(
            requested,
            [
                ("!enc:example.org", "MISSINGSESSION"),
                ("!enc:example.org", "MISSINGSESSION"),
            ],
        )
        self.assertEqual(len(client._pending_encrypted), 1)
        self.assertEqual(client._key_request_attempts, {"!enc:example.org": 2})

        # Third sync gives up on the room, even if more encrypted events arrive.
        client.sync(since="b3")
        self.assertEqual(
            requested,
            [
                ("!enc:example.org", "MISSINGSESSION"),
                ("!enc:example.org", "MISSINGSESSION"),
            ],
        )
        self.assertEqual(client._pending_encrypted, [])
        self.assertIn("!enc:example.org", client._abandoned_rooms)

        with mock.patch("sys.stderr") as stderr:
            client.sync(since="b4")
            client.sync(since="b5")
            self.assertEqual(stderr.write.call_count, 0)
        self.assertEqual(
            requested,
            [
                ("!enc:example.org", "MISSINGSESSION"),
                ("!enc:example.org", "MISSINGSESSION"),
            ],
        )
        self.assertEqual(client._pending_encrypted, [])
        self.assertEqual(decrypt_calls, [])

    def test_abandoned_rooms_are_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self.track(make_http_client())
            first.store_path = tmp
            first._key_request_attempts = {"!other:example.org": 1}
            first._abandoned_rooms = {"!enc:example.org"}
            first._save_undecryptable_state()

            second = self.track(make_http_client())
            second.store_path = tmp
            second._key_request_attempts = {}
            second._abandoned_rooms = set()
            second._load_undecryptable_state()
            self.assertEqual(second._abandoned_rooms, {"!enc:example.org"})
            self.assertEqual(
                second._key_request_attempts, {"!other:example.org": 1}
            )

    def test_e2ee_store_is_created_and_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = SimpleNamespace(user_id="@me:example.org", device_id="PLUGINDEV")
            with mock.patch.object(
                matrix_client.MatrixClient, "whoami", return_value=vars(ws)
            ), mock.patch.object(
                matrix_client.MatrixClient,
                "device_keys",
                return_value={"device_keys": {"@me:example.org": {}}},
            ):
                first = NioMatrixClient(
                    "https://matrix.example.org",
                    "TOKEN",
                    store_path=tmp,
                    pickle_key="secret-key",
                )
                try:
                    self.assertEqual(first.user_id, "@me:example.org")
                    self.assertEqual(first.device_id, "PLUGINDEV")
                    self.assertTrue(first._client.olm is not None)
                    self.assertTrue(first._client.store is not None)
                    keys_first = dict(
                        first._client.olm.account.identity_keys
                    )
                    self.assertEqual(
                        first.whoami(),
                        {
                            "user_id": "@me:example.org",
                            "device_id": "PLUGINDEV",
                        },
                    )
                finally:
                    first.close()
                self.assertTrue(
                    any(
                        name.endswith(".db")
                        for name in os.listdir(tmp)
                    )
                )
                second = NioMatrixClient(
                    "https://matrix.example.org",
                    "TOKEN",
                    store_path=tmp,
                    pickle_key="secret-key",
                )
                try:
                    keys_second = dict(
                        second._client.olm.account.identity_keys
                    )
                finally:
                    second.close()
                self.assertEqual(keys_first, keys_second)

    def test_existing_device_keys_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                matrix_client.MatrixClient,
                "whoami",
                return_value={
                    "user_id": "@me:example.org",
                    "device_id": "ELEMENTDEV",
                },
            ), mock.patch.object(
                matrix_client.MatrixClient,
                "device_keys",
                return_value={
                    "device_keys": {
                        "@me:example.org": {
                            "ELEMENTDEV": {
                                "user_id": "@me:example.org",
                                "device_id": "ELEMENTDEV",
                            }
                        }
                    }
                },
            ):
                with self.assertRaises(MatrixClientError) as ctx:
                    NioMatrixClient(
                        "https://matrix.example.org",
                        "TOKEN",
                        store_path=tmp,
                    )
                self.assertIn("already has E2EE keys", str(ctx.exception))

    def test_missing_device_id_is_an_error(self):
        with mock.patch.object(
            matrix_client.MatrixClient,
            "whoami",
            return_value={"user_id": "@me:example.org"},
        ):
            with self.assertRaises(MatrixClientError):
                NioMatrixClient(
                    "https://matrix.example.org",
                    "TOKEN",
                    store_path="/tmp/unused-store",
                )


if __name__ == "__main__":
    unittest.main()
