"""YouTube Shorts: upload each news Reel video to the YouTube channel too.

Free (YouTube Data API v3). Needs three GitHub secrets, made once with the setup guide:
  YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN
If they are missing, YouTube is skipped quietly and everything else still publishes.
A vertical video under 3 minutes is shown on YouTube as a Short automatically.
"""
import json
import re

import requests

from .common import env, log

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"


def configured():
    return all(env(k) for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"))


def _access_token():
    r = requests.post(TOKEN_URL, data={
        "client_id": env("YT_CLIENT_ID", required=True),
        "client_secret": env("YT_CLIENT_SECRET", required=True),
        "refresh_token": env("YT_REFRESH_TOKEN", required=True),
        "grant_type": "refresh_token",
    }, timeout=30).json()
    if "access_token" not in r:
        # invalid_grant = the sign-in was withdrawn or expired: make a new refresh token (guide, step 5)
        raise RuntimeError(f"youtube sign-in: {r.get('error')} {r.get('error_description', '')}")
    return r["access_token"]


def _clean(text):
    # YouTube rejects < and > in titles and descriptions
    return re.sub(r"[<>]", "", text or "").strip()


def title_for(cfg, spec):
    yt = cfg.get("youtube", {})
    lang = yt.get("title_lang", "fa")
    t = _clean((spec.get(lang) or spec.get("tr") or {}).get("title", ""))
    tag = " #Shorts"
    if len(t) + len(tag) > 100:
        t = t[:100 - len(tag) - 1].rsplit(" ", 1)[0] + "…"
    return t + tag


LIMIT = 4900  # YouTube allows 5000 characters


def description_for(spec, caption_html):
    """YouTube description: the FULL news text (Persian, English, Turkish), then hashtags, source and links.
    Falls back to the short trilingual caption when no full text could be made."""
    from .captions import instagram
    plain = instagram(caption_html, limit=10 ** 6)
    meta = spec.get("meta") or {}
    full = meta.get("full") or {}
    if not any((full.get(k) or "").strip() for k in ("fa", "en", "tr")):
        return _clean(plain[:LIMIT])
    parts = plain.split("\n\n")
    tail = "\n\n".join(parts[-2:])          # hashtags + source/links lines of the caption
    if meta.get("link") and "news.google." not in meta["link"]:
        tail += "\n🔗 " + meta["link"]
    flags = {"fa": "🇮🇷", "en": "🇬🇧", "tr": "🇹🇷"}
    texts = {k: _clean(full.get(k) or (spec.get(k) or {}).get("body", "")) for k in ("fa", "en", "tr")}
    room = LIMIT - len(tail) - 40

    def build():
        return "\n\n".join(f"{flags[k]} {_clean((spec.get(k) or {}).get('title', ''))}\n\n{texts[k]}"
                             for k in ("fa", "en", "tr") if texts[k])
    for k in ("tr", "en", "fa"):              # too long: shorten Turkish first, then English, then Persian
        over = len(build()) - room
        if over <= 0:
            break
        keep = max(0, len(texts[k]) - over - 1)
        texts[k] = (texts[k][:keep].rsplit(" ", 1)[0] + "…") if keep > 50 else ""
    sep = "\n\n" + "—" * 10 + "\n\n"
    return _clean((build().replace("\n\n🇬🇧", sep + "🇬🇧").replace("\n\n🇹🇷", sep + "🇹🇷") + sep + tail)[:LIMIT])


def daily_left(cfg, state, now):
    used = state.get("yt_uploads", {}).get(f"{now:%Y-%m-%d}", 0)
    return int(cfg.get("youtube", {}).get("max_per_day", 90)) - used


def count(state, now):
    day = f"{now:%Y-%m-%d}"
    state["yt_uploads"] = {day: state.get("yt_uploads", {}).get(day, 0) + 1}


def upload(cfg, video_path, title, description, tags=None):
    """Upload one video (resumable upload, one request). Returns the video id."""
    yt = cfg.get("youtube", {})
    meta = {
        "snippet": {
            "title": _clean(title)[:100],
            "description": _clean(description)[:4900],
            "tags": [t.strip("#") for t in (tags or [])][:15],
            "categoryId": str(yt.get("category_id", 25)),   # 25 = News & Politics
            "defaultLanguage": yt.get("title_lang", "fa"),
        },
        "status": {
            "privacyStatus": yt.get("privacy", "public"),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": False,
        },
    }
    token = _access_token()
    r = requests.post(UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                      headers={"Authorization": f"Bearer {token}",
                               "Content-Type": "application/json; charset=UTF-8",
                               "X-Upload-Content-Type": "video/mp4"},
                      data=json.dumps(meta), timeout=60)
    if r.status_code != 200 or "Location" not in r.headers:
        raise RuntimeError(f"youtube start: {r.status_code} {r.text[:300]}")
    with open(video_path, "rb") as f:
        u = requests.put(r.headers["Location"], data=f,
                         headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, timeout=300)
    if u.status_code not in (200, 201):
        raise RuntimeError(f"youtube upload: {u.status_code} {u.text[:300]}")
    vid = u.json().get("id")
    log.info("youtube short ok: https://youtube.com/shorts/%s", vid)
    return vid
