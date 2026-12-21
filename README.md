# matrix-video-embed

A small Matrix plugin that collects shared video links into a **private
"Video embeds" room** that only you (the operator) are a member of. It supports
**end-to-end encrypted rooms** on both sides: it can read video links and
bridged videos from encrypted source rooms, and it can post embeds into an
encrypted private embed room.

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

No bot account or appservice registration is required. The plugin uses an
access token for **your** account on a **dedicated plugin device** and only
ever writes into the private embed room, so other room members never see the
embeds, extra messages, or notifications.

## E2EE and the dedicated plugin device

Matrix end-to-end encryption keys live on each device, not on the homeserver.
The access token only identifies the account; it does not carry the Element
session's decryption keys. The plugin therefore uses
[`matrix-nio[e2e]`](https://pypi.org/project/matrix-nio/) (Olm/Megolm) and its
own persistent crypto store.

**Create a dedicated login for the plugin** (do not reuse an Element session's
access token):

```sh
# With compose (builds the image, prompts for your password):
docker compose run --rm -it matrix-video-embed \
  python3 main.py --login --user @you:continuwuity.org
```

or locally after `pip install -r requirements.txt`:

```sh
python3 main.py --login --user @you:continuwuity.org --device-name matrix-video-embed
```

It logs in a new device and prints:

```
MATRIX_USER_ID=@you:continuwuity.org
MATRIX_ACCESS_TOKEN=...
```

Put the token in your compose `.env` / environment as `MATRIX_ACCESS_TOKEN`.
You can also set `MATRIX_PASSWORD` instead of typing the password interactively.

Why a fresh login matters: if you reuse an Element session's token, its device
id already has Element's E2EE keys. The plugin detects that (no local crypto
store, but the homeserver has device keys for that device) and refuses to start
rather than overwriting Element's keys. If you intentionally lost the plugin's
crypto store, log in a fresh device with `--login` as well.

### Persistent crypto store (required volume)

The Olm/Megolm keys are kept in a SQLite crypto store under
`MATRIX_STORE_PATH` (default `./matrix-store`, compose uses `/app/store`). This
**must** be on persistent storage, or the plugin loses its device keys on every
restart.

`docker-compose.yml` already declares a named volume:

```yaml
services:
  matrix-video-embed:
    environment:
      MATRIX_STORE_PATH: /app/store
      # MATRIX_CRYPTO_KEY: "pick-a-stable-passphrase"
    volumes:
      - matrix-video-embed-store:/app/store

volumes:
  matrix-video-embed-store:
```

`MATRIX_CRYPTO_KEY` optionally encrypts the crypto store at rest. Keep it
stable across restarts; changing it makes the existing store unreadable.

### Reading encrypted source rooms

For encrypted source rooms the plugin acts as a normal E2EE device:

1. On first sync it uploads its device keys and one-time keys.
2. Other members' clients share the room's Megolm session keys with the
   plugin's device via Olm to-device messages.
3. The plugin decrypts incoming `m.room.encrypted` events and processes the
   decrypted content.

