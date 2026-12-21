"""Resolve a video share URL into an embeddable source (iframe src or HTML)."""

import json
import re
import urllib.parse
import urllib.request

USER_AGENT = "matrix-video-embed/1.0"
_TIMEOUT = 4

# Provider oEmbed endpoints that return JSON with an HTML snippet. Only the
# endpoints matching the URL's own host are tried, so an unresolvable link
# never triggers a long chain of network requests.
def _oembed_endpoint(host, url):
    quoted = urllib.parse.quote(url, safe="")
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"):
        return "https://www.youtube.com/oembed?format=json&url=" + quoted
    if host in ("vimeo.com", "www.vimeo.com", "player.vimeo.com"):
        return "https://vimeo.com/api/oembed.json?url=" + quoted
    if host in ("tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"):
        return "https://www.tiktok.com/oembed?url=" + quoted
    # Generic oEmbed convention for other hosts.
    return "https://%s/oembed?url=%s" % (host, quoted)


def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return resp.read().decode("utf-8", "replace")


def _youtube_video_id(url):
    """Extract the YouTube video id from a watch/youtu.be/shorts/live URL."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in ("youtu.be", "www.youtu.be"):
        path = parsed.path.strip("/")
        if not path:
            return None
        return path.split("/")[0]
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        query = urllib.parse.parse_qs(parsed.query)
        if "v" in query and query["v"]:
            return query["v"][0]
        match = re.search(r"/(shorts|live|embed)/([A-Za-z0-9_-]+)", parsed.path)
        if match:
            return match.group(2)
    return None


def _vimeo_video_id(url):
    """Extract the numeric Vimeo video id from a vimeo.com URL."""
    parsed = urllib.parse.urlparse(url)
    match = re.search(r"/(\d+)(?:$|[/?#])", parsed.path)
    return match.group(1) if match else None


def _final_url(url):
    """Follow short/share redirects to their canonical URL."""
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT}, method=method
            )
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                final = resp.geturl()
            if final:
                return final
        except Exception:
            continue
    return url


def _canonical_facebook_url(url):
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    target = url
    if host in ("fb.watch", "www.fb.watch") or "/share/" in (parsed.path or ""):
        target = _final_url(url)
    final = urllib.parse.urlparse(target)
    path = final.path or "/"
    query = urllib.parse.parse_qs(final.query)
    if "v" in query and query["v"]:
        return "https://www.facebook.com%s?v=%s" % (
            path,
            urllib.parse.quote(query["v"][0], safe=""),
        )
    return "https://www.facebook.com" + path


def _facebook_embed(url):
    """Build a Facebook Video plugin iframe for a video/reel/share URL."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host not in (
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "fb.com",
        "www.fb.com",
        "fb.watch",
        "www.fb.watch",
    ):
        return None
    canonical = _canonical_facebook_url(url)
    query = urllib.parse.urlencode(
        {
            "href": canonical,
            "show_text": "false",
            "width": "560",
        }
    )
    return {
        "src": "https://www.facebook.com/plugins/video.php?" + query
    }


def resolve_embed(url):
    """Return embed information for a video URL, or None.

    The result is a dict with either:
      - {"src": "https://.../embed/..."} for providers with a known embed
        endpoint, or
      - {"html": "<iframe ...>...</iframe>"} from an oEmbed response.
    """
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()

    if host in ("youtube.com", "www.youtube.com", "m.youtube.com",
                "music.youtube.com", "youtu.be"):
        video_id = _youtube_video_id(url)
        if video_id:
            return {"src": "https://www.youtube.com/embed/%s" % video_id}
        return None
    if host in ("vimeo.com", "www.vimeo.com", "player.vimeo.com"):
        video_id = _vimeo_video_id(url)
        if video_id:
            return {"src": "https://player.vimeo.com/video/%s" % video_id}
        return None
    if host in (
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "fb.com",
        "www.fb.com",
        "fb.watch",
        "www.fb.watch",
    ):
        return _facebook_embed(url)

    # Fall back to the provider's oEmbed endpoint.
    endpoint = _oembed_endpoint(host, url)
    if not endpoint:
        return None
    try:
        payload = json.loads(_fetch(endpoint))
    except Exception:
        return None
    html = payload.get("html") if isinstance(payload, dict) else None
    if html and "<iframe" in html:
        return {"html": html}
    return None


def iframe_html_from_src(src):
    """Build a simple, safe iframe snippet for a given embed src."""
    return (
        '<iframe src="%s" width="560" height="315" '
        'frameborder="0" allowfullscreen></iframe>' % src
    )
