"""Hourly news: collect fresh stories from RSS, pick one and publish it in TR / EN / FA.

Writers, in order of preference:
- ANTHROPIC_API_KEY set -> Claude picks the story and writes the three versions (paid API).
- GEMINI_API_KEY set    -> Google Gemini (free tier) does the same job.
- neither, or the AI call fails -> free mode: keyword-based pick + Google Translate (deep-translator).
"""
import calendar
import datetime as dt
import hashlib
import json
import re

import feedparser
from bs4 import BeautifulSoup

from .common import env, http, log

ICONS = ["news", "ship", "plane", "car", "health", "money", "alert", "building"]


def norm_key(title):
    t = re.sub(r"[^\wçğıöşüâîû]+", " ", title.lower())
    return hashlib.sha1(" ".join(t.split())[:80].encode()).hexdigest()[:16]


def clean_html(s):
    return " ".join(BeautifulSoup(s or "", "html.parser").get_text(" ").split())


def collect(cfg, now, seen):
    ncfg = cfg["news"]
    cutoff = now.timestamp() - ncfg.get("max_age_hours", 6) * 3600
    sess = http()
    out, report = [], []
    for src in ncfg["sources"]:
        try:
            r = sess.get(src["url"], timeout=25)
            r.raise_for_status()
            feed = feedparser.parse(r.content)
            n = 0
            for e in feed.entries[:40]:
                ts = None
                for k in ("published_parsed", "updated_parsed"):
                    if e.get(k):
                        ts = calendar.timegm(e[k])
                        break
                if ts and ts < cutoff:
                    continue
                title = clean_html(e.get("title", ""))
                source = src["name"]
                # Google News titles end with " - Outlet"
                if "news.google." in src["url"] and " - " in title:
                    title, source = title.rsplit(" - ", 1)
                key = norm_key(title)
                if not title or key in seen:
                    continue
                pic = ""
                for m in (e.get("media_content") or []) + (e.get("media_thumbnail") or []):
                    if m.get("url") and (m.get("medium", "image") == "image" or "image" in m.get("type", "image")):
                        pic = m["url"]
                        break
                if not pic:
                    for l in e.get("links", []):
                        if l.get("rel") == "enclosure" and l.get("type", "").startswith("image"):
                            pic = l.get("href", "")
                            break
                out.append({"key": key, "title": title, "source": source, "link": e.get("link", ""),
                            "image": pic, "summary": clean_html(e.get("summary", ""))[:500],
                            "published": dt.datetime.utcfromtimestamp(ts).isoformat() + "Z" if ts else ""})
                n += 1
            report.append(f"{src['name']}: {n}")
        except Exception as ex:  # a broken feed must not stop the run
            report.append(f"{src['name']}: FAILED ({type(ex).__name__})")
    log.info("news feeds: %s", "; ".join(report))
    uniq, keys = [], set()
    for c in out:
        if c["key"] not in keys:
            keys.add(c["key"])
            uniq.append(c)
    return uniq[:40], report


def article_text(url):
    if not url or "news.google." in url:
        return ""
    try:
        r = http().get(url, timeout=25)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for t in soup(["script", "style", "nav", "footer", "header", "aside"]):
            t.decompose()
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        paras = [p for p in paras if len(p) > 50]
        return "\n".join(paras)[:4000]
    except Exception:
        return ""


def _page_image(url):
    """The article's share picture (og:image / twitter:image)."""
    if not url or "news.google." in url:
        return ""
    try:
        r = http().get(url, timeout=25)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for attr, name in (("property", "og:image"), ("name", "twitter:image"), ("property", "og:image:url")):
            t = soup.find("meta", attrs={attr: name})
            if t and t.get("content", "").startswith("http"):
                return t["content"].strip()
    except Exception:
        pass
    return ""


