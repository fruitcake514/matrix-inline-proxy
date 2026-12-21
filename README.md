# matrix-video-embed

A small Matrix plugin (Python, standard library only) that collects shared
video links into a **private "Video embeds" room** that only you (the operator)
are a member of.

It watches the rooms your account is in. When a message contains a link to a
video on a known service (YouTube, Vimeo, Facebook, Instagram, TikTok, Twitch,
or any recognised video URL path), or when a bridge already attached a Matrix
video (`m.video` with an `mxc://` URL), it posts an entry into your private
embed room:

- **Bridged videos (`m.video` events)** are forwarded as `m.video` with the
  same `mxc://` URL and `info` (thumbnail, dimensions, mimetype). Nothing is
  downloaded or re-uploaded, so it plays inline natively in Element/Beeper and
  uses no extra server storage.
- **Plain video links** are posted as an `m.text` message with
  `format: org.matrix.custom.html` containing the link and an `<iframe>` embed
  for providers with a direct embed (YouTube, Vimeo) or oEmbed HTML (e.g.
  TikTok). No video is downloaded and nothing is stored on the server.

Every embed includes an **"Open original message"** link
(`https://matrix.to/#/<room id>/<event id>?via=<server>`) in both the HTML and
the plain-text `body`, so from the private room you can jump straight back to
the original room and message and reply there.

No bot account, appservice registration, `yt-dlp`, or `ffmpeg` is required. The
plugin uses an access token for **your** account and only ever writes into the
private embed room, so other room members never see the embeds, extra messages,
or notifications.

## How the private embed room works

- **If you do not specify a room**, on first use the plugin creates a private
  room named **"Video embeds"** (`preset: trusted_private_chat`,
  `visibility: private`, no invites), so only your account is in it, and saves
  its room ID in your account data under `org.matrix.video_embed` for reuse.
- **To use a room you created yourself**, copy its room ID (in Element: Room
  settings → Advanced → Internal room ID, e.g.
  `!abcdef:continuwuity.org`) and set `MATRIX_EMBED_ROOM` / `embed_room` /
  `--embed-room` to it. The plugin will use it as-is and will not create or
  save a room. Auto-creation remains the fallback whenever no room is given.
- You can rename the auto-created room with `MATRIX_EMBED_ROOM_NAME`.
- The embed room is never scanned for links, so the plugin can safely process
  messages from every sender — including messages you send yourself — without
  loops.
- Existing room history is not replayed on startup: in daemon mode the first
  `/sync` only establishes a baseline token. `--once` processes the current
  sync response.

## How a message is handled

1. `/sync` (long-lived token, filter `room.timeline.limit = 100`) returns new
   timeline events per joined room.
2. `should_handle` keeps `m.room.message` events (in watched rooms, excluding
   the embed room) and skips non-message media types (`m.audio`, `m.file`,
   etc.).
3. `attached_video_content` extracts `m.video` events with an `mxc://` URL (or
   encrypted `file` attachment) for forwarding.
4. Otherwise `collect_video_urls` pulls URLs from `content.body` and
   `content.external_url` and keeps those where `is_video_link` is true.
5. `resolve_embed` resolves:
   - YouTube (`watch?v=`, `youtu.be/`, `/shorts/`, `/live/`, `/embed/`) →
     `https://www.youtube.com/embed/<id>`
   - Vimeo (`vimeo.com/<id>`, `player.vimeo.com/video/<id>`) →
     `https://player.vimeo.com/video/<id>`
   - Other hosts → that host's oEmbed endpoint (e.g. TikTok's public oEmbed),
     used only if the response contains an `<iframe>`.
6. The message is sent to the private embed room, with a matrix.to permalink
   back to the original room and message (`Open original message`). Processed
   `(event_id, url|m.video)` pairs are remembered in memory to avoid
   duplicates.

If no embed can be resolved, the link-only message is still posted to the
embed room so the URL is not lost.

### About `<iframe>` and Matrix clients

