"""Matrix video-link inline plugin.

Watches joined rooms for messages containing links to videos on known video
services (YouTube, Vimeo, Facebook, Instagram, TikTok, Twitch, ...). For each
video link (or already-attached Matrix video) it posts an entry into a private
"Video embeds" room that only the operator's account is a member of.

- If the original event already carries a Matrix video (`msgtype: m.video`
  with an `mxc://` URL, e.g. from a bridge), the same `m.video` event content
  is copied into the private room — no download or re-upload needed.
- Otherwise the video URL is added as an `org.matrix.custom.html` message
  containing a link and an `<iframe>` (no video download/storage). Note that
  many Matrix clients strip `<iframe>` from custom HTML and will show only the
  link.
"""

import argparse
import getpass
import html
import json
import os
import sys
import time
import urllib.parse

from embed_resolver import iframe_html_from_src, resolve_embed
from link_utils import extract_urls, is_video_link
from matrix_client import MatrixClientError, resolve_homeserver

DEFAULT_HOMESERVER = "https://continuwuity.org"
DEFAULT_EMBED_ROOM_NAME = "Video embeds"
DEFAULT_EMBED_ROOM_TOPIC = (
    "Private feed of video embeds posted by matrix-video-embed"
)
ACCOUNT_DATA_TYPE = "org.matrix.video_embed"
DEFAULT_POLL_INTERVAL = 5.0
PLACEHOLDER_TOKEN = "YOUR_ACCESS_TOKEN"
MAX_PROCESSED = 10000

# Only ask /sync for the room timeline (up to 100 events per room per sync) and
# skip presence/account data where possible. Kept minimal for compatibility.
SYNC_FILTER = {"room": {"timeline": {"limit": 100}}}

SKIP_MSGTYPES = {
    "m.fully_read",
    "m.ignored",
    "m.redacted",
    "m.redaction",
    "m.message_reference",
    "m.audio",
    "m.file",
}


def load_config(path):
    with open(path) as f:
        return json.load(f)


def message_permalink(room_id, event_id):
    """Build a matrix.to permalink for a room event (opens room + message)."""
    if not room_id or not event_id:
        return None
    link = "https://matrix.to/#/%s/%s" % (room_id, event_id)
    if ":" in room_id:
        server = room_id.split(":", 1)[1]
        if server:
            link += "?via=" + urllib.parse.quote(server, safe="")
    return link


def build_content(url, embed, permalink=None):
    """Build the content of the outgoing link message."""
    safe_url = html.escape(url, quote=True)
    parts = ['<p><a href="%s">%s</a></p>' % (safe_url, html.escape(url))]
    if embed:
        if "src" in embed:
            safe_src = html.escape(embed["src"], quote=True)
            parts.append(iframe_html_from_src(safe_src))
        elif "html" in embed:
            # oEmbed HTML comes from the provider; keep as-is.
            parts.append(embed["html"])
    body = url
    if permalink:
        safe_link = html.escape(permalink, quote=True)
        parts.append(
            '<p><a href="%s">Open original message</a></p>' % safe_link
        )
        body = "%s\n\nOpen original message: %s" % (url, permalink)
    return {
        "msgtype": "m.text",
        "body": body,
        "format": "org.matrix.custom.html",
        "formatted_body": "".join(parts),
    }


def collect_video_urls(event):
    """Return the video share URLs found in a message event."""
    content = event.get("content", {})
    urls = []
    body = content.get("body", "")
    for url in extract_urls(body):
        if url not in urls:
            urls.append(url)
    external = content.get("external_url")
    if external and external not in urls:
        urls.append(external)
    return [url for url in urls if is_video_link(url)]