def story_image(c, name):
    """Download the news outlet's own photo for this story; None if there is no usable one."""
    from .common import ROOT
    for url in (c.get("image"), _page_image(c.get("link"))):
        if not url or any(x in url.lower() for x in ("logo", "favicon", "placeholder", "default")):
            continue
        try:
            r = http().get(url, timeout=25)
            ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if r.status_code != 200 or not ctype.startswith("image/") or len(r.content) < 15000:
                continue  # missing, not a picture, or a tiny icon
            ext = {"image/png": "png", "image/webp": "webp"}.get(ctype, "jpg")
            out = ROOT / "out"
            out.mkdir(exist_ok=True)
            path = out / f"{name}_photo.{ext}"
            path.write_bytes(r.content)
            log.info("news: story photo %s (%d KB)", url, len(r.content) // 1024)
            return str(path)
        except Exception:
            continue
    log.info("news: no story photo, using the default picture")
    return None


def _client():
    import anthropic
    return anthropic.Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))


def _json(text):
    a, b = text.find("{"), text.rfind("}")
    raw = text[a:b + 1]
    try:
        return json.loads(raw, strict=False)  # strict=False: raw line breaks inside long texts are OK
    except ValueError:
        # small models sometimes add trailing commas or curly quotes -> repair and try once more
        fixed = raw.replace("\u201c", '"').replace("\u201d", '"')
        fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
        return json.loads(fixed, strict=False)


def _ask_json(cfg, system, user, max_tokens=1500, tries=2):
    """Ask the AI for JSON; if the answer is not valid JSON, ask again before giving up."""
    last = None
    for _ in range(tries):
        try:
            return _json(_ask(cfg, system, user, max_tokens))
        except ValueError as ex:
            last = ex
            log.warning("news: AI answer was not valid JSON (%s); asking again", ex)
    raise last


def _ask_claude(cfg, system, user, max_tokens):
    msg = _client().messages.create(
        model=cfg["news"].get("model", "claude-sonnet-5-5"), max_tokens=max_tokens,
        system=system, messages=[{"role": "user", "content": user}])
    return "".join(getattr(b, "text", "") for b in msg.content)


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"


_GEMINI_MODELS = None


def _gemini_models(cfg, key):
    """Ask Google which models this key can use; prefer the configured ones, then any text 'flash' model."""
    global _GEMINI_MODELS
    if _GEMINI_MODELS is not None:
        return _GEMINI_MODELS
    wanted = cfg["news"].get("gemini_models") or []
    avail = []
    try:
        r = http().get("https://generativelanguage.googleapis.com/v1beta/models",
                       params={"pageSize": 200}, headers={"x-goog-api-key": key}, timeout=30)
        r.raise_for_status()
        for m in r.json().get("models", []):
            name = m.get("name", "").split("/")[-1]
            if "generateContent" not in m.get("supportedGenerationMethods", []):
                continue
            if "flash" not in name or any(x in name for x in ("image", "tts", "audio", "live", "embed", "vision")):
                continue
            avail.append(name)
    except Exception as ex:
        log.warning("gemini: could not list models (%s)", ex)
    def rank(n):  # configured first, then normal gemini-*-flash(-lite), then preview/exp, other families last
        family = 0 if re.match(r"gemini-(\d|flash)", n) and "omni" not in n else 1
        return (wanted.index(n) if n in wanted else 99, family, "preview" in n or "exp" in n)
    ordered = sorted(sorted(set(avail), reverse=True), key=rank)
    _GEMINI_MODELS = ordered[:7] or wanted or ["gemini-flash-latest"]
    log.info("gemini models to try: %s", ", ".join(_GEMINI_MODELS))
    return _GEMINI_MODELS


def _ask_gemini(cfg, system, user, max_tokens):
    key = env("GEMINI_API_KEY", required=True)
    models = _gemini_models(cfg, key)
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": max(max_tokens, 2048),
                                 "responseMimeType": "application/json"}}
    import time
    last, tried = None, []
    for m in models:  # first model that answers wins; busy or missing models are skipped
        for attempt in range(2):
            try:
                r = http().post(GEMINI_URL.format(m), json=body, timeout=45,
                                headers={"x-goog-api-key": key, "Content-Type": "application/json"})
            except Exception as ex:  # timeout / connection problem -> treat like "busy"
                last = f"{m}: {type(ex).__name__}"
                time.sleep(5)
                continue
            if r.status_code in (429, 500, 503):  # busy / rate limited -> wait, retry, then next model
                last = f"{m}: HTTP {r.status_code}"
                if attempt == 1:
                    tried.append(last)
                time.sleep(6)
                continue
            break
        else:
            continue
        if r.status_code == 404:
            last = f"{m}: not found"
            tried.append(last)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"gemini {m} HTTP {r.status_code}: {r.text[:300]}")
        parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text:
            last = f"{m}: empty answer"
            continue
        log.info("news: written by %s", m)
        return text
    raise RuntimeError(f"gemini: no usable model ({'; '.join(tried + [last or ''])})")


