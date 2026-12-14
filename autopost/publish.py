"""Hosting (media branch), Telegram channel, Instagram stories, and run state."""
import datetime as dt
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import requests

from .common import ROOT, env, log

MEDIA = ROOT / "_media"
KEEP_DAYS = 3


# ------------------------------------------------------------------ media branch (public image URLs + state)
def _git(*args, cwd=MEDIA, check=True):
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True)


def _remote():
    repo = env("GITHUB_REPOSITORY", required=True)
    token = env("GITHUB_TOKEN", required=True)
    return repo, f"https://x-access-token:{token}@github.com/{repo}.git"


def media_open():
    """Fetch the 'media' branch into _media (or start it). Returns state dict."""
    if MEDIA.exists():
        shutil.rmtree(MEDIA)
    if not env("GITHUB_REPOSITORY"):
        MEDIA.mkdir()
        log.info("no GITHUB_REPOSITORY: local mode, state kept in _media/")
        local = ROOT / ".local_state.json"
        return json.loads(local.read_text()) if local.exists() else {}
    _, url = _remote()
    r = subprocess.run(["git", "clone", "--depth", "1", "-b", "media", url, str(MEDIA)], capture_output=True, text=True)
    if r.returncode != 0:
        log.info("media branch not found, it will be created")
        MEDIA.mkdir()
    st = MEDIA / "state.json"
    return json.loads(st.read_text()) if st.exists() else {}


def media_add(paths, now):
    """Copy images into the media tree; returns their future public URLs."""
    rel_dir = Path(f"{now:%Y/%m/%d}")
    (MEDIA / rel_dir).mkdir(parents=True, exist_ok=True)
    urls = []
    repo = env("GITHUB_REPOSITORY") or "local/local"
    for p in paths:
        dest = rel_dir / Path(p).name
        shutil.copy(p, MEDIA / dest)
        urls.append(f"https://raw.githubusercontent.com/{repo}/media/{dest.as_posix()}")
    return urls


def media_save(state, now):
    """Write state, prune old images, force-push a single-commit 'media' branch (keeps the repo small)."""
    state["updated"] = now.isoformat()
    state["news_seen"] = state.get("news_seen", [])[-800:]
    state["news_recent_titles"] = state.get("news_recent_titles", [])[-40:]
    done = state.get("done", {})
    cutoff = (now - dt.timedelta(days=4)).strftime("%Y-%m-%d")
    state["done"] = {k: v for k, v in done.items() if k[:10] >= cutoff}
    (MEDIA / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1))
    limit = (now - dt.timedelta(days=KEEP_DAYS)).date()
    for d in MEDIA.glob("[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]"):
        try:
            if dt.date(int(d.parts[-3]), int(d.parts[-2]), int(d.parts[-1])) < limit:
                shutil.rmtree(d)
        except ValueError:
            pass
    if not env("GITHUB_REPOSITORY"):
        (ROOT / ".local_state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1))
        return
    _, url = _remote()
    if (MEDIA / ".git").exists():
        shutil.rmtree(MEDIA / ".git")
    _git("init", "-q")
    _git("checkout", "-q", "-b", "media")
    _git("config", "user.name", "ghebres-bot")
    _git("config", "user.email", "ghebres-bot@users.noreply.github.com")
    _git("add", "-A")
    _git("commit", "-q", "-m", f"media {now:%Y-%m-%d %H:%M}")
    _git("push", "-q", "-f", url, "media")


def wait_public(urls, timeout=90):
    for u in urls:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                r = requests.head(u, timeout=15)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(5)
        else:
            raise RuntimeError(f"image not reachable: {u}")


# ------------------------------------------------------------------ Telegram
def tg(method, **kw):
    token = env("TELEGRAM_BOT_TOKEN", required=True)
    for attempt in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/{method}", timeout=120, **kw)
            break
        except requests.exceptions.ConnectionError as ex:
            # could not reach Telegram at all -> nothing was sent, safe to try again
            # (a slow answer after sending is NOT retried, so a post is never duplicated)
            if isinstance(ex, requests.exceptions.ReadTimeout) or attempt == 2:
                raise
            time.sleep(15 * (attempt + 1))
            for f in (kw.get("files") or {}).values():
                if hasattr(f, "seek"):
                    f.seek(0)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method}: {data.get('description')}")
    return data["result"]