The Matrix spec's `org.matrix.custom.html` allow-list does not include
`<iframe>`, so most clients (Element, Beeper, etc.) strip the iframe and show
the clickable link instead. Clients/configurations that permit raw iframe HTML
will render it inline. To get guaranteed inline playback without downloads, the
plugin forwards bridged `m.video` events; arbitrary links would require
downloading the video and uploading it as `m.video`.

## Configuration

Environment variables take precedence over `config.json`. A config file is
loaded from `config.json` (or `--config PATH`) if present.

| Setting | Env var | CLI | Default |
|---|---|---|---|
| Homeserver URL | `MATRIX_HOMESERVER` | — | `https://continuwuity.org` |
| Access token (required) | `MATRIX_ACCESS_TOKEN` | — | — |
| User ID (optional; discovered via `whoami`) | `MATRIX_USER_ID` | — | token owner |
| Rooms to watch (comma-separated) | `MATRIX_ROOMS` | `--room` (repeatable) | all joined rooms |
| Private embed room ID | `MATRIX_EMBED_ROOM` | `--embed-room` | auto-created |
| Embed room name | `MATRIX_EMBED_ROOM_NAME` | — | `Video embeds` |
| Poll interval (seconds) | `MATRIX_POLL_INTERVAL` | `--poll-interval` | `5` |

Example `config.json`:

```json
{
  "homeserver": "https://continuwuity.org",
  "access_token": "YOUR_ACCESS_TOKEN",
  "user_id": "@you:continuwuity.org",
  "rooms": [],
  "poll_interval": 5,
  "embed_room_name": "Video embeds"
}
```

`https://continuwuity.org` is resolved through its
`/.well-known/matrix/client` document to the actual Matrix API base
(`https://matrix.continuwuity.org`). You can also set `MATRIX_HOMESERVER`
directly to a Matrix API base URL; if no well-known document is found, the URL
is used as-is.

The placeholder token `YOUR_ACCESS_TOKEN` is rejected so the image's example
config can never silently override an env token.

## Running

```sh
python3 main.py --config config.json
```

Options:

- `--config PATH` — JSON config file (defaults to `config.json` if present).
- `--room ID` — restrict to a room (repeatable).
- `--embed-room ID` — send embeds to this private room.
- `--once` — run one sync pass and exit.
- `--poll-interval SECONDS` — polling interval (default 5).

Generate an access token for your own account (e.g. `POST
/_matrix/client/v3/login` with your password, or use a token from an existing
session). The token needs permission to read the rooms you want watched and to
create/send in the embed room on your homeserver.

## Docker

Build and run directly:

```sh
docker build -t matrix-video-embed .
docker run --restart unless-stopped \
  -e MATRIX_ACCESS_TOKEN=... \
  -e MATRIX_HOMESERVER=https://continuwuity.org \
  matrix-video-embed
```

Or with docker compose (`docker-compose.yml` builds from
`https://github.com/fruitcake514/matrix-inline-proxy.git#main` with
`Dockerfile`):

```sh
MATRIX_ACCESS_TOKEN=... docker compose up -d --build
```

To use a config file instead, mount it over `/app/config.json`:

```sh
docker run -v "$PWD/config.json:/app/config.json:ro" matrix-video-embed
```

## Notes / limitations

- The plugin is a plain Matrix client. It cannot read or send in end-to-end
  encrypted rooms (events are ciphertext); unencrypted rooms work as-is. The
  auto-created embed room is unencrypted so the plugin can post to it.
- If `MATRIX_EMBED_ROOM` points at an encrypted room, the plugin detects it
  and refuses to post (it cannot create E2EE events). Create the embed room
  with encryption **off**; Matrix cannot disable encryption on an existing
  room, so make a new unencrypted private room if needed.
- Media copied into the embed room references the original `mxc://` URL; no
  media is downloaded or re-uploaded by the plugin.
- Embed resolution is best-effort: YouTube and Vimeo are resolved directly,
  other hosts only if their oEmbed endpoint returns iframe HTML. Some
  providers (Facebook/Instagram) commonly require tokens and will fall back to
  a plain link.
- Matrix API calls use the stable `/_matrix/client/v3/` endpoints.

## Tests

```sh
python3 -m unittest discover -s . -p "test_*.py"
```