def _ask(cfg, system, user, max_tokens=1500):
    if env("ANTHROPIC_API_KEY"):
        return _ask_claude(cfg, system, user, max_tokens)
    return _ask_gemini(cfg, system, user, max_tokens)


PICK_SYS = """You are the news editor of GHEBRES OFFICIAL, a Persian-language news page about Northern Cyprus (KKTC).
Choose EVERY candidate that is worth publishing this hour, most important first. Prefer: concrete, verifiable,
local to Northern Cyprus, useful to the audience. Leave out: duplicates of recently posted stories or of each other
(same event = duplicate, keep only the best one), opinion columns, gossip, astrology, ads, sports results of minor
leagues, stories about private individuals' tragedies, graphic violence.
Reply with JSON only: {"picks": [<index>, ...], "reason": "<short>"}  (empty list if nothing is worth publishing)"""

WRITE_SYS = """You write short news cards for GHEBRES OFFICIAL (Northern Cyprus news, Instagram stories + Telegram).
Rules:
- Use ONLY facts in the provided source text. Never add numbers, names, dates or causes that are not there.
- Neutral, factual tone. No opinion, no emojis, no clickbait.
- Do not name private individuals involved in crimes or accidents; officials and institutions are fine.
- Three languages, in this order: Turkish (tr), English (en), Persian (fa).
- title: one clear sentence, max 70 characters. body: 2-3 short sentences, max 260 characters.
- Persian: natural Iranian Persian, correct half-spaces (ZWNJ, e.g. می‌شود), Persian place names
  (نیکوزیا, گیرنه, فاماگوستا, ایسکله, گوزل‌یورت, لفکه, کارپاز). Keep brand/institution names readable.
- icon: one of news, ship, plane, car, health, money, alert, building.
- If the source text is too thin to write a correct summary, return {"skip": true}.
Reply with JSON only:
{"tr":{"title":"","body":""},"en":{"title":"","body":""},"fa":{"title":"","body":""},"icon":"news","hashtags_fa":["",""]}"""


FULL_SYS = """You write the full news text for the YouTube description of GHEBRES OFFICIAL (Northern Cyprus news).
Rules:
- Retell the WHOLE story from the source text: every fact, number, name of institution, date and quote that is there.
- Use ONLY facts in the provided source text. Never add anything that is not there. No opinion, no emojis.
- Do not name private individuals involved in crimes or accidents; officials and institutions are fine.
- Plain paragraphs (separate them with a blank line), max 1400 characters per language.
- Three languages: Persian (fa), English (en), Turkish (tr).
- Persian: natural Iranian Persian, correct half-spaces (ZWNJ), Persian place names
  (نیکوزیا, گیرنه, فاماگوستا, ایسکله, گوزل‌یورت, لفکه, کارپاز).
Reply with JSON only: {"fa":"","en":"","tr":""}"""


def _full_ai(cfg, src_text):
    """Full story text in fa/en/tr for the YouTube description; None if the AI cannot give it."""
    try:
        out = _ask_json(cfg, FULL_SYS, src_text, 4000)
        full = {k: str(out.get(k) or "").strip() for k in ("fa", "en", "tr")}
        return full if any(full.values()) else None
    except Exception as ex:  # the Short then gets the short text, as before
        log.warning("news: full text for YouTube failed (%s)", ex)
        return None