def attached_video_content(event, permalink=None):
    """If the event already carries an m.video with an mxc URL, return a copy."""
    content = event.get("content", {})
    if content.get("msgtype") != "m.video":
        return None
    url = content.get("url")
    if not (isinstance(url, str) and url.startswith("mxc://")):
        url = None
    file_obj = content.get("file")
    has_file = isinstance(file_obj, dict) and str(file_obj.get("url", "")).startswith(
        "mxc://"
    )
    if url is None and not has_file:
        return None
    caption = content.get("body") or content.get("filename") or "video"
    forwarded = {
        "msgtype": "m.video",
        "body": caption,
    }
    if url is not None:
        forwarded["url"] = url
    if has_file:
        forwarded["file"] = file_obj
    for key in ("filename", "info"):
        if key in content:
            forwarded[key] = content[key]
    if permalink:
        safe_link = html.escape(permalink, quote=True)
        forwarded["body"] = "%s\n\nOpen original message: %s" % (
            caption,
            permalink,
        )
        forwarded["format"] = "org.matrix.custom.html"
        forwarded["formatted_body"] = '%s<br><a href="%s">Open original message</a>' % (
            html.escape(caption),
            safe_link,
        )
    return forwarded


class VideoInlinePlugin:
    def __init__(self, client, user_id=None, rooms=None, embed_room=None,
                 embed_room_name=DEFAULT_EMBED_ROOM_NAME,
                 embed_room_topic=DEFAULT_EMBED_ROOM_TOPIC):
        self.client = client
        self.user_id = user_id
        self.rooms = rooms  # None means all joined rooms
        self.embed_room = embed_room
        self.embed_room_name = embed_room_name
        self.embed_room_topic = embed_room_topic
        self.since = None
        self._whoami_checked = False
        self._embed_room_allowed_cache = {}
        self.processed = set()  # (event_id, key) pairs already handled

    # -- private embed room ------------------------------------------------

    def _resolve_user_id(self):
        """Determine the authenticated user id (authoritative via whoami)."""
        if self.user_id and self._whoami_checked:
            return self.user_id
        self._whoami_checked = True
        try:
            who = self.client.whoami()
        except Exception as exc:
            print("whoami failed: %s" % exc, file=sys.stderr)
            return self.user_id
        uid = who.get("user_id") if isinstance(who, dict) else None
        if uid:
            self.user_id = uid
        return self.user_id

    def _embed_room_allowed(self, room_id):
        """Refuse encrypted embed rooms unless E2EE support is available."""
        if room_id in self._embed_room_allowed_cache:
            return self._embed_room_allowed_cache[room_id]
        if getattr(self.client, "supports_e2ee", False):
            self._embed_room_allowed_cache[room_id] = True
            return True
        try:
            encrypted = self.client.is_room_encrypted(room_id)
        except Exception as exc:
            print(
                "warning: could not check encryption of embed room %s: %s"
                % (room_id, exc),
                file=sys.stderr,
            )
            return True
        if encrypted:
            print(
                "embed room %s is encrypted; this client cannot post E2EE "
                "messages. Create an unencrypted private room and set "
                "MATRIX_EMBED_ROOM to its full room ID." % room_id,
                file=sys.stderr,
            )
            self._embed_room_allowed_cache[room_id] = False
            return False
        self._embed_room_allowed_cache[room_id] = True
        return True

    def _room_is_joined(self, room_id):
        """Return True/False if known, or None when membership cannot be checked."""
        joined_rooms = getattr(self.client, "joined_rooms", None)
        if not callable(joined_rooms):
            return None
        try:
            joined = joined_rooms()
        except Exception as exc:
            print(
                "warning: could not list joined rooms to verify embed room %s: %s"
                % (room_id, exc),
                file=sys.stderr,
            )
            return None
        if isinstance(joined, (list, tuple, set)) and room_id in joined:
            return True
        # Some homeservers can lag or omit rooms from /joined_rooms. Fall back
        # to reading the m.room.member state for the token's own user.
        membership = getattr(self.client, "room_membership", None)
        if not callable(membership):
            return False if isinstance(joined, (list, tuple, set)) else None
        user_id = self._resolve_user_id()
        if not user_id:
            return False
        try:
            state = membership(room_id, user_id)
        except Exception as exc:
            print(
                "warning: could not check membership in embed room %s: %s"
                % (room_id, exc),
                file=sys.stderr,
            )
            return False
        if isinstance(state, dict):
            state = state.get("membership")
        return state == "join"

    def _configured_embed_room_error(self, room_id):
        user_id = self._resolve_user_id() or "unknown account"
        msg = "embed room %s is not joined by %s; make sure MATRIX_EMBED_ROOM matches a room that account is in, or unset it to auto-create a private embed room" % (room_id, user_id)
        joined_rooms = getattr(self.client, "joined_rooms", None)
        if callable(joined_rooms):
            try:
                joined = joined_rooms()
                if isinstance(joined, (list, tuple, set)) and joined:
                    msg += " (joined rooms: %s)" % ", ".join(sorted(joined))
            except Exception as exc:
                msg += " (could not list joined rooms)"
        print(msg, file=sys.stderr)

    def ensure_embed_room(self):
        """Find or create the private room that holds the embeds."""
        if self.embed_room:
            if self._room_is_joined(self.embed_room) is False:
                self._configured_embed_room_error(self.embed_room)
                return None
            return self.embed_room if self._embed_room_allowed(self.embed_room) else None
        if not self._resolve_user_id():
            print("could not determine user id for embed room", file=sys.stderr)
            return None
        try:
            data = self.client.get_account_data(self.user_id, ACCOUNT_DATA_TYPE)
        except Exception:
            data = None
        room_id = data.get("room_id") if isinstance(data, dict) else None
        if room_id:
            if self._room_is_joined(room_id) is False:
                # The previous embed room was deleted or left; the homeserver
                # rejects sends to it (e.g. "room of unknown version").
                print(
                    "stored embed room %s is no longer joined; creating a new "
                    "private embed room" % room_id,
                    file=sys.stderr,
                )
            else:
                self.embed_room = room_id
                if not self._embed_room_allowed(room_id):
                    return None
                print("using embed room %s (account data)" % room_id, flush=True)
                return room_id
        try:
            room_id = self.client.create_room(
                self.embed_room_name, topic=self.embed_room_topic
            )
        except Exception as exc:
            print("failed to create embed room: %s" % exc, file=sys.stderr)
            return None
        if not room_id:
            print("failed to create embed room: no room_id returned", file=sys.stderr)
            return None
        self.embed_room = room_id
        print(
            "created private embed room %s (%s)" % (room_id, self.embed_room_name),
            flush=True,
        )
        try:
            self.client.set_account_data(
                self.user_id, ACCOUNT_DATA_TYPE, {"room_id": room_id}
            )
        except Exception as exc:
            print("warning: could not save embed room id: %s" % exc, file=sys.stderr)
        return room_id

    # -- event handling ----------------------------------------------------

    def should_handle(self, event):
        """Decide whether an event should be inspected for video links."""
        if event.get("type") != "m.room.message":
            return False
        if self.embed_room and event.get("room_id") == self.embed_room:
            return False  # never re-process our own embed room
        content = event.get("content", {})
        msgtype = content.get("msgtype", "m.text")
        if msgtype in SKIP_MSGTYPES:
            return False
        return True

    def _remember(self, key):
        self.processed.add(key)
        if len(self.processed) > MAX_PROCESSED:
            self.processed.clear()
            self.processed.add(key)

    def _send(self, content):
        room_id = self.embed_room
        if not room_id:
            return
        try:
            self.client.send_message(room_id, content)
        except Exception as exc:
            print("failed to send embed message: %s" % exc, file=sys.stderr)

    def handle_event(self, event):
        if not self.should_handle(event):
            return
        raw_event_id = event.get("event_id", "")
        event_id = raw_event_id
        if not event_id and event.get("type") == "m.room.message":
            # still allow events without an id, just dedupe by content
            event_id = "%s:%s" % (
                event.get("sender", ""),
                event.get("origin_server_ts", ""),
            )
        permalink = message_permalink(event.get("room_id"), raw_event_id)

        video = attached_video_content(event, permalink)
        urls = [] if video is not None else collect_video_urls(event)
        if video is None and not urls:
            return
        if not self.ensure_embed_room():
            return

        if video is not None:
            key = (event_id, "m.video")
            if key in self.processed:
                return
            self._remember(key)
            self._send(video)
            return

        for url in urls:
            key = (event_id, url)
            if key in self.processed:
                continue
            self._remember(key)
            embed = resolve_embed(url)
            self._send(build_content(url, embed, permalink))

    # -- main loop ---------------------------------------------------------

    def run_once(self, process_initial=True):
        """Perform one /sync pass and return the number of timeline events seen.

        When ``process_initial`` is false and no ``since`` token exists yet, the
        first sync only establishes a baseline token (existing history is not
        replayed into the embed room).
        """
        if self.embed_room is None:
            self.ensure_embed_room()
        first_sync = self.since is None
        resp = self.client.sync(since=self.since, filter_dict=SYNC_FILTER)
        if not isinstance(resp, dict):
            return 0
        next_batch = resp.get("next_batch")
        if next_batch:
            self.since = next_batch
        if first_sync and not process_initial:
            return 0

        handled = 0
        join = (resp.get("rooms") or {}).get("join") or {}
        for room_id, room in join.items():
            if self.embed_room and room_id == self.embed_room:
                continue  # don't scan the embed room for links
            if self.rooms is not None and room_id not in self.rooms:
                continue
            timeline = (room or {}).get("timeline") or {}
            for event in timeline.get("events") or []:
                if not isinstance(event, dict):
                    continue
                event = dict(event)
                event.setdefault("room_id", room_id)
                try:
                    self.handle_event(event)
                except Exception as exc:
                    print("failed to handle event: %s" % exc, file=sys.stderr)
                handled += 1
        return handled

    def run(self, poll_interval=DEFAULT_POLL_INTERVAL):
        while True:
            try:
                self.run_once(process_initial=False)
            except Exception as exc:
                print("sync failed: %s" % exc, file=sys.stderr)
            time.sleep(poll_interval)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Matrix video link inline plugin")
    parser.add_argument("--config", default=None, help="path to JSON config")
    parser.add_argument("--room", action="append", help="room to watch (repeatable)")
    parser.add_argument("--once", action="store_true", help="run a single sync pass")
    parser.add_argument("--poll-interval", type=float, default=None)
    parser.add_argument("--embed-room", default=None, help="private room for embeds")
    parser.add_argument(
        "--login",
        action="store_true",
        help="log in a new dedicated device and print its access token",
    )
    parser.add_argument("--user", default=None, help="user id for --login")
    parser.add_argument(
        "--device-name",
        default="matrix-video-embed",
        help="device display name for --login",
    )
    args = parser.parse_args(argv)

    config = {}
    if args.config is None and os.path.exists("config.json"):
        args.config = "config.json"
    if args.config:
        config = load_config(args.config)

    # Environment variables take precedence over the config file.
    homeserver = (
        os.environ.get("MATRIX_HOMESERVER")
        or config.get("homeserver")
        or DEFAULT_HOMESERVER
    )
    resolved = resolve_homeserver(homeserver)

    if args.login:
        return run_login(args, config, resolved)

    access_token = os.environ.get("MATRIX_ACCESS_TOKEN") or config.get("access_token")
    if not access_token or access_token == PLACEHOLDER_TOKEN:
        print(
            "access_token is required in the config or MATRIX_ACCESS_TOKEN",
            file=sys.stderr,
        )
        return 1
    user_id = os.environ.get("MATRIX_USER_ID") or config.get("user_id") or None
    if user_id in ("", "@bot:example.org", "@you:continuwuity.org"):
        user_id = None

    rooms = args.room or None
    if not rooms and os.environ.get("MATRIX_ROOMS"):
        rooms = [r.strip() for r in os.environ["MATRIX_ROOMS"].split(",") if r.strip()]
    if not rooms:
        rooms = config.get("rooms") or None

    embed_room = (
        args.embed_room
        or os.environ.get("MATRIX_EMBED_ROOM")
        or config.get("embed_room")
        or None
    )
    embed_room_name = (
        os.environ.get("MATRIX_EMBED_ROOM_NAME")
        or config.get("embed_room_name")
        or DEFAULT_EMBED_ROOM_NAME
    )

    poll_interval = args.poll_interval
    if poll_interval is None:
        raw_interval = os.environ.get("MATRIX_POLL_INTERVAL")
        if raw_interval is None:
            raw_interval = config.get("poll_interval")
        try:
            poll_interval = (
                float(raw_interval)
                if raw_interval is not None
                else DEFAULT_POLL_INTERVAL
            )
        except (TypeError, ValueError):
            poll_interval = DEFAULT_POLL_INTERVAL
    if poll_interval <= 0:
        poll_interval = DEFAULT_POLL_INTERVAL

    store_path = (
        os.environ.get("MATRIX_STORE_PATH")
        or config.get("store_path")
        or "./matrix-store"
    )
    crypto_key = (
        os.environ.get("MATRIX_CRYPTO_KEY")
        or config.get("crypto_key")
        or "matrix-video-embed"
    )

    try:
        from nio_client import NioMatrixClient
    except Exception as exc:
        print(
            "matrix-nio with E2EE support is required (pip install -r "
            "requirements.txt): %s" % exc,
            file=sys.stderr,
        )
        return 1
    try:
        client = NioMatrixClient(
            resolved,
            access_token,
            user_id=user_id,
            store_path=store_path,
            pickle_key=crypto_key,
        )
    except MatrixClientError as exc:
        print("matrix client setup failed: %s" % exc, file=sys.stderr)
        return 1

    try:
        who = client.whoami()
        if isinstance(who, dict):
            print("authenticated as %s" % who.get("user_id"), flush=True)
    except Exception as exc:
        print("warning: whoami failed: %s" % exc, file=sys.stderr)

    plugin = VideoInlinePlugin(
        client,
        user_id=client.user_id,
        rooms=rooms,
        embed_room=embed_room,
        embed_room_name=embed_room_name,
    )
    try:
        if args.once:
            try:
                plugin.run_once(process_initial=True)
            except Exception as exc:
                print("sync failed: %s" % exc, file=sys.stderr)
                return 1
        else:
            plugin.run(poll_interval)
    except KeyboardInterrupt:
        return 0
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    return 0


def run_login(args, config, resolved_homeserver):
    """Log in a fresh device and print credentials for compose/env usage."""
    user_id = (
        args.user
        or os.environ.get("MATRIX_LOGIN_USER")
        or os.environ.get("MATRIX_USER_ID")
        or config.get("user_id")
    )
    if not user_id or user_id in ("@you:continuwuity.org", "@bot:example.org"):
        print("user id is required (--user @you:server)", file=sys.stderr)
        return 1
    password = os.environ.get("MATRIX_PASSWORD")
    if not password:
        password = getpass.getpass("Matrix password for %s: " % user_id)
    try:
        from nio_client import login_with_password
    except Exception as exc:
        print(
            "matrix-nio with E2EE support is required (pip install -r "
            "requirements.txt): %s" % exc,
            file=sys.stderr,
        )
        return 1
    try:
        result = login_with_password(
            resolved_homeserver, user_id, password, args.device_name
        )
    except MatrixClientError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("Login successful (device %s, name %r)." % (
        result["device_id"], args.device_name
    ))
    print("Set these environment variables for the plugin:")
    print("MATRIX_USER_ID=%s" % result["user_id"])
    print("MATRIX_ACCESS_TOKEN=%s" % result["access_token"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
