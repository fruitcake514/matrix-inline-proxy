"""Minimal Matrix client-server API client (stdlib only).

Uses the stable ``/_matrix/client/v3/`` API. A homeserver URL can be given as
either the Matrix API base itself (e.g. ``https://matrix.example.org``) or a
server name whose ``/.well-known/matrix/client`` document points at the API
base (e.g. ``https://example.org``); see :func:`resolve_homeserver`.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
import uuid

API_PREFIX = "/_matrix/client/v3/"
USER_AGENT = "matrix-video-embed/1.0"
DEFAULT_TIMEOUT = 30


class MatrixClientError(Exception):
    """Raised when a Matrix API request fails."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _get_json(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_homeserver(base_url, timeout=10):
    """Resolve a server URL via ``/.well-known/matrix/client`` if present.

    Falls back to the given URL unchanged when there is no well-known document
    or it cannot be fetched/parsed.
    """
    base = (base_url or "").rstrip("/")
    if not base:
        return base
    url = base + "/.well-known/matrix/client"
    try:
        data = _get_json(url, timeout)
    except Exception:
        return base
    hs = data.get("m.homeserver") if isinstance(data, dict) else None
    nested = hs.get("base_url") if isinstance(hs, dict) else None
    if isinstance(nested, str) and nested.strip():
        return nested.strip().rstrip("/")
    return base


class MatrixClient:
    """A tiny client for the Matrix HTTP API, enough for sync + send."""

    def __init__(self, homeserver, access_token, user_id=None):
        self.homeserver = homeserver.rstrip("/")
        self.access_token = access_token
        self.user_id = user_id

    # -- low level ---------------------------------------------------------

    def _request(self, method, path, body=None, timeout=DEFAULT_TIMEOUT):
        url = self.homeserver + path
        data = None
        headers = {
            "Authorization": "Bearer " + self.access_token,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise MatrixClientError(
                "%s %s -> HTTP %s: %s" % (method, path, exc.code, detail),
                status=exc.code,
            ) from exc
        except Exception as exc:
            raise MatrixClientError("%s %s failed: %s" % (method, path, exc)) from exc
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            return {}

    # -- API ---------------------------------------------------------------

    def whoami(self):
        return self._request("GET", API_PREFIX + "account/whoami")

    def joined_rooms(self):
        resp = self._request("GET", API_PREFIX + "joined_rooms")
        return sorted(resp.get("joined_rooms", []))

    def room_membership(self, room_id, user_id):
        """Return the user's membership state in a room, or None if unreadable."""
        path = (
            API_PREFIX
            + "rooms/"
            + urllib.parse.quote(room_id, safe="")
            + "/state/m.room.member/"
            + urllib.parse.quote(user_id, safe="")
        )
        try:
            data = self._request("GET", path)
        except MatrixClientError as exc:
            if exc.status in (403, 404):
                return None
            raise
        if not isinstance(data, dict):
            return None
        return data.get("membership")

    def create_room(self, name, topic=None):
        """Create a private room containing only the authenticated user."""
        body = {
            "name": name,
            "preset": "trusted_private_chat",
            "visibility": "private",
            "invite": [],
        }
        if topic:
            body["topic"] = topic
        resp = self._request(
            "POST", API_PREFIX + "createRoom", body=body
        )
        return resp.get("room_id")

    def _account_data_path(self, user_id, data_type):
        return (
            API_PREFIX
            + "user/"
            + urllib.parse.quote(user_id, safe="")
            + "/account_data/"
            + urllib.parse.quote(data_type, safe="")
        )

    def get_account_data(self, user_id, data_type):
        return self._request(
            "GET", self._account_data_path(user_id, data_type)
        )

    def set_account_data(self, user_id, data_type, content):
        return self._request(
            "PUT", self._account_data_path(user_id, data_type), body=content
        )

    def is_room_encrypted(self, room_id):
        """Return True if the room has an m.room.encryption state event."""
        path = (
            API_PREFIX
            + "rooms/"
            + urllib.parse.quote(room_id, safe="")
            + "/state/m.room.encryption"
        )
        try:
            self._request("GET", path)
        except MatrixClientError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    def device_keys(self, user_id, device_ids=None):
        """Query the homeserver for E2EE device keys of a user."""
        body = {"device_keys": {user_id: list(device_ids) if device_ids else []}}
        return self._request("POST", API_PREFIX + "keys/query", body=body)

    def sync(self, since=None, timeout_ms=0, filter_dict=None):
        """Call ``/sync`` and return the raw sync response."""
        params = {}
        if since:
            params["since"] = since
        if timeout_ms:
            params["timeout"] = str(int(timeout_ms))
        if filter_dict is not None:
            params["filter"] = json.dumps(filter_dict, separators=(",", ":"))
        path = API_PREFIX + "sync"
        if params:
            path += "?" + urllib.parse.urlencode(params)
        http_timeout = DEFAULT_TIMEOUT + max(0, timeout_ms) / 1000.0
        return self._request("GET", path, timeout=http_timeout)

    def send_message(self, room_id, content, event_type="m.room.message"):
        """Send a room event via ``PUT /rooms/{roomId}/send/{eventType}/{txnId}``."""
        txn = uuid.uuid4().hex
        path = (
            API_PREFIX
            + "rooms/"
            + urllib.parse.quote(room_id, safe="")
            + "/send/"
            + urllib.parse.quote(event_type, safe="")
            + "/"
            + txn
        )
        resp = self._request("PUT", path, body=content)
        return resp.get("event_id")