def _full_free(c, body):
    """Free mode: the article's own text (Turkish) and its machine translations, for the YouTube description."""
    text = article_text(c.get("link"))
    paras = [p for p in text.split("\n") if len(p) > 50 and p[:40] != c["title"][:40]]
    tr = "\n\n".join(paras)[:1400].rsplit(" ", 1)[0] if paras else ""
    if len(tr) <= len(body) + 40:
        return None  # nothing more than the short text
    full = {"tr": tr}
    for lang in ("fa", "en"):
        try:
            full[lang] = _translate(tr, lang)
        except Exception as ex:
            log.warning("news (free): full text translation %s failed (%s)", lang, ex)
    return full


# ------------------------------------------------------------------ free mode (no API key, no cost)
# Practical topics for the audience get a higher score; unsuitable topics are never picked.
BOOST = {
    3: ["ulaşım", "trafik", "yol ", "yolu", "kapalı", "liman", "havaliman", "ercan", "uçuş", "feribot", "otobüs",
        "elektrik", "kesinti", "su kesintisi", "akaryakıt", "benzin", "fiyat", "zam", "asgari ücret", "döviz",
        "sterlin", "euro", "dolar", "ikamet", "vize", "çalışma izni", "öğrenci", "üniversite", "okul", "sınav",
        "sağlık", "hastane", "eczane", "aşı", "hava durumu", "fırtına", "yağış", "sel", "uyarı", "deprem",
        "yangın", "tatil", "bayram", "festival", "etkinlik", "konser"],
    1: ["bakan", "başbakan", "cumhurbaşkanı", "meclis", "hükümet", "ekonomi", "turizm", "belediye", "yatırım",
        "inşaat", "konut", "emlak", "ihracat", "bütçe"],
}
BLOCK = ["burç", "magazin", "cinayet", "intihar", "taciz", "tecavüz", "istismar", "ceset", "öldürül", "bıçak",
         "silahlı", "uyuşturucu", "öldü", "hayatını kaybetti", "yaşamını yitirdi", "kartel", "nefret",
         "düşmanlık", "terör", "köşe yazısı", "yazarımız", "reklam", "sponsor", "iddaa", "bahis", "maç sonucu"]
ICON_WORDS = {"ship": ["liman", "feribot", "gemi", "yat "], "plane": ["havaliman", "ercan", "uçuş", "uçak"],
              "car": ["trafik", "yol ", "yolu", "kaza", "araç", "otobüs", "akaryakıt", "benzin"],
              "health": ["sağlık", "hastane", "eczane", "aşı", "doktor"],
              "money": ["fiyat", "zam", "ücret", "döviz", "sterlin", "euro", "dolar", "ekonomi", "bütçe", "vergi"],
              "alert": ["uyarı", "fırtına", "sel", "yangın", "deprem", "kesinti"],
              "building": ["inşaat", "konut", "emlak", "belediye", "üniversite", "okul", "proje"]}
# Turkish place names -> forms that translate well; then Persian fixes
PLACES_TR = {"Gazimağusa": "Famagusta", "Mağusa": "Famagusta", "Lefkoşa": "Nicosia", "Girne": "Kyrenia",
             "Güzelyurt": "Güzelyurt", "Lefke": "Lefke", "Karpaz": "Karpas"}
FA_FIX = {"کیرنیا": "گیرنه", "کرینیا": "گیرنه", "نیکوزیا": "نیکوزیا", "فاماگوستا": "فاماگوستا",
          "قبرس شمالی ترکیه": "قبرس شمالی", "جمهوری ترک قبرس شمالی": "قبرس شمالی"}


def _low(s):
    return (s or "").replace("İ", "i").replace("I", "ı").lower()


def _body_for(c):
    """Real story text: the feed summary, else the first paragraphs of the article page."""
    summ = " ".join((c.get("summary") or "").split())
    if len(summ) >= len(c["title"]) + 40 and summ[:40] != c["title"][:40]:
        return summ
    text = article_text(c.get("link"))
    paras = [p for p in text.split("\n") if len(p) > 80 and p[:40] != c["title"][:40]]
    return " ".join(paras[:2])