def telegram_post(paths, caption):
    chat = env("TELEGRAM_CHANNEL", required=True)
    if len(caption) > 1024 and len(paths) == 1:
        # Telegram allows 1024 characters under a photo: post the photo, then the full text right below it
        with open(paths[0], "rb") as f:
            tg("sendPhoto", data={"chat_id": chat}, files={"photo": f})
        tg("sendMessage", data={"chat_id": chat, "text": caption[:4096], "parse_mode": "HTML",
                                "link_preview_options": json.dumps({"is_disabled": True})})
        return
    if len(paths) == 1:
        with open(paths[0], "rb") as f:
            tg("sendPhoto", data={"chat_id": chat, "caption": caption, "parse_mode": "HTML"}, files={"photo": f})
        return
    files, media = {}, []
    for i, p in enumerate(paths[:10]):
        files[f"f{i}"] = open(p, "rb")
        m = {"type": "photo", "media": f"attach://f{i}"}
        if i == 0:
            m.update(caption=caption, parse_mode="HTML")
        media.append(m)
    try:
        tg("sendMediaGroup", data={"chat_id": chat, "media": json.dumps(media)}, files=files)
    finally:
        for f in files.values():
            f.close()


def alert(text):
    chat = env("TELEGRAM_ADMIN_CHAT")
    if not chat or not env("TELEGRAM_BOT_TOKEN"):
        return
    try:
        tg("sendMessage", data={"chat_id": chat, "text": f"⚠️ GHEBRES autopost\n{text}"[:4000]})
    except Exception as ex:
        log.warning("alert failed: %s", ex)


# ------------------------------------------------------------------ Instagram (Graph API, Business/Creator account)
def ig_story(cfg, image_url):
    """Post one story; Instagram's temporary errors (timeouts, 'only photo or video') are retried."""
    for attempt in range(3):
        try:
            return _ig_story_once(cfg, image_url)
        except _IgRetry as ex:
            if attempt == 2:
                raise RuntimeError(str(ex))
            log.warning("instagram: %s - trying again", ex)
            time.sleep(30 * (attempt + 1))


class _IgRetry(Exception):
    pass


def _ig_story_once(cfg, image_url):
    ver = cfg.get("instagram", {}).get("graph_version", "v23.0")
    uid = env("IG_USER_ID", required=True)
    token = env("IG_ACCESS_TOKEN", required=True)
    base = f"https://graph.facebook.com/{ver}"
    r = requests.post(f"{base}/{uid}/media", data={"image_url": image_url, "media_type": "STORIES",
                                                   "access_token": token}, timeout=60).json()
    if "id" not in r:
        raise _IgRetry(f"instagram container: {r.get('error', r)}")  # nothing posted yet -> safe to retry
    cid = r["id"]
    for _ in range(24):
        s = requests.get(f"{base}/{cid}", params={"fields": "status_code", "access_token": token}, timeout=30).json()
        code = s.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise _IgRetry(f"instagram processing: {s}")
        time.sleep(5)
    p = requests.post(f"{base}/{uid}/media_publish", data={"creation_id": cid, "access_token": token}, timeout=60).json()
    if "id" not in p:
        raise RuntimeError(f"instagram publish: {p.get('error', p)}")
    return p["id"]


# ------------------------------------------------------------------ Instagram Reels (story image -> short video)
def reel_video(image_path, seconds=12, volume=0.6, text="", recent=None):
    """Turn a 1080x1920 story image into an MP4 for Reels: slow zoom + the page's own background music
    (autopost/music.py, style picked from the story `text`; silent track if that fails). H.264, 30 fps, AAC."""
    src = Path(image_path)
    out = src.with_name(src.stem + "_reel.mp4")
    frames = int(seconds * 30)
    vf = (f"scale=1080:1920,zoompan=z='min(zoom+0.0001,1.03)':d={frames}"
          ":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=30,format=yuv420p")
    music = None
    if volume > 0:
        try:
            from . import music as music_mod
            music, mood = music_mod.make(src.stem, seconds, src.parent, text, recent)
            log.info("reel music: %s", mood)
        except Exception as ex:  # music is optional: a silent Reel is still published
            log.warning("reel music failed (%s); silent reel", ex)
    if music:
        audio_in = ["-i", str(music)]
        af = ["-af", f"volume={volume},afade=t=in:d=0.5,afade=t=out:st={max(seconds - 1.5, 0)}:d=1.5"]
    else:
        audio_in = ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        af = []
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), *audio_in,
           "-vf", vf, *af, "-t", str(seconds), "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
           "-b:v", "5M", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out


def _ig_base(cfg):
    ver = cfg.get("instagram", {}).get("graph_version", "v23.0")
    return f"https://graph.facebook.com/{ver}", env("IG_USER_ID", required=True), env("IG_ACCESS_TOKEN", required=True)


