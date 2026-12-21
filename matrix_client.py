"""Minimal Matrix client-server API client (stdlib only)."""

import json
import urllib.parse
import urllib.request
import uuid

API_PREFIX = "/_matrix/client/r0/"


class MatrixClientError(Exception):
    pass


class MatrixClient:
    """A tiny client for the Matrix HTTP API, enough for sync + send."""

    def __init__(self, homeserver, access_token, user_id=None):
        self.homeserver = homeserver.rstrip("/")
        self.access_token = access_token
        self.user_id = user_id

    # -- low level ---------------------------------------------------------

    def _request(self, method, path, token=None, body=None):
        url = self.homeserver + path
        data = None
        headers = {}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            if not raw:
                return {}
            try:
                return json.loads(raw)
            except ValueError:
                return {}

    # -- API ---------------------------------------------------------------

    def whoami(self):
        return self._request("GET", API_PREFIX + "whoami")

    def joined_rooms(self):
        resp = self._request("GET", API_PREFIX + "join")
        rooms = resp.get("join", {})
        return sorted(rooms.keys())

    def sync_room(self, room_id, since=None):
        """Sync one joined room, returning (events, next_batch)."""
        params = {}
        if since:
            params["since"] = since
        query = urllib.parse.urlencode(params)
        path = API_PREFIX + "join/" + urllib.parse.quote(room_id, safe="") + "/sync"
        if query:
            path += "?" + query
        resp = self._request("GET", path)
        rooms = resp.get("rooms", {}).get("join", {})
        if room_id not in rooms:
            return [], None
        room_data = rooms[room_id]
        events = []
        for event in room_data.get("events", []):
            events.append(event)
        return events, resp.get("next_batch")

    def send_message(self, room_id, content, msgtype="m.room.message"):
        """Send an m.room.message event. Returns the event_id."""
        txn = "$$%s" % uuid.uuid4().hex
        body = {"msgtype": msgtype, "content": content}
        resp = self._request(
            "POST",
            API_PREFIX + "rooms/" + urllib.parse.quote(room_id, safe="") + "/send/" + txn,
            token=self.access_token,
            body=body,
        )
        return resp.get("event_id")