def _score(c, recent):
    t = _low(c["title"] + " " + c["summary"])
    if any(b in t for b in BLOCK):
        return None
    words = set(_low(c["title"]).split())
    for r in recent:  # same event already posted -> skip
        rw = set(_low(r).split())
        if words and len(words & rw) / max(len(words), 1) >= 0.6:
            return None
    score = sum(w * sum(1 for k in kws if k in t) for w, kws in BOOST.items())
    letters = [ch for ch in c["title"] if ch.isalpha()]
    if letters and sum(ch.isupper() for ch in letters) / len(letters) > 0.6:  # SHOUTING headline
        score -= 3
    if "kktc" in t or "kıbrıs" in t or any(_low(p) in t for p in PLACES_TR):
        score += 1
    return score


def _sentences(text, limit):
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > 60 else cut.rsplit(" ", 1)[0] + "…"


def _translate(text, target):
    import time
    from deep_translator import GoogleTranslator, MyMemoryTranslator
    src = text
    if target == "fa":
        for k, v in PLACES_TR.items():
            src = src.replace(k, v)
    out, errors = "", []
    for attempt in range(3):  # Google often rate-limits shared GitHub servers -> wait and retry
        try:
            out = GoogleTranslator(source="tr", target=target).translate(src) or ""
            if out:
                break
        except Exception as ex:
            errors.append(f"google: {type(ex).__name__}")
            time.sleep(4 * (attempt + 1))
    if not out:
        try:
            codes = {"en": "en-GB", "fa": "fa-IR"}
            out = MyMemoryTranslator(source="tr-TR", target=codes[target]).translate(src[:450]) or ""
        except Exception as ex:
            errors.append(f"mymemory: {type(ex).__name__}")
    if not out:
        raise RuntimeError("; ".join(errors) or "empty translation")
    if target == "fa":
        for k, v in FA_FIX.items():
            out = out.replace(k, v)
    return out.strip()


def make_free(cfg, now, state):
    seen = set(state.get("news_seen", []))
    cands, _ = collect(cfg, now, seen)
    if not cands:
        log.info("news (free): nothing new")
        return []
    recent = state.get("news_recent_titles", [])[-20:]
    scored, rejected = [], []
    for i, c in enumerate(cands):
        sc = _score(c, recent)
        (rejected.append(c["key"]) if sc is None else scored.append((sc, i, c)))
    # unsuitable items are remembered so they are not checked again; good ones stay for later hours
    state.setdefault("news_seen", []).extend(rejected)
    if not scored:
        log.info("news (free): no suitable story this hour")
        return []
    scored.sort(key=lambda x: (-x[0], x[1]))
    limit, items, recent = max_per_hour(cfg), [], list(recent)
    for _, _, cand in scored[:limit * 3]:  # best stories that actually have text (headline-only items are skipped)
        if len(items) >= limit:
            break
        if items and _score(cand, recent) is None:  # same event as a story already picked this hour
            state["news_seen"].append(cand["key"])
            continue
        body = _body_for(cand)
        if len(body) < 80:
            state["news_seen"].append(cand["key"])  # no text -> never usable
            continue
        res = _free_one(cfg, now, state, cand, body, len(items))
        if res:
            items.append(res)
            recent.append(cand["title"])
    if not items:
        log.info("news (free): no story with full text this hour")
    return items


def _free_one(cfg, now, state, c, body, n):
    title = _sentences(c["title"], 110)
    body = _sentences(body, 380)
    tr = {"title": title, "body": body}
    try:
        en = {"title": _translate(title, "en"), "body": _translate(body, "en") if body else ""}
        fa = {"title": _translate(title, "fa"), "body": _translate(body, "fa") if body else ""}
    except Exception as ex:
        log.warning("news (free): translation failed (%s); skipping this hour", ex)
        state["news_seen"] = [k for k in state["news_seen"] if k != c["key"]]  # try again next hour
        return None
    t = _low(title + " " + body)
    icon = next((ic for ic, kws in ICON_WORDS.items() if any(k in t for k in kws)), "news")
    state["news_seen"].append(c["key"])
    log.info("news (free): picked [%s] %s", c["source"], title)
    spec = {"name": f"news_{now:%Y%m%d_%H}_{n + 1}", "layout": "news3", "date": now.date().isoformat(),
            "icon": icon, "source": c["source"], "tr": tr, "en": en, "fa": fa}
    photo = story_image(c, spec["name"])
    if photo:
        spec["image"] = photo
    meta = {"link": c["link"], "source": c["source"], "hashtags_fa": ["اخبار_قبرس"], "full": _full_free(c, body)}
    state.setdefault("news_recent_titles", []).append(title)
    return spec, meta


