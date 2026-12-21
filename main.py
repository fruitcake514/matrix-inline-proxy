"""Matrix video-link inline plugin.

When a message in a watched room contains a link to a video on a known
video service (YouTube, Vimeo, Facebook, Instagram, TikTok, Twitch, ...),
the plugin resolves an embeddable source for that link and sends a new
message into the same room. The new message uses the "org.matrix.custom.html"
format (the same convention as the existing events you showed) and contains
an <iframe> so clients that render custom HTML display the video inline,
instead of the message just being a link.
"""

import argparse
import html
import json
import os
import sys
import time

from embed_resolver import iframe_html_from_src, resolve_embed
from link_utils import extract_urls, is_video_link
from matrix_client import MatrixClient

DEFAULT_HOMESERVER = "https://continuwuity.org"

SKIP_MSGTYPES = {
    "m.fully_read",
    "m.ignored",
    "m.redacted",
    "m.redaction",
    "m.message_reference",
}


def load_config(path):
    with open(path) as f:
        return json.load(f)


def build_content(url, embed):
    """Build the content of the outgoing m.room.message event."""
    safe_url = html.escape(url, quote=True)
    lines = ['<p><a href="%s">%s</a></p>' % (safe_url, html.escape(url))]
    if embed:
        if "src" in embed:
            lines.append(iframe_html_from_src(embed["src"]))
        elif "html" in embed:
            # oEmbed html is an <iframe> snippet; use it as-is.
            lines.append(embed["html"])
    formatted_body = "".join(lines)

    # Match the style of the existing events: a markdown-style link as the
    # plain body, HTML as formatted_body.
    body = "[%s](%s)" % (url, url)
    return {
        # m.ephemeral: the embed message is only visible to the sender,
        # i.e. to the operator's account (the one whose token is used).
        "msgtype": "m.ephemeral",
        "body": body,
        "format": "org.matrix.custom.html",
        "formatted_body": formatted_body,
        "info": {},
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


class VideoInlinePlugin:
    def __init__(self, client, user_id=None, rooms=None):
        self.client = client
        self.user_id = user_id
        self.rooms = rooms  # None means all joined rooms
        self.processed = set()  # (event_id, url) pairs already handled

    # -- event handling ----------------------------------------------------

    def should_handle(self, event):
        """Decide whether an event should be inspected for video links."""
        if event.get("type") != "m.room.message":
            return False
        sender = event.get("sender", "")
        if self.user_id and sender == self.user_id:
            return False  # ignore our own messages (echo suppression)
        content = event.get("content", {})
        msgtype = content.get("msgtype", "m.message")
        if msgtype in SKIP_MSGTYPES:
            return False
        # If the original message already carries media, don't double-post.
        if msgtype in ("m.video", "m.audio", "m.file"):
            return False
        return True

    def handle_event(self, event):
        if not self.should_handle(event):
            return
        event_id = event.get("event_id", "")
        for url in collect_video_urls(event):
            key = (event_id, url)
            if key in self.processed:
                continue
            self.processed.add(key)
            embed = resolve_embed(url)
            content = build_content(url, embed)
            room_id = event.get("room_id")
            if not room_id:
                continue
            try:
                self.client.send_message(room_id, content)
            except Exception as exc:  # pragma: no cover
                print("failed to send embed message: %s" % exc, file=sys.stderr)

    # -- main loop ---------------------------------------------------------

    def run_once(self):
        rooms = self.rooms
        if rooms is None:
            try:
                rooms = self.client.joined_rooms()
            except Exception as exc:
                print("failed to list rooms: %s" % exc, file=sys.stderr)
                return
        for room_id in rooms:
            try:
                events, _ = self.client.sync_room(room_id)
            except Exception as exc:
                print("sync failed for %s: %s" % (room_id, exc), file=sys.stderr)
                continue
            for event in events:
                self.handle_event(event)

    def run(self, poll_interval=5):
        while True:
            self.run_once()
            time.sleep(poll_interval)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Matrix video link inline plugin")
    parser.add_argument("--config", default=None, help="path to JSON config")
    parser.add_argument("--room", action="append", help="room to watch (repeatable)")
    parser.add_argument("--once", action="store_true", help="run a single sync pass")
    parser.add_argument("--poll-interval", type=float, default=5.0)
    args = parser.parse_args(argv)

    config = {}
    if args.config is None and os.path.exists("config.json"):
        args.config = "config.json"
    if args.config:
        config = load_config(args.config)
    homeserver = config.get("homeserver") or os.environ.get("MATRIX_HOMESERVER") or DEFAULT_HOMESERVER
    access_token = config.get("access_token") or os.environ.get("MATRIX_ACCESS_TOKEN")
    if not access_token:
        print("access_token is required in the config or MATRIX_ACCESS_TOKEN", file=sys.stderr)
        return 1
    user_id = config.get("user_id") or os.environ.get("MATRIX_USER_ID")
    rooms = args.room or config.get("rooms")
    if not rooms and os.environ.get("MATRIX_ROOMS"):
        rooms = [r.strip() for r in os.environ["MATRIX_ROOMS"].split(",") if r.strip()]

    client = MatrixClient(homeserver, access_token, user_id)
    plugin = VideoInlinePlugin(client, user_id=user_id, rooms=rooms)
    poll_interval = args.poll_interval
    if not args.once:
        env_interval = os.environ.get("MATRIX_POLL_INTERVAL")
        if env_interval:
            try:
                poll_interval = float(env_interval)
            except ValueError:
                pass
    if args.once:
        plugin.run_once()
    else:
        plugin.run(poll_interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
