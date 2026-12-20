"""Hourly entry point. Decides what to publish this hour, builds images, posts to Instagram story + Telegram.

Env:
  TASK     auto (default) | weather | pharmacy | news | all | youtube_test | facebook_test
  DRY_RUN  1 = build only, publish nothing (images land in out/)
  FORCE    1 = ignore 'already published this slot'
  FAKE_NOW e.g. 2026-11-03T08:05 (testing)
"""
import datetime as dt
import os
import sys
import traceback

from .common import ROOT, load_config, log, now_local
from . import captions, publish, youtube

import render  # ghebres/scripts/render.py (path set in common)

OUT = ROOT / "out"


def due(cfg, now, state, task):
    """Return list of (task, slot_key) to run now."""
    sch = cfg["schedule"]
    forced = os.environ.get("TASK", "auto").lower()
    force = os.environ.get("FORCE", "") in ("1", "true", "yes")
    done = state.get("done", {})
    jobs = []
    catch = int(sch.get("catch_up_hours", 1))

    def slot_for(hours):
        for h in hours:
            for back in range(catch + 1):
                t = now - dt.timedelta(hours=back)
                if t.hour == h and t.date() == (now - dt.timedelta(hours=back)).date():
                    return f"{t:%Y-%m-%d}T{h:02d}"
        return None

    for name, hours_key in (("weather", "weather_hours"), ("pharmacy", "pharmacy_hours")):
        if forced in (name, "all"):
            jobs.append((name, f"{now:%Y-%m-%dT%H}-manual"))
        elif forced == "auto":
            key = slot_for(sch.get(hours_key, []))
            if key and (force or f"{name}:{key}" not in done):
                jobs.append((name, key))
    if forced in ("news", "all"):
        jobs.append(("news", f"{now:%Y-%m-%dT%H}-manual"))
    elif forced == "auto" and now.hour in sch.get("news_hours", []):
        key = f"{now:%Y-%m-%dT%H}"
        if force or f"news:{key}" not in done:
            jobs.append(("news", key))
    return [(n, k) for n, k in jobs if task in ("any", n)]


def build(spec):
    OUT.mkdir(exist_ok=True)
    return render.render(spec, OUT)


def make_video(pub, paths, caption=""):
    """Reel video; its music style follows the story (caption) and skips styles used in the last Reels."""
    return publish.reel_video(paths[0], int(pub.get("reel_seconds", 12)), float(pub.get("reel_music_volume", 0.6)),
                              caption, STATE.setdefault("music_recent", []))


def _sent(key, ch):
    return bool(key) and f"{key}|{ch}" in STATE.get("sent", {})


def _mark(key, ch, now):
    if key:
        STATE.setdefault("sent", {})[f"{key}|{ch}"] = now.strftime("%Y-%m-%d")


def ship(cfg, now, paths, caption, label, reel=False, shorts=None, facebook=False, key=None):
    """key = job id; a channel that already got this post (e.g. Telegram) is skipped when a failed run is retried.
    shorts = the news spec (with 'meta') when this story should also go to YouTube Shorts.
    facebook = also post the image with the same text as Telegram to the Facebook Page."""
    pub = cfg.get("publish", {})
    facebook = facebook and pub.get("facebook", True)
    reel = reel and pub.get("instagram_reel", True)
    shorts = shorts if pub.get("youtube_shorts", True) else None
    if publish.dry_run(cfg):
        log.info("[dry-run] %s → %s\n--- caption (%d chars) ---\n%s", label, paths, len(caption), caption)
        if reel or shorts:
            video = make_video(pub, paths, caption)
            log.info("[dry-run] reel video %s\n--- reel caption ---\n%s", video, captions.instagram(caption))
        if shorts:
            log.info("[dry-run] youtube description:\n%s", youtube.description_for(shorts, caption))
            log.info("[dry-run] youtube (%s) title: %s",
                     "ready" if youtube.configured() else "not set up yet", youtube.title_for(cfg, shorts))
        if facebook:
            log.info("[dry-run] facebook (%s)\n--- facebook text ---\n%s",
                     "ready" if publish.fb_configured() else "not set up yet", publish.fb_text(caption))
        return
    errors = []
    if pub.get("telegram", True) and not _sent(key, "tg"):
        try:
            publish.telegram_post(paths, caption)
            _mark(key, "tg", now)
            log.info("telegram ok: %s", label)
        except Exception as ex:
            errors.append(f"Telegram ({label}): {ex}")
    if facebook and publish.fb_configured() and not _sent(key, "fb"):  # not set up yet -> skipped quietly
        try:
            pid = publish.fb_photo(cfg, paths[0], caption)
            _mark(key, "fb", now)
            log.info("facebook ok: %s (%s)", label, pid)
        except Exception as ex:
            errors.append(f"Facebook ({label}): {ex}")
    if pub.get("instagram_story", True) and not _sent(key, "ig"):
        try:
            urls = publish.media_add(paths, now)
            publish.media_save(STATE, now)  # push images so Instagram can fetch them
            publish.wait_public(urls)
            for u in urls:
                publish.ig_story(cfg, u)
            _mark(key, "ig", now)
            log.info("instagram ok: %s (%d stories)", label, len(urls))
        except Exception as ex:
            errors.append(f"Instagram ({label}): {ex}")
    video = None
    if reel and not _sent(key, "reel"):
        try:
            left = publish.ig_quota_left(cfg)
            if left is not None and left <= 0:
                raise RuntimeError("Instagram daily publishing limit reached, reel skipped")
            video = make_video(pub, paths, caption)
            [url] = publish.media_add([video], now)
            publish.media_save(STATE, now)
            publish.wait_public([url])
            publish.ig_reel(cfg, url, captions.instagram(caption))
            _mark(key, "reel", now)
            log.info("instagram reel ok: %s", label)
        except Exception as ex:
            errors.append(f"Instagram Reel ({label}): {ex}")
    if shorts and youtube.configured() and not _sent(key, "yt"):  # not set up yet -> skipped quietly
        try:
            if youtube.daily_left(cfg, STATE, now) <= 0:
                raise RuntimeError("daily YouTube limit (youtube.max_per_day) reached, Short skipped")
            video = video or make_video(pub, paths, caption)
            youtube.upload(cfg, video, youtube.title_for(cfg, shorts),
                           youtube.description_for(shorts, caption), shorts["meta"]["tags"])
            youtube.count(STATE, now)
            _mark(key, "yt", now)
        except Exception as ex:
            errors.append(f"YouTube Short ({label}): {ex}")
    if errors:
        raise RuntimeError("; ".join(errors))