def max_per_hour(cfg):
    return max(1, int(cfg["news"].get("max_per_hour", 5)))


def make(cfg, now, state):
    """All new, suitable stories of this hour (up to news.max_per_hour) as a list of (spec, meta)."""
    if not (env("ANTHROPIC_API_KEY") or env("GEMINI_API_KEY")):
        return make_free(cfg, now, state)
    try:
        return make_ai(cfg, now, state)
    except Exception as ex:  # AI down / quota used up -> still post this hour
        log.warning("news: AI writer failed (%s); using free mode", ex)
        return make_free(cfg, now, state)


def make_ai(cfg, now, state):
    seen = set(state.get("news_seen", []))
    cands, report = collect(cfg, now, seen)
    # headline-only items (Google News links, no summary) cannot give a full story text -> leave them out
    cands = [c for c in cands if "news.google." not in (c.get("link") or "")
             or len(c.get("summary") or "") >= len(c["title"]) + 40]
    if not cands:
        log.info("news: nothing new")
        return None
    recent = state.get("news_recent_titles", [])[-20:]
    listing = "\n".join(f"[{i}] ({c['source']}, {c['published']}) {c['title']} — {c['summary'][:200] or '(headline only)'}"
                        for i, c in enumerate(cands))
    pick = _ask_json(cfg, PICK_SYS,
                      f"Audience: {cfg['news'].get('audience', '')}\n\nRecently posted (do not repeat):\n"
                      + "\n".join(f"- {t}" for t in recent) + f"\n\nCandidates:\n{listing}", 300)
    raw = pick.get("picks")
    if raw is None:
        raw = [] if pick.get("pick") is None else [pick.get("pick")]
    idxs = []
    for i in raw if isinstance(raw, list) else [raw]:
        try:
            i = int(i)
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(cands) and i not in idxs:
            idxs.append(i)
    limit = max_per_hour(cfg)
    # items the editor did not choose are remembered so they are not re-evaluated every hour;
    # chosen items over the hourly limit stay for the next hour
    state.setdefault("news_seen", []).extend(c["key"] for i, c in enumerate(cands) if i not in idxs)
    if not idxs:
        log.info("news: editor skipped this hour (%s)", pick.get("reason"))
        return []
    log.info("news: editor picked %d stories (publishing up to %d)", len(idxs), limit)
    items = []
    for n, i in enumerate(idxs[:limit]):
        try:
            res = _write_ai(cfg, now, state, cands[i], n)
        except Exception as ex:
            if not items:
                raise  # AI not usable at all -> free mode
            log.warning("news: could not write story %r (%s); it stays for the next hour", cands[i]["title"], ex)
            continue
        if res:
            items.append(res)
    return items


def _write_ai(cfg, now, state, c, n):
    body = article_text(c["link"])
    src_text = f"Headline: {c['title']}\nOutlet: {c['source']}\nRSS summary: {c['summary']}\n\nArticle text:\n{body or '(not available)'}"
    out = _ask_json(cfg, WRITE_SYS, src_text, 1500)
    state.setdefault("news_seen", []).append(c["key"])
    if out.get("skip"):
        log.info("news: writer skipped thin story: %s", c["title"])
        return None
    icon = out.get("icon") if out.get("icon") in ICONS else "news"
    spec = {"name": f"news_{now:%Y%m%d_%H}_{n + 1}", "layout": "news3", "date": now.date().isoformat(),
            "icon": icon, "source": c["source"], "tr": out["tr"], "en": out["en"], "fa": out["fa"]}
    photo = story_image(c, spec["name"])
    if photo:
        spec["image"] = photo
    meta = {"link": c["link"], "source": c["source"], "hashtags_fa": out.get("hashtags_fa", []),
            "full": _full_ai(cfg, src_text)}
    state.setdefault("news_recent_titles", []).append(out["tr"]["title"])
    return spec, meta