Most clients (including Element's default settings) share room keys with all
devices in the room, unverified ones included. The plugin cannot perform
interactive emoji/SAS verification (it has no UI), so make sure your other
client does not have "Never send encrypted messages to unverified sessions
from this session" enabled. In Element this is under Settings → Security &
Privacy → Encryption; if it is enabled, turn it off (or otherwise allow the
`matrix-video-embed` device to receive keys).

When the plugin sees an encrypted event it cannot decrypt, it requests the
room key from your account's other devices and retries on the next sync. It
makes at most **two** attempts per room. If the room still cannot be
decrypted, the plugin logs one final message:

```
could not decrypt encrypted messages in !room after 2 attempts; giving up on encrypted messages in this room
```

and never tries that room again: pending events are dropped and no further
key requests or decryption retries are made for it. Abandoned rooms are saved
in `undecryptable_rooms.json` inside the crypto store volume
(`/app/store`), so the decision survives restarts. To retry such a room later,
stop the container, delete `/app/store/undecryptable_rooms.json` from the
`matrix-video-embed-store` volume, and start it again.

The plugin automatically marks your own account's devices as trusted in its
crypto store so it can accept forwarded keys (it cannot perform interactive
emoji/SAS verification). Because the plugin device is unverified, the
sharing client must allow sharing room keys with unverified sessions. Make
sure your other client (e.g. Element) is online during those two attempts and
does not have "Never send encrypted messages to unverified sessions from this
session" enabled. In Element this is under Settings → Security & Privacy →
Encryption. If an encrypted event comes from another member's bot and no
device of yours has its key, it can only be decrypted if that bot's client
shares the session with the plugin device; otherwise the room will be
abandoned after the two attempts.

### Sending into an encrypted embed room

An encrypted private embed room (`MATRIX_EMBED_ROOM`) is supported. The plugin
encrypts outgoing embeds with Megolm and shares its outbound session with your
own devices in the room (including unverified ones), so your Element session
can read them. The auto-created "Video embeds" room remains unencrypted; if
you prefer an encrypted room, create it with encryption on and set its full
room ID.

## How the private embed room works

- **If you do not specify a room**, on first use the plugin creates a private
  room named **"Video embeds"** (`preset: trusted_private_chat`,
  `visibility: private`, no invites), so only your account is in it, and saves
  its room ID in your account data under `org.matrix.video_embed` for reuse.
  If that saved room is no longer joined (for example you deleted or left it),
  the plugin logs a warning and creates a fresh private embed room instead of
  trying to send into the old one.
- **To use a room you created yourself**, copy its room ID (in Element: Room
  settings → Advanced → Internal room ID, e.g.
  `!abcdef:continuwuity.org` — include the `:server` part) and set
  `MATRIX_EMBED_ROOM` / `embed_room` / `--embed-room` to it. The plugin uses it
  as-is and will not create or save a room. Auto-creation remains the fallback
  whenever no room is given.
- You can rename the auto-created room with `MATRIX_EMBED_ROOM_NAME`.
- The embed room is never scanned for links, so the plugin can safely process
  messages from every sender — including messages you send yourself — without
  loops.
- Existing room history is not replayed on startup: in daemon mode the first
  `/sync` only establishes a baseline token. `--once` processes the current
  sync response.

## How a message is handled

1. `/sync` (long-lived token, filter `room.timeline.limit = 100`) returns new
   timeline events per joined room. Encrypted events are decrypted with the
   plugin device's Megolm keys.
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
   - Facebook video/reel/share links → canonical URL resolved (share links
     follow redirects) and embedded via
     `https://www.facebook.com/plugins/video.php?href=...`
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
| E2EE crypto store directory | `MATRIX_STORE_PATH` | — | `./matrix-store` |
| Crypto store passphrase | `MATRIX_CRYPTO_KEY` | — | `matrix-video-embed` |

Example `config.json`:

```json
{
  "homeserver": "https://continuwuity.org",
  "access_token": "YOUR_ACCESS_TOKEN",
  "user_id": "@you:continuwuity.org",
  "rooms": [],
  "poll_interval": 5,
  "embed_room_name": "Video embeds",
  "store_path": "./matrix-store",
  "crypto_key": "change-me"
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

Install dependencies and run locally:

```sh
pip install -r requirements.txt
python3 main.py --config config.json
```

Options:

- `--config PATH` — JSON config file (defaults to `config.json` if present).
- `--room ID` — restrict to a room (repeatable).
- `--embed-room ID` — send embeds to this private room.
- `--once` — run one sync pass and exit.
- `--poll-interval SECONDS` — polling interval (default 5).
- `--login --user @you:server` — log in a new dedicated device and print
  `MATRIX_USER_ID` / `MATRIX_ACCESS_TOKEN`. Optional `--device-name NAME`
  (default `matrix-video-embed`); password is read from `MATRIX_PASSWORD` or
  prompted.

Other than `--login` (which needs `MATRIX_LOGIN_USER`/`--user` and a password),
the plugin requires an access token in `MATRIX_ACCESS_TOKEN` or the config.

## Docker

Build and run directly (remember the crypto store volume):

```sh
docker build -t matrix-video-embed .
docker run --restart unless-stopped \
  -e MATRIX_ACCESS_TOKEN=... \
  -e MATRIX_HOMESERVER=https://continuwuity.org \
  -e MATRIX_STORE_PATH=/app/store \
  -v matrix-video-embed-store:/app/store \
  matrix-video-embed
```

Or with docker compose (`docker-compose.yml` builds from
`https://github.com/fruitcake514/matrix-inline-proxy.git#main` with
`Dockerfile`, and includes the `matrix-video-embed-store` volume):

```sh
# One-time: create a dedicated plugin device and get its token.
docker compose run --rm -it matrix-video-embed \
  python3 main.py --login --user @you:continuwuity.org

# Put MATRIX_ACCESS_TOKEN=... in .env (or export it), then:
MATRIX_ACCESS_TOKEN=... docker compose up -d --build
```

To use a config file instead of environment variables, mount it over
`/app/config.json` (and still mount the store volume):

```sh
docker run -v "$PWD/config.json:/app/config.json:ro" \
  -v matrix-video-embed-store:/app/store matrix-video-embed
```

## Notes / limitations

- E2EE uses `matrix-nio[e2e]` (Olm/Megolm via vodozemac); the Docker image
  installs it from `requirements.txt`.
- The plugin cannot do interactive emoji/SAS verification. It relies on your
  other clients sharing room keys with its device; see "Reading encrypted
  source rooms" above.
- Media copied into the embed room references the original `mxc://` URL; no
  media is downloaded or re-uploaded by the plugin.
- Embed resolution is best-effort: YouTube/Vimeo are resolved directly,
  Facebook uses its video plugin iframe (share links are resolved to the
  canonical reel/watch URL), and other hosts only if their oEmbed endpoint
  returns iframe HTML. Some providers (e.g. Instagram) commonly require tokens
  and will fall back to a plain link.
- Matrix API calls use the stable `/_matrix/client/v3/` endpoints (matrix-nio
  for sync/send/keys, plus direct calls for account data and room creation).

## Tests

```sh
pip install -r requirements.txt
python3 -m unittest discover -s . -p "test_*.py"
```

Without `matrix-nio` installed, the nio client tests are skipped.
