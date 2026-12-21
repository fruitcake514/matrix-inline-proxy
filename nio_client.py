"""Matrix client backed by matrix-nio, with end-to-end encryption support.

The plugin's event-handling logic is synchronous. This module exposes the same
method surface as :class:`matrix_client.MatrixClient` but runs a persistent
asyncio event loop internally and drives a single matrix-nio ``AsyncClient``.
That client owns the Olm/Megolm crypto store (persisted under ``store_path``),
uploads/claims device keys, decrypts incoming Megolm events and encrypts
outgoing messages for encrypted rooms.
"""

import asyncio
import os
import sys
import time

from nio import (
    AsyncClient,
    AsyncClientConfig,
    ErrorResponse,
    KeysClaimResponse,
    KeysQueryResponse,
    KeysUploadResponse,
    MegolmEvent,
    RoomPreset,
    RoomVisibility,
)

from matrix_client import API_PREFIX, MatrixClient, MatrixClientError

MAX_PENDING_ENCRYPTED = 500
DEFAULT_CRYPTO_KEY = "matrix-video-embed"
KEY_REQUEST_RETRY_SECONDS = 300


class NioMatrixClient:
    """Synchronous facade over matrix-nio with E2EE enabled."""

    supports_e2ee = True

    def __init__(
        self,
        homeserver,
        access_token,
        user_id=None,
        device_id=None,
        store_path="./matrix-store",
        pickle_key=DEFAULT_CRYPTO_KEY,
    ):
        self.homeserver = homeserver.rstrip("/")
        self.access_token = access_token
        self.user_id = user_id
        self.store_path = store_path
        self.pickle_key = pickle_key or DEFAULT_CRYPTO_KEY
        self._loop = asyncio.new_event_loop()
        # urllib-based helper for endpoints nio does not wrap (account data,
        # room encryption state). It is also used for the initial whoami.
        self._http = MatrixClient(self.homeserver, access_token, user_id)
        self._client = None
        self._pending_encrypted = []
        self._warned_encrypted = set()
        self._key_request_times = {}
        self._initialize(device_id)

    # -- setup / teardown --------------------------------------------------

    def _initialize(self, device_id):
        try:
            who = self._http.whoami()
        except Exception as exc:
            raise MatrixClientError("whoami failed: %s" % exc) from exc
        uid = who.get("user_id") if isinstance(who, dict) else None
        did = device_id or (who.get("device_id") if isinstance(who, dict) else None)
        if not uid:
            raise MatrixClientError("whoami did not return a user_id")
        if self.user_id and self.user_id != uid:
            print(
                "warning: MATRIX_USER_ID %s does not match token owner %s; "
                "using %s" % (self.user_id, uid, uid),
                file=sys.stderr,
            )
        self.user_id = uid
        if not did:
            raise MatrixClientError(
                "could not determine the device id for this access token; "
                "log in a dedicated device with --login"
            )
        self.device_id = did
        try:
            os.makedirs(self.store_path, exist_ok=True)
        except OSError as exc:
            raise MatrixClientError(
                "could not create crypto store directory %s: %s"
                % (self.store_path, exc)
            ) from exc
        self._check_existing_device_keys(uid, did)
        try:
            config = AsyncClientConfig(
                encryption_enabled=True,
                store_sync_tokens=False,
                pickle_key=self.pickle_key,
            )
            client = AsyncClient(
                self.homeserver,
                user=uid,
                device_id=None,
                store_path=self.store_path,
                config=config,
            )
            client.restore_login(uid, did, self.access_token)
        except Exception as exc:
            raise MatrixClientError(
                "failed to initialise the E2EE crypto store: %s" % exc
            ) from exc
        if not client.olm or not client.store:
            raise MatrixClientError(
                "matrix-nio E2EE support is not available; install "
                "matrix-nio[e2e] (see requirements.txt)"
            )
        self._client = client

    def _check_existing_device_keys(self, user_id, device_id):
        """Refuse to overwrite E2EE keys of an existing device.

        If our local crypto store has no database yet, but the homeserver
        already has device keys for this device id (for example because the
        token was copied from an Element session), creating a new Olm account
        would replace that device's keys and break Element's E2EE. Require a
        dedicated login instead.
        """
        db_path = os.path.join(
            self.store_path, "%s_%s.db" % (user_id, device_id)
        )
        if os.path.exists(db_path):
            return
        try:
            response = self._http.device_keys(user_id, [device_id])
        except Exception as exc:
            raise MatrixClientError(
                "could not check whether device %s already has E2EE keys: %s"
                % (device_id, exc)
            ) from exc
        keys = response.get("device_keys") if isinstance(response, dict) else None
        user_devices = keys.get(user_id) if isinstance(keys, dict) else None
        if isinstance(user_devices, dict) and device_id in user_devices:
            raise MatrixClientError(
                "device %s already has E2EE keys on the homeserver but there "
                "is no local crypto store for it. This usually means the "
                "access token was copied from an existing Element session; "
                "using it would overwrite that device's keys. Create a "
                "dedicated plugin device with `python3 main.py --login "
                "--user <your user id>` and use its access token. If you "
                "intentionally lost the plugin's own crypto store, log in a "
                "fresh device as well." % device_id
            )

    def close(self):
        if self._client is not None:
            try:
                self._run(self._client.close())
            except Exception:
                pass
        if not self._loop.is_closed():
            try:
                self._loop.close()
            except Exception:
                pass

    def _run(self, coroutine):
        return self._loop.run_until_complete(coroutine)

    @staticmethod
    def _check_response(response, action):
        if isinstance(response, ErrorResponse):
            status = getattr(response, "status_code", None)
            if isinstance(status, str) and status.isdigit():
                status = int(status)
            raise MatrixClientError(
                "%s failed: %s" % (action, response), status=status
            )
        return response

    # -- API used by the plugin -------------------------------------------

    def whoami(self):
        return {"user_id": self.user_id, "device_id": self.device_id}

    def joined_rooms(self):
        return self._http.joined_rooms()

    def is_room_encrypted(self, room_id):
        return self._http.is_room_encrypted(room_id)

    def get_account_data(self, user_id, data_type):
        return self._http.get_account_data(user_id, data_type)

    def set_account_data(self, user_id, data_type, content):
        return self._http.set_account_data(user_id, data_type, content)

    def create_room(self, name, topic=None):
        async def _create():
            return await self._client.room_create(
                visibility=RoomVisibility.private,
                name=name,
                topic=topic,
                preset=RoomPreset.trusted_private_chat,
                invite=[],
            )

        response = self._run(_create())
        self._check_response(response, "create room")
        return getattr(response, "room_id", None)

    def send_message(self, room_id, content, event_type="m.room.message"):
        room = self._client.rooms.get(room_id)
        if room is None:
            # nio's room_send requires the room to be known from sync state
            # whenever the Olm machine is loaded, even for unencrypted rooms
            # (e.g. a just-created embed room on the first sync). For an
            # unencrypted room we can safely send directly; an encrypted room
            # must be synced first so nio can encrypt it.
            if self._http.is_room_encrypted(room_id):
                raise MatrixClientError(
                    "room %s is encrypted but its state has not been synced yet"
                    % room_id
                )
            return self._http.send_message(room_id, content, event_type=event_type)

        async def _send():
            return await self._client.room_send(
                room_id,
                event_type,
                content,
                ignore_unverified_devices=True,
            )

        response = self._run(_send())
        self._check_response(response, "send message")
        return getattr(response, "event_id", None)

    def sync(self, since=None, timeout_ms=0, filter_dict=None):
        async def _do_sync():
            response = await self._client.sync(
                timeout=timeout_ms or 0,
                sync_filter=filter_dict,
                since=since,
            )
            self._check_response(response, "sync")
            await self._maintain_e2ee()
            return response

        response = self._run(_do_sync())
        raw, undecrypted = self._sync_to_raw(
            response, incremental=since is not None
        )
        if undecrypted:
            try:
                self._run(self._request_missing_keys(undecrypted))
            except Exception as exc:
                print(
                    "warning: could not request missing room keys: %s" % exc,
                    file=sys.stderr,
                )
        self._retry_pending_encrypted(raw)
        return raw

    # -- E2EE maintenance --------------------------------------------------

    async def _maintain_e2ee(self):
        client = self._client
        try:
            if client.should_upload_keys:
                await self._upload_keys(client)
            if client.should_query_keys:
                await self._query_keys(client)
            if client.should_claim_keys:
                users = client.get_users_for_key_claiming()
                if users:
                    await self._claim_keys(client, users)
            if client.outgoing_to_device_messages:
                responses = await client.send_to_device_messages()
                for resp in responses:
                    self._warn_e2ee_response(resp, "to-device send")
        except Exception as exc:
            print("warning: E2EE key maintenance failed: %s" % exc, file=sys.stderr)
        try:
            self._trust_own_devices(client)
        except Exception as exc:
            print(
                "warning: could not update own-device trust: %s" % exc,
                file=sys.stderr,
            )

    def _trust_own_devices(self, client):
        """Mark the operator's other devices as verified in our store.

        matrix-nio only accepts m.forwarded_room_key events (how another
        Element session answers our room key request) from a device that is
        marked verified and belongs to the same user. This plugin has no
        interactive verification UI, so it trusts the account's own devices.
        """
        olm = getattr(client, "olm", None)
        device_store = getattr(olm, "device_store", None)
        if olm is None or device_store is None:
            return
        active = getattr(device_store, "active_user_devices", None)
        if not callable(active):
            return
        for device in list(active(self.user_id)):
            device_id = getattr(device, "device_id", None)
            if not device_id or device_id == self.device_id:
                continue
            if getattr(device, "verified", False):
                continue
            verified = olm.verify_device(device)
            if verified:
                print(
                    "trusting own device %s for forwarded room keys" % device_id,
                    file=sys.stderr,
                )

    # Some homeservers (e.g. Conduit/Conduwuit/Continuwuity) omit empty map
    # fields such as "device_keys" / "one_time_keys" from key endpoint
    # responses. matrix-nio's response validation requires those fields and
    # turns such responses into "unknown error" failures, so the key requests
    # are made directly and the nio response objects built with empty-map
    # defaults before being handed to the Olm machine.

    def _key_request(self, endpoint, body):
        data = self._http._request("POST", API_PREFIX + endpoint, body=body)
        return data if isinstance(data, dict) else {}

    async def _upload_keys(self, client):
        keys_dict = client.olm.share_keys()
        data = self._key_request("keys/upload", keys_dict)
        counts = data.get("one_time_key_counts")
        if not isinstance(counts, dict):
            counts = {}
        uploaded_otks = len(keys_dict.get("one_time_keys") or {})
        response = KeysUploadResponse(
            int(counts.get("curve25519") or 0),
            int(counts.get("signed_curve25519") or uploaded_otks),
        )
        await client.receive_response(response)

    async def _query_keys(self, client):
        users = sorted(client.users_for_key_query)
        if not users:
            return
        data = self._key_request(
            "keys/query", {"device_keys": {user: [] for user in users}}
        )
        device_keys = data.get("device_keys")
        if not isinstance(device_keys, dict):
            device_keys = {}
        failures = data.get("failures")
        if not isinstance(failures, dict):
            failures = {}
        if failures:
            print(
                "warning: E2EE key query had failures: %s" % failures,
                file=sys.stderr,
            )
        response = KeysQueryResponse(device_keys, failures)
        await client.receive_response(response)
        # nio only clears users that appear in device_keys; the homeserver may
        # omit users with no devices, so mark the whole query as handled.
        for user in users:
            client.olm.users_for_key_query.discard(user)

    async def _claim_keys(self, client, users):
        payload = {
            user: {device: "signed_curve25519" for device in devices}
            for user, devices in users.items()
        }
        data = self._key_request("keys/claim", {"one_time_keys": payload})
        one_time_keys = data.get("one_time_keys")
        if not isinstance(one_time_keys, dict):
            one_time_keys = {}
        failures = data.get("failures")
        if not isinstance(failures, dict):
            failures = {}
        if failures:
            print(
                "warning: E2EE key claim had failures: %s" % failures,
                file=sys.stderr,
            )
        response = KeysClaimResponse(one_time_keys, failures)
        await client.receive_response(response)

    @staticmethod
    def _warn_e2ee_response(response, action):
        if isinstance(response, ErrorResponse):
            print(
                "warning: E2EE %s failed: %s" % (action, response),
                file=sys.stderr,
            )

    # -- sync response conversion -----------------------------------------

    @staticmethod
    def _event_to_raw(event, room_id):
        source = getattr(event, "source", None)
        if not isinstance(source, dict):
            return None
        event_type = source.get("type") or getattr(event, "type", None)
        if not event_type:
            return None
        content = source.get("content")
        if not isinstance(content, dict):
            content = getattr(event, "content", None)
        if not isinstance(content, dict):
            content = {}
        raw = {
            "type": event_type,
            "event_id": getattr(event, "event_id", None)
            or source.get("event_id", ""),
            "sender": getattr(event, "sender", None)
            or source.get("sender", ""),
            "origin_server_ts": getattr(event, "server_timestamp", None)
            or source.get("origin_server_ts", 0),
            "content": content,
            "room_id": room_id,
        }
        unsigned = source.get("unsigned")
        if isinstance(unsigned, dict):
            raw["unsigned"] = unsigned
        return raw

    def _sync_to_raw(self, response, incremental):
        raw = {
            "next_batch": getattr(response, "next_batch", ""),
            "rooms": {"join": {}},
        }
        undecrypted = []
        rooms = getattr(response, "rooms", None)
        join = getattr(rooms, "join", None) or {}
        for room_id, room_info in join.items():
            events = []
            timeline = getattr(room_info, "timeline", None)
            for event in getattr(timeline, "events", None) or []:
                if isinstance(event, MegolmEvent):
                    if incremental:
                        self._remember_pending_encrypted(room_id, event)
                        self._warn_encrypted_once(room_id, event)
                        undecrypted.append((room_id, event))
                    converted = self._event_to_raw(event, room_id)
                    if converted:
                        events.append(converted)
                    continue
                converted = self._event_to_raw(event, room_id)
                if converted:
                    events.append(converted)
            raw["rooms"]["join"][room_id] = {"timeline": {"events": events}}
        return raw, undecrypted

    def _remember_pending_encrypted(self, room_id, event):
        event_id = getattr(event, "event_id", None)
        if not event_id:
            return
        for _, pending in self._pending_encrypted:
            if getattr(pending, "event_id", None) == event_id:
                return
        if len(self._pending_encrypted) >= MAX_PENDING_ENCRYPTED:
            self._pending_encrypted.pop(0)
        self._pending_encrypted.append((room_id, event))

    def _warn_encrypted_once(self, room_id, event):
        session_id = getattr(event, "session_id", None) or getattr(
            event, "event_id", ""
        )
        key = (room_id, session_id)
        if key in self._warned_encrypted:
            return
        self._warned_encrypted.add(key)
        print(
            "could not decrypt encrypted messages for session %s in %s yet; "
            "requesting the room key from your other devices (make sure one of "
            "them shares keys with the plugin's device)"
            % (session_id, room_id),
            file=sys.stderr,
        )

    async def _request_missing_keys(self, events):
        """Ask our other devices to share missing Megolm sessions.

        matrix-nio does not automatically send m.room_key_request for
        undecryptable timeline events. Without a request it also refuses to
        accept forwarded keys, so new devices would never receive old
        sessions from the operator's other clients.
        """
        olm = self._client.olm
        if not olm:
            return
        store = getattr(olm, "inbound_group_store", None)
        outgoing = getattr(olm, "outgoing_key_requests", {})
        now = time.monotonic()
        for room_id, event in events:
            session_id = getattr(event, "session_id", None)
            sender_key = getattr(event, "sender_key", None)
            if not session_id or not sender_key:
                continue
            if store is not None and store.get(room_id, sender_key, session_id):
                continue
            if session_id in outgoing:
                continue
            last = self._key_request_times.get(session_id)
            if last is not None and now - last < KEY_REQUEST_RETRY_SECONDS:
                continue
            self._key_request_times[session_id] = now
            try:
                event.room_id = room_id
                response = await self._client.request_room_key(event)
                self._warn_e2ee_response(response, "room key request")
            except Exception as exc:
                print(
                    "warning: could not request room key for session %s in "
                    "%s: %s" % (session_id, room_id, exc),
                    file=sys.stderr,
                )

    def _retry_pending_encrypted(self, raw):
        olm = getattr(self._client, "olm", None)
        if not self._pending_encrypted or not olm:
            return
        store = getattr(olm, "inbound_group_store", None)
        remaining = []
        for room_id, event in self._pending_encrypted:
            sender_key = getattr(event, "sender_key", None)
            session_id = getattr(event, "session_id", None)
            # Skip sessions we still have no key for without calling
            # decrypt_megolm_event, which would log a warning on every poll.
            if (
                store is not None
                and sender_key
                and session_id
                and store.get(room_id, sender_key, session_id) is None
            ):
                remaining.append((room_id, event))
                continue
            try:
                decrypted = olm.decrypt_megolm_event(event, room_id)
            except Exception:
                decrypted = None
            converted = (
                self._event_to_raw(decrypted, room_id)
                if decrypted is not None
                else None
            )
            if converted is None:
                remaining.append((room_id, event))
                continue
            join = raw.setdefault("rooms", {}).setdefault("join", {})
            timeline = (
                join.setdefault(room_id, {})
                .setdefault("timeline", {})
                .setdefault("events", [])
            )
            timeline.append(converted)
        self._pending_encrypted = remaining


def login_with_password(
    homeserver, user_id, password, device_name="matrix-video-embed"
):
    """Log in a dedicated new device and return its credentials.

    Using a fresh device avoids conflicting with the E2EE keys of an existing
    Element session that shares the same device id.
    """

    async def _login():
        client = AsyncClient(homeserver, user=user_id)
        try:
            return await client.login(password=password, device_name=device_name)
        finally:
            await client.close()

    response = asyncio.run(_login())
    if isinstance(response, ErrorResponse):
        status = getattr(response, "status_code", None)
        if isinstance(status, str) and status.isdigit():
            status = int(status)
        raise MatrixClientError(
            "login failed: %s" % response, status=status
        )
    return {
        "user_id": response.user_id,
        "device_id": response.device_id,
        "access_token": response.access_token,
    }
