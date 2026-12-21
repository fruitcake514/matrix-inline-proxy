"""Resolve a video share URL into an embeddable source (iframe src or HTML)."""

import json
import re
import urllib.parse
import urllib.request

# oEmbed endpoints that return an HTML snippet containing an <iframe>.
OEMBED_TEMPLATES = [
    "https://www.youtube.com/oembed?url={url}",
    "https://vimeo.com/api/oembed?url={url}",
]

# Any host may expose a simple /oembed endpoint; try those too.
_GENERIC_OEMBED_HOSTS = [
    "www.youtube.com",
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "player.vimeo.com",
    "www.facebook.com",
    "www.instagram.com",
    "www.tiktok.com",
]

_TIMEOUT = 5


def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "matrix-video-embed/1.0"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return resp.read().decode("utf-8", "replace")


def _youtube_video_id(url):
    """Extract the YouTube video id from a watch/youtu.be/shorts/live URL."""
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname in ("youtu.be", "www.youtu.be"):
        path = parsed.path.strip("/")
        if not path:
            return None
        return path.split("/")[0]
    if parsed.hostname in ("youtube.com", "www.youtube.com"):
        query = urllib.parse.parse_qs(parsed.query)
        if "v" in query and query["v"]:
            return query["v"][0]
        match = re.search(r"/(shorts|live|embed)/([A-Za-z0-9_-]+)", parsed.path)
        if match:
            return match.group(2)
    return None


def _vimeo_video_id(url):
    """Extract the numeric Vimeo video id from a vimeo.com/ID URL."""
    parsed = urllib.parse.urlparse(url)
    match = re.match(r"/(\d+)(?:[/?#]|$)", parsed.path)
    return match.group(1) if match else None


def resolve_embed(url):
    """Return embed information for a video URL, or None.

    The result is a dict with either:
      - {"src": "https://.../embed/..."} for providers with a known embed
        endpoint, or
      - {"html": "<iframe ...>...</iframe>"} from an oEmbed response.
    """
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()

    if host in ("youtube.com", "www.youtube.com", "youtu.be"):
        video_id = _youtube_video_id(url)
        if video_id:
            return {"src": "https://www.youtube.com/embed/%s" % video_id}
    elif host in ("vimeo.com", "player.vimeo.com"):
        video_id = _vimeo_video_id(url)
        if video_id:
            return {"src": "https://player.vimeo.com/video/%s" % video_id}

    # Fall back to the provider's oEmbed endpoint.
    for template in OEMBED_TEMPLATES:
        try:
            data = _fetch(template.format(url=url))
            payload = json.loads(data)
        except Exception:
            continue
        html = payload.get("html")
        if html and "<iframe" in html:
            return {"html": html}

    # Generic /oembed on any known video host.
    for host in _GENERIC_OEMBED_HOSTS:
        endpoint = "https://%s/oembed?url=%s" % (host, urllib.parse.quote(url))
        try:
            data = _fetch(endpoint)
            payload = json.loads(data)
        except Exception:
            continue
        html = payload.get("html")
        if html and "<iframe" in html:
            return {"html": html}

    return None


def iframe_html_from_src(src):
    """Build a simple, safe iframe snippet for a given embed src."""
    return (
        '<iframe src="%s" width="560" height="315" '
        'frameborder="0" allowfullscreen></iframe>' % src
    )
