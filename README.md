# matrix-video-embed

A small Matrix plugin (Python, standard library only) that makes shared video
links display inline.

When a message in a watched room contains a link to a video on a known video
service (YouTube, Vimeo, Facebook, Instagram, TikTok, Twitch, or any other
host recognised by the built-in list), the plugin resolves an embeddable
source for that link and sends a **new message** into the same room. The new
message uses the `org.matrix.custom.html` format (the same convention as the
existing events) and contains an `<iframe>`, so clients that render custom
HTML display the video inline instead of the message just being a link. The
new message is ephemeral (`m.ephemeral`), so only the operator's account
(the one whose access token the plugin uses) sees it, no matter who sent
the original message.

## What it does

- Watches all rooms the bot user has joined (or a specific list via `--room`
  or the `rooms` config key).
- On new `m.room.message` events (from any sender except the bot itself),
  extracts URLs from the message body and from `external_url`.
- For each URL that `is_video_link` recognises, tries to resolve an embed:
  - YouTube: `https://www.youtube.com/embed/<id>` (from `watch?v=`, `youtu.be/`,
    `/shorts/`, `/live/`, `/embed/` URLs).
  - Vimeo: `https://player.vimeo.com/video/<id>`.
  - Other known providers: falls back to their oEmbed endpoint, which
    returns an HTML snippet containing an `<iframe>`.
- Sends a new message like:

```json
{
  "msgtype": "m.room.message",
  "content": {
    "msgtype": "m.ephemeral",
    "body": "[https://www.youtube.com/watch?v=abc123](https://www.youtube.com/watch?v=abc123)",
    "format": "org.matrix.custom.html",
    "formatted_body": "<p><a href=\"https://www.youtube.com/watch?v=abc123\">https://www.youtube.com/watch?v=abc123</a></p><iframe src=\"https://www.youtube.com/embed/abc123\" ...></iframe>",
    "info": {}
  }
}
```

If no embed could be resolved, the sent message still contains the link
(no `<iframe>`), so the video link is not lost.

## Setup

1. Generate a Matrix access token for the operator's account (e.g. from
   Element or `POST /_matrix/client/r0/login` with a password, or use the
   `access_token` from an existing session). Because the embed message is
   ephemeral, it is only visible to this account.
2. Create a config file (see `config.json`):

```json
{
  "homeserver": "https://continuwuity.org",
  "access_token": "YOUR_ACCESS_TOKEN",
  "user_id": "@bot:example.org"
}
```

3. Run:

```sh
python3 main.py --config config.json
```

Options:
- `--config PATH` — config file (default: none; config is required).
- `--room ID` — restrict to a room (repeatable).
- `--once` — run a single sync pass instead of polling.
- `--poll-interval SECONDS` — polling interval (default 5).

The operator's account needs permission to read the rooms and send messages in them.

## Appservice registration

This plugin does **not** need to register as a Matrix appservice. It uses a
user access token (the operator's account) and the standard
client-server API (`/join/{roomId}/sync`, `/send/{txn}`), so no appservice
registration is required.

If you ever want to run it as an appservice instead (e.g. to receive events
without polling), the general steps are:

1. Generate an appservice registration (`POST /_matrix/client/r0/register`
   against your homeserver) or copy an existing registration file.
2. Install the appservice on the homeserver (Synapse: add it to
   `registration.yaml` / `homeserver.yaml` under `appservice` config).
3. Restart the homeserver.

For this plugin, none of that is needed.

## Notes / limitations

- Only stdlib Python is used; no dependencies.
- Embed resolution is best-effort: YouTube and Vimeo are resolved directly,
  other providers via oEmbed. If resolution fails, no iframe is added.
- The plugin ignores its own messages (to avoid loops) and messages that
  already carry media (`m.video`, `m.audio`, `m.file`).
- Already-processed (event, URL) pairs are skipped, so replays don't
  duplicate messages.

## Tests

Run the unit tests with:

```sh
python3 -m unittest discover -s . -p "test_*.py"
```

## Docker

Build and run with environment variables:

```sh
docker build -t matrix-video-embed .
docker run -e MATRIX_ACCESS_TOKEN=... -e MATRIX_HOMESERVER=https://continuwuity.org matrix-video-embed
```

Or with docker compose (see `docker-compose.yml`):

```sh
MATRIX_ACCESS_TOKEN=... docker compose up -d
```

Or with a config file:

```sh
docker run -v "$PWD/config.json:/app/config.json:ro" matrix-video-embed
```

(`--config config.json` is used by default inside the container, so mount the file to `/app/config.json`.)