def ig_quota_left(cfg):
    """How many more posts Instagram allows in the current 24 h (None if Instagram does not say)."""
    base, uid, token = _ig_base(cfg)
    try:
        r = requests.get(f"{base}/{uid}/content_publishing_limit",
                         params={"fields": "quota_usage,config", "access_token": token}, timeout=30).json()
        d = (r.get("data") or [{}])[0]
        total = (d.get("config") or {}).get("quota_total")
        used = d.get("quota_usage")
        return None if total is None or used is None else int(total) - int(used)
    except Exception as ex:
        log.warning("instagram: could not read publishing limit (%s)", ex)
        return None


def ig_reel(cfg, video_url, caption):
    """Publish one Reel (also shown in the feed). Container errors are retried; publishing never twice."""
    base, uid, token = _ig_base(cfg)
    last = None
    for attempt in range(2):
        r = requests.post(f"{base}/{uid}/media", data={"media_type": "REELS", "video_url": video_url,
                                                       "caption": caption, "share_to_feed": "true",
                                                       "access_token": token}, timeout=120).json()
        if "id" not in r:
            last = f"instagram reel container: {r.get('error', r)}"
            time.sleep(30)
            continue
        cid, code = r["id"], None
        for _ in range(60):  # video processing can take a few minutes
            s = requests.get(f"{base}/{cid}", params={"fields": "status_code,status", "access_token": token},
                             timeout=30).json()
            code = s.get("status_code")
            if code == "FINISHED" or code in ("ERROR", "EXPIRED"):
                break
            time.sleep(10)
        if code != "FINISHED":
            last = f"instagram reel processing: {code} {s.get('status', '')}"
            continue
        p = requests.post(f"{base}/{uid}/media_publish", data={"creation_id": cid, "access_token": token},
                          timeout=120).json()
        if "id" not in p:
            raise RuntimeError(f"instagram reel publish: {p.get('error', p)}")
        return p["id"]
    raise RuntimeError(last)


def dry_run(cfg):
    v = os.environ.get("DRY_RUN", "").lower()
    if v in ("1", "true", "yes"):
        return True
    if v in ("0", "false", "no"):
        return False
    return bool(cfg.get("publish", {}).get("dry_run"))


# ------------------------------------------------------------------ Facebook Page (Graph API, Page access token)
# Secrets: FB_PAGE_TOKEN (a Page access token with pages_manage_posts) and optionally FB_PAGE_ID
# (without it the token's own Page, "me", is used). Skipped quietly while FB_PAGE_TOKEN is missing.
def fb_configured():
    return bool(env("FB_PAGE_TOKEN"))


def fb_text(caption_html, limit=60000):
    """Telegram HTML caption -> plain text for Facebook: same text, every link written out as its address."""
    import html as _html
    import re

    def link(m):
        url, text = m.group(1), _html.unescape(m.group(2))
        return f"{text}: {url}" if url and url not in text else text
    t = re.sub(r'<a href="([^"]*)">(.*?)</a>', link, caption_html)
    t = _html.unescape(re.sub(r"<[^>]+>", "", t))
    # "Telegram: url · Instagram: url · YouTube: url" on one line is hard to read -> one link per line
    t = t.replace(" · Instagram:", "\nInstagram:").replace(" · YouTube:", "\nYouTube:")
    return t[:limit]


def _fb_base(cfg):
    ver = cfg.get("instagram", {}).get("graph_version", "v23.0")
    return f"https://graph.facebook.com/{ver}", env("FB_PAGE_ID") or "me", env("FB_PAGE_TOKEN", required=True)


def fb_photo(cfg, image_path, caption_html, published=True):
    """Post one photo with the full text to the Page. Retried only when Facebook could not be reached at all,
    so a post is never duplicated. Returns the post id."""
    base, page, token = _fb_base(cfg)
    data = {"message": fb_text(caption_html), "published": "true" if published else "false",
            "access_token": token}
    for attempt in range(3):
        try:
            with open(image_path, "rb") as f:
                r = requests.post(f"{base}/{page}/photos", data=data, files={"source": f}, timeout=180).json()
            break
        except requests.exceptions.ConnectionError as ex:
            if isinstance(ex, requests.exceptions.ReadTimeout) or attempt == 2:
                raise
            time.sleep(15 * (attempt + 1))
    if "id" not in r:
        err = r.get("error", r)
        raise RuntimeError(f"facebook photo: {err.get('message', err) if isinstance(err, dict) else err}")
    return r.get("post_id") or r["id"]


def fb_check(cfg):
    """facebook_test: show which Page the token posts to, nothing is posted here."""
    base, page, token = _fb_base(cfg)
    me = requests.get(f"{base}/{page}", params={"fields": "id,name,link", "access_token": token}, timeout=30).json()
    if "id" not in me:
        raise RuntimeError(f"facebook token check: {me.get('error', me)}")
    log.info("facebook page: %s (%s) %s", me.get("name"), me["id"], me.get("link", ""))
    return me