STATE = {}


def youtube_test(cfg):
    """TASK=youtube_test: upload the newest news Reel already made (media branch) to YouTube as an
    UNLISTED Short, to check the YouTube keys without waiting for new news. Publishes nothing else."""
    vids = sorted(publish.MEDIA.glob("*/*/*/news_*_reel.mp4"), key=lambda p: p.name)
    if not vids:
        raise SystemExit("youtube_test: no news reel video found in the media branch")
    if not youtube.configured():
        raise SystemExit("youtube_test: YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN missing")
    titles = STATE.get("news_recent_titles") or ["Kuzey Kıbrıs haberleri"]
    cfg = dict(cfg, youtube=dict(cfg.get("youtube", {}), privacy="unlisted"))
    vid = youtube.upload(cfg, vids[-1], f"TEST · {titles[-1]}"[:90] + " #Shorts",
                         "Test upload (unlisted) – GHEBRES autopost YouTube check.", ["KKTC", "test"])
    log.info("youtube_test ok: %s -> https://youtube.com/shorts/%s", vids[-1].name, vid)


def facebook_test(cfg):
    """TASK=facebook_test: check the Facebook Page token and upload the newest news image as a HIDDEN
    (unpublished) photo, so nothing appears on the Page. Publishes nothing else."""
    if not publish.fb_configured():
        raise SystemExit("facebook_test: FB_PAGE_TOKEN missing")
    publish.fb_check(cfg)
    imgs = sorted(publish.MEDIA.glob("*/*/*/news_*.png"), key=lambda p: p.name)
    if imgs:
        pid = publish.fb_photo(cfg, imgs[-1], "TEST (hidden) – GHEBRES autopost Facebook check.", published=False)
        log.info("facebook_test ok: hidden photo %s uploaded from %s", pid, imgs[-1].name)
    else:
        log.info("facebook_test ok: token works (no news image found to test the upload)")


def main():
    global STATE
    cfg = load_config()
    now = now_local(cfg)
    STATE = publish.media_open()
    if os.environ.get("TASK", "").lower() == "youtube_test":
        youtube_test(cfg)
        return
    if os.environ.get("TASK", "").lower() == "facebook_test":
        facebook_test(cfg)
        return
    jobs = due(cfg, now, STATE, "any")
    log.info("now %s → jobs %s", now.isoformat(timespec="minutes"), jobs)
    failures = []
    for name, key in jobs:
        try:
            if name == "weather":
                from . import weather
                spec, evening = weather.fetch(cfg, now)
                ship(cfg, now, build(spec), captions.weather(cfg, spec, evening), name, key=f"{name}:{key}")
            elif name == "pharmacy":
                from . import pharmacy
                spec = pharmacy.fetch(cfg, now)
                ship(cfg, now, build(spec), captions.pharmacy(cfg, spec), name, key=f"{name}:{key}")
            elif name == "news":
                from . import news
                items = news.make(cfg, now, STATE) or []
                log.info("news: %d stories to publish", len(items))
                errs = []
                for spec, meta in items:
                    try:
                        yt = dict(spec, meta={"tags": ["KKTC", "KuzeyKıbrıs", "Kıbrıs", "NorthernCyprus", "قبرس_شمالی",
                                                       *(meta.get("hashtags_fa") or [])[:4]],
                                             "full": meta.get("full"), "link": meta.get("link")})
                        ship(cfg, now, build(spec), captions.news(cfg, spec, meta), f"news {spec['name']}",
                             reel=True, shorts=yt, facebook=True)
                    except Exception as ex:  # one failed story must not stop the others
                        log.error("news %s failed: %s", spec["name"], ex)
                        errs.append(str(ex))
                if errs:
                    # stories that did go out are already recorded, so this hour is not repeated
                    STATE.setdefault("done", {})[f"{name}:{key}"] = now.isoformat(timespec="minutes")
                    raise RuntimeError("; ".join(errs))
            if not publish.dry_run(cfg):
                STATE.setdefault("done", {})[f"{name}:{key}"] = now.isoformat(timespec="minutes")
        except Exception as ex:
            log.error("%s failed: %s\n%s", name, ex, traceback.format_exc())
            failures.append(f"{name}: {ex}")
    cutoff = (now - dt.timedelta(days=4)).strftime("%Y-%m-%d")
    STATE["sent"] = {k: v for k, v in STATE.get("sent", {}).items() if v >= cutoff}
    if not publish.dry_run(cfg) or not os.environ.get("GITHUB_REPOSITORY"):
        publish.media_save(STATE, now)
    if failures:
        publish.alert("\n".join(failures))
        sys.exit(1)


if __name__ == "__main__":
    main()
