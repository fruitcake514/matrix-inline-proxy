"""Link and video-link detection helpers."""

import re
from urllib.parse import urlparse

# Hosts that are known video sharing services.
VIDEO_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "vimeo.com",
    "www.vimeo.com",
    "player.vimeo.com",
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "fb.com",
    "fb.watch",
    "instagram.com",
    "www.instagram.com",
    "tiktok.com",
    "www.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "twitch.tv",
    "www.twitch.tv",
    "clips.twitch.tv",
}

# Path fragments that indicate a video page rather than a generic profile.
VIDEO_PATH_FRAGMENTS = (
    "/watch",
    "/reel/",
    "/shorts/",
    "/embed/",
    "/videos",
    "/video/",
    "/clip/",
)

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")


def extract_urls(text):
    """Return the URLs found in a string, in order, without duplicates."""
    if not text:
        return []
    seen = set()
    out = []
    for match in URL_RE.finditer(text):
        url = match.group(0)
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def is_video_link(url):
    """Best-effort check: is this URL a link to a video on a known service?"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host in VIDEO_HOSTS:
        return True
    path = (parsed.path or "").lower()
    return any(fragment in path for fragment in VIDEO_PATH_FRAGMENTS)
