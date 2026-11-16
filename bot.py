#!/usr/bin/env python3
"""Telegram public channels -> your personal channel (serverless, stdlib only).

Runs on GitHub Actions. Reads public channels through their web preview
(https://t.me/s/<channel>), forwards new posts to TARGET_CHAT via the Bot API and keeps
all state as JSON files committed back to the repo (git = database).

v2 extras: cross-channel duplicate merging (🔁), smart mode + digest, watch/mute lists,
trend detection, searchable archive, HTML dashboard, health alerts.
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

import analyze
import dashboard
import store

BOT_TOKEN = os.environ["BOT_TOKEN"]
TARGET_CHAT = os.environ["TARGET_CHAT"]          # @mychannel or -100123...
SEND_ON_FIRST_RUN = int(os.environ.get("SEND_ON_FIRST_RUN", "0"))  # how many latest posts to send the first time
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "20"))             # per channel, avoids flooding
FORCE_DIGEST = os.environ.get("FORCE_DIGEST", "").lower() == "true"
STATE_FILE = "state.json"
CHANNELS_FILE = "channels.json"   # managed by the bot (add/remove via chat)
OWNER_ID = os.environ.get("OWNER_ID", "").strip()  # your numeric Telegram user id
FAIL_ALERT = 6                    # consecutive failed runs before warning the owner
UA = "Mozilla/5.0 (compatible; ChannelForwarder/2.0)"


# ───────────────────────── channels ─────────────────────────
def normalize(c):
    """'@Ava', 'https://t.me/ava/12', 'ava' -> 'ava' (or None if invalid)."""
    c = (c or "").strip().lstrip("@")
    c = re.sub(r"^(https?://)?(www\.)?t\.me/(s/)?", "", c, flags=re.I).split("/")[0].split("?")[0]
    c = c.lower()
    return c if re.fullmatch(r"[a-z][a-z0-9_]{2,31}", c) else None


def load_channels():
    """channels.json is the source of truth; channels.txt / CHANNELS env only seed it."""
    if os.path.exists(CHANNELS_FILE):
        with open(CHANNELS_FILE, encoding="utf-8") as f:
            return list(json.load(f).get("channels", []))
    env = os.environ.get("CHANNELS", "").strip()
    items = re.split(r"[\s,]+", env) if env else []
    if os.path.exists("channels.txt"):
        with open("channels.txt", encoding="utf-8") as f:
            for line in f:
                line = line.split("#")[0].strip()
                if line:
                    items.append(line)
    out = []
    for c in items:
        c = normalize(c)
        if c and c not in out:
            out.append(c)
    return out


def save_channels(channels):
    with open(CHANNELS_FILE, "w", encoding="utf-8") as f:
        json.dump({"channels": channels}, f, indent=2, ensure_ascii=False)


def extract_names(text, loose):
    """loose=True (after /add or /remove): every word is a channel; else only @x / t.me/x."""
    if loose:
        cands = re.split(r"[\s,،]+", text)
    else:
        cands = re.findall(r"(?:https?://)?(?:www\.)?t\.me/[A-Za-z0-9_]+|@[A-Za-z0-9_]+", text)
    out = []
    for c in cands:
        n = normalize(c)
        if n and n not in out:
            out.append(n)
    return out


# ───────────────────────── Telegram I/O ─────────────────────────
def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def api(method, **params):
    data = urllib.parse.urlencode(params).encode()
    url = "https://api.telegram.org/bot%s/%s" % (BOT_TOKEN, method)
    for _ in range(4):
        try:
            with urllib.request.urlopen(url, data=data, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = {}
            try:
                body = json.load(e)
            except Exception:
                pass
            if e.code == 429:
                time.sleep(body.get("parameters", {}).get("retry_after", 5) + 1)
                continue
            raise RuntimeError("%s failed: %s %s" % (method, e.code, body.get("description")))
    raise RuntimeError("%s failed after retries" % method)


def api_file(method, fields, filename, data, field="document"):
    """multipart/form-data upload (used to deliver the dashboard)."""
    b = "----tg" + os.urandom(8).hex()
    parts = []
    for k, v in fields.items():
        parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode())
    parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                  'Content-Type: text/html\r\n\r\n' % (b, field, filename)).encode() + data + b"\r\n")
    parts.append(("--%s--\r\n" % b).encode())
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (BOT_TOKEN, method), data=b"".join(parts),
        headers={"Content-Type": "multipart/form-data; boundary=" + b})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError("%s failed: %s" % (method, e.code))


def tg_reply(chat_id, text):
    try:
        api("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview="true")
    except RuntimeError as e:
        print("reply failed:", e)


def dm_owner(text):
    if OWNER_ID:
        tg_reply(OWNER_ID, text)


# ───────────────────────── web-preview parsing ─────────────────────────
class TextConverter(HTMLParser):
    """Converts Telegram web-preview HTML to Telegram-supported HTML."""
    MAP = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u",
           "s": "s", "strike": "s", "del": "s", "code": "code", "pre": "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.out.append("\n")
        elif tag == "a":
            href = dict(attrs).get("href", "")
            if href.startswith("//"):
                href = "https:" + href
            if href.startswith("http"):
                self.out.append('<a href="%s">' % html.escape(href, quote=True))
                self.stack.append("a")
            else:
                self.stack.append(None)
        elif tag in self.MAP:
            self.out.append("<%s>" % self.MAP[tag])
            self.stack.append(self.MAP[tag])
        else:
            self.stack.append(None)

    def handle_endtag(self, tag):
        if tag == "br":
            return
        if self.stack:
            t = self.stack.pop()
            if t:
                self.out.append("</%s>" % t)

    def handle_data(self, data):
        self.out.append(html.escape(data, quote=False))


def convert_text(fragment):
    p = TextConverter()
    p.feed(fragment)
    p.close()
    while p.stack:  # close anything left open
        t = p.stack.pop()
        if t:
            p.out.append("</%s>" % t)
    return "".join(p.out).strip()


def parse_channel(page):
    posts = []
    for chunk in page.split("tgme_widget_message_wrap")[1:]:
        m = re.search(r'data-post="([^"/]+)/(\d+)"', chunk)
        if not m:
            continue
        text_m = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
        photo = re.search(
            r"tgme_widget_message_photo_wrap[^>]*background-image:url\('([^']+)'\)", chunk)
        video = re.search(r'<video[^>]*src="([^"]+)"', chunk)
        when = re.search(r'<time[^>]*datetime="([^"]+)"', chunk)
        posts.append({
            "channel": m.group(1),
            "id": int(m.group(2)),
            "text": convert_text(text_m.group(1)) if text_m else "",
            "photo": html.unescape(photo.group(1)) if photo else None,
            "video": html.unescape(video.group(1)) if video else None,
            "ts": when.group(1) if when else None,
        })
    posts.sort(key=lambda p: p["id"])
    return posts


# ───────────────────────── sending / editing ─────────────────────────
def compose(c):
    """Final Telegram-HTML body of a forwarded post (text + analysis + 🔁 sources + origin link)."""
    s = c["text"]
    if c.get("note"):
        s += "\n\n" + c["note"]
    if c.get("also"):
        s += "\n🔁 " + "، ".join('<a href="%s">@%s</a>' % (l, n) for n, l in c["also"])
    s += '\n\n📢 <a href="%s">@%s</a>' % (c["link"], c["ch"])
    return s.strip()


def send_cluster(c):
    """Send the post; remembers message_id/kind so it can be edited later (🔁 confirmations)."""
    body = compose(c)
    c["msg"] = c["kind"] = None
    media = None
    if c.get("photo"):
        media = ("sendPhoto", "photo", c["photo"])
    elif c.get("video"):
        media = ("sendVideo", "video", c["video"])

    if media and len(body) <= 1024:
        try:
            r = api(media[0], chat_id=TARGET_CHAT, parse_mode="HTML",
                    caption=body, **{media[1]: media[2]})
            c["msg"], c["kind"] = r["result"]["message_id"], "caption"
            return
        except RuntimeError as e:
            print("  media failed, falling back to text:", e)
    elif media:
        try:
            api(media[0], chat_id=TARGET_CHAT, **{media[1]: media[2]})
        except RuntimeError as e:
            print("  media failed:", e)

    single = len(body) <= 4096
    while body:  # split long text on newlines to respect the 4096 limit
        part = body[:4096]
        if len(body) > 4096:
            cut = part.rfind("\n")
            part = part[:cut] if cut > 2000 else part
        try:
            r = api("sendMessage", chat_id=TARGET_CHAT, text=part, parse_mode="HTML",
                    disable_web_page_preview="true")
            if single:
                c["msg"], c["kind"] = r["result"]["message_id"], "text"
        except RuntimeError:
            # broken HTML (split tag) -> send as plain text (not editable)
            api("sendMessage", chat_id=TARGET_CHAT, text=html.unescape(re.sub(r"<[^>]+>", "", part)),
                disable_web_page_preview="true")
        body = body[len(part):].lstrip("\n")
        time.sleep(1)


def edit_cluster(c):
    """Append the newly confirming source under the already-sent message."""
    if not c.get("msg") or not c.get("kind"):
        return
    body = compose(c)
    try:
        if c["kind"] == "caption" and len(body) <= 1024:
            api("editMessageCaption", chat_id=TARGET_CHAT, message_id=c["msg"],
                caption=body, parse_mode="HTML")
        elif c["kind"] == "text" and len(body) <= 4096:
            api("editMessageText", chat_id=TARGET_CHAT, message_id=c["msg"],
                text=body, parse_mode="HTML", disable_web_page_preview="true")
    except RuntimeError as e:
        print("  edit failed:", e)


def promote(c):
    """A queued (digest) post got confirmed by a second channel -> send it right now."""
    send_cluster(c)
    c["queued"] = False
    store.save_queue([i for i in store.load_queue() if i["k"] != c["k"]])


# ───────────────────────── smart routing ─────────────────────────
def hits(low, words):
    return [w for w in words if w and w in low]


def importance(a, watch, trendset):
    s = 4 if watch else 0
    s += 1 if a["percents"] else 0
    s += 1 if abs(a["score"]) >= 2 else 0
    s += 2 if set(a["keywords"]) & trendset else 0
    s -= 1 if a["words"] < 5 else 0
    return s


def make_cluster(ch, p, toks, note, link):
    return {"k": "%s/%d" % (ch, p["id"]), "t": sorted(toks), "ts": int(time.time()),
            "ch": ch, "id": p["id"], "text": p["text"], "photo": p["photo"], "video": p["video"],
            "note": note, "link": link, "also": [], "msg": None, "kind": None, "queued": False}


def process_post(ch, p, settings, recent, trendset):
    """Returns True if the post was new (archived), None if it was a same-channel repeat."""
    text = p["text"]
    low = analyze.plain(text).lower()
    a = analyze.analyze(text)
    link = "https://t.me/%s/%d" % (ch, p["id"])
    toks = set(sorted(analyze.tokens(text))[:120])

    m = recent.find(toks)
    if m:  # same story already seen
        if m["ch"] == ch or any(x[0] == ch for x in m["also"]):
            return None
        m["also"].append([ch, link])
        if m.get("msg"):
            edit_cluster(m)
        elif m.get("queued"):
            promote(m)
        store.archive(ch, p["id"], p.get("ts"), text, a["sentiment"], a["keywords"], m["k"])
        analyze.record(ch, text)
        return True

    watch = hits(low, settings["watch"])
    note = analyze.summary_line(text)
    if watch:
        note = "🔔 " + html.escape("، ".join(watch), quote=False) + ("\n" + note if note else "")
    c = make_cluster(ch, p, toks, note, link)

    if hits(low, settings["mute"]):
        print("  muted", c["k"])
    elif settings["mode"] == "smart" and importance(a, watch, trendset) < settings["threshold"]:
        c["queued"] = True
        q = store.load_queue()
        q.append({"k": c["k"], "ch": ch, "id": p["id"], "link": link, "ts": c["ts"],
                  "s": a["sentiment"], "snip": analyze.plain(text).strip()[:100]})
        store.save_queue(q)
        recent.add(c)
    else:
        send_cluster(c)
        recent.add(c)
    store.archive(ch, p["id"], p.get("ts"), text, a["sentiment"], a["keywords"], c["k"])
    analyze.record(ch, text)
    return True


def send_lines(lines, limit=3800):
    buf = ""
    for ln in lines:
        if buf and len(buf) + len(ln) + 1 > limit:
            api("sendMessage", chat_id=TARGET_CHAT, text=buf, parse_mode="HTML", disable_web_page_preview="true")
            buf = ""
        buf += ("\n" if buf else "") + ln
    if buf:
        api("sendMessage", chat_id=TARGET_CHAT, text=buf, parse_mode="HTML", disable_web_page_preview="true")


def flush_digest(settings, recent, force):
    q = store.load_queue()
    if not q:
        return 0
    age_h = (time.time() - min(i["ts"] for i in q)) / 3600
    if not force and age_h < settings["digest_hours"]:
        return 0
    lines = ["🗞 <b>خلاصهٔ %d پست</b>" % len(q)]
    tr = [w for w, _, _ in analyze.trends(min_count=3)] or [w for w, _ in analyze.top_today(5)]
    if tr:
        lines.append("🔥 " + "، ".join(html.escape(w) for w in tr))
    icon = {"pos": "🟢", "neg": "🔴", "neu": "⚪️"}
    by = {}
    for i in q[:60]:
        by.setdefault(i["ch"], []).append(i)
    for ch, items in by.items():
        lines.append("\n<b>@%s</b>" % ch)
        for i in items:
            lines.append('%s <a href="%s">%s</a>' % (icon.get(i["s"], "⚪️"), i["link"],
                                                    html.escape(i["snip"] or "(بدون متن)")))
    if len(q) > 60:
        lines.append("\n… و %d مورد دیگر" % (len(q) - 60))
    send_lines(lines)
    keys = {i["k"] for i in q}
    for c in recent.items:
        if c["k"] in keys:
            c["queued"] = False
    store.save_queue([])
    return len(q)


def trend_alert(state):
    day = analyze.today()
    sent = state.get("_trend") or {}
    if sent.get("d") != day:
        sent = {"d": day, "w": []}
    fresh = [t for t in analyze.trends(min_count=4) if t[0] not in sent["w"]][:3]
    if fresh:
        lines = ["🔥 <b>موضوع داغ</b>"] + [
            "• %s — %d پست (×%s معمول)" % (html.escape(w), n, r) for w, n, r in fresh]
        try:
            api("sendMessage", chat_id=TARGET_CHAT, text="\n".join(lines), parse_mode="HTML")
            sent["w"] += [t[0] for t in fresh]
        except RuntimeError as e:
            print("trend alert failed:", e)
    state["_trend"] = sent


# ───────────────────────── chat commands ─────────────────────────
HELP = ("📌 راهنما:\n"
        "• آدرس کانال را بفرستید تا اضافه شود: @ava یا t.me/ava (چند تا هم می‌شود)\n"
        "• /list ← کانال‌ها    /remove @ava ← حذف\n"
        "• /stats ← آمار    /trends ← موضوعات داغ\n"
        "• /search کلمه ← جستجو در آرشیو\n"
        "• /watch بیت‌کوین, نفت ← 🔔 کلمات مهم (با ویرگول جدا کنید)\n"
        "• /mute کلمه ← پیام‌های حاوی این کلمه ارسال نشوند\n"
        "• /unwatch و /unmute ← برداشتن کلمات\n"
        "• /mode smart ← فقط مهم‌ها فوری، بقیه در خلاصه | /mode live ← همه فوری\n"
        "• /digest ← خلاصهٔ صف را همین حالا بفرست\n"
        "• /dashboard ← داشبورد HTML\n"
        "• /settings ← تنظیمات فعلی\n"
        "⏱ ربات در هر اجرای زمان‌بندی‌شده پیام‌ها را می‌خواند، پس پاسخ کمی دیر می‌آید.")


def split_phrases(s):
    return [analyze.plain(x).strip().lower() for x in re.split(r"[,،\n]+", s) if x.strip()]


def handle_updates(channels, state, settings):
    """Read private messages sent to the bot (owner only). Returns flags for main()."""
    flags = {"digest": False, "dashboard": None}
    try:
        res = api("getUpdates", offset=state.get("_offset", 0), timeout=0,
                  allowed_updates=json.dumps(["message"]))
    except RuntimeError as e:
        print("getUpdates failed:", e)
        return flags
    for u in res.get("result", []):
        state["_offset"] = u["update_id"] + 1
        m = u.get("message")
        if not m or m.get("chat", {}).get("type") != "private":
            continue
        chat_id, uid = m["chat"]["id"], m["from"]["id"]
        text = (m.get("text") or "").strip()
        if not text:
            continue
        if not OWNER_ID:
            tg_reply(chat_id, "شناسهٔ عددی شما: %s\nآن را در GitHub Secrets با نام OWNER_ID ذخیره کنید." % uid)
            continue
        if str(uid) != OWNER_ID:
            continue  # ignore strangers silently

        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lower() if cmd.startswith("/") else ""
        if cmd in ("/start", "/help"):
            tg_reply(chat_id, HELP)
        elif cmd == "/list":
            tg_reply(chat_id, "کانال‌های فعال (%d):\n%s" % (
                len(channels), "\n".join("• @" + c for c in channels) or "—"))
        elif cmd == "/stats":
            tg_reply(chat_id, analyze.report())
        elif cmd == "/trends":
            tr = analyze.trends(min_count=2, ratio=2.0, top=8)
            if tr:
                tg_reply(chat_id, "🔥 موضوعات داغ امروز:\n" + "\n".join(
                    "• %s — %d بار (×%s معمول)" % t for t in tr))
            else:
                top = analyze.top_today(8)
                tg_reply(chat_id, "موضوع غیرعادی نیست. پرتکرار امروز:\n" +
                         ("، ".join("%s(%d)" % kv for kv in top) or "—"))
        elif cmd == "/search":
            found = store.search(rest)
            if not found:
                tg_reply(chat_id, "چیزی پیدا نشد." if rest.strip() else "کلمه‌ای بعد از /search بنویسید.")
            else:
                tg_reply(chat_id, "\n\n".join("@%s · %s\n%s\nhttps://t.me/%s/%s" % (
                    r["ch"], r["ts"][:10], r["text"][:160], r["ch"], r["id"]) for r in found))
        elif cmd in ("/watch", "/mute"):
            key = "watch" if cmd == "/watch" else "mute"
            ph = split_phrases(rest)
            if not ph:
                tg_reply(chat_id, "مثال: %s بیت‌کوین, نفت" % cmd)
            else:
                for w in ph:
                    if w not in settings[key]:
                        settings[key].append(w)
                tg_reply(chat_id, "✅ %s: %s" % (key, "، ".join(settings[key])))
        elif cmd in ("/unwatch", "/unmute"):
            key = "watch" if cmd == "/unwatch" else "mute"
            ph = split_phrases(rest)
            settings[key] = [w for w in settings[key] if w not in ph] if ph else settings[key]
            tg_reply(chat_id, "✅ %s: %s" % (key, "، ".join(settings[key]) or "—"))
        elif cmd == "/mode":
            mode = rest.strip().lower()
            if mode in ("live", "smart"):
                settings["mode"] = mode
                tg_reply(chat_id, "✅ حالت: %s" % mode)
            else:
                tg_reply(chat_id, "حالت فعلی: %s\n/mode live یا /mode smart" % settings["mode"])
        elif cmd == "/digest":
            flags["digest"] = True
        elif cmd == "/dashboard":
            flags["dashboard"] = chat_id
        elif cmd == "/settings":
            tg_reply(chat_id, "حالت: %s\n🔔 watch: %s\n🔇 mute: %s\nفاصلهٔ خلاصه: %s ساعت\nآستانهٔ اهمیت: %s\nصف خلاصه: %d" % (
                settings["mode"], "، ".join(settings["watch"]) or "—", "، ".join(settings["mute"]) or "—",
                settings["digest_hours"], settings["threshold"], len(store.load_queue())))
        elif cmd in ("/remove", "/del", "/delete"):
            lines = []
            for n in extract_names(rest, True):
                if n in channels:
                    channels.remove(n)
                    state.pop(n, None)
                    lines.append("🗑 @%s حذف شد" % n)
                else:
                    lines.append("❔ @%s در لیست نبود" % n)
            tg_reply(chat_id, "\n".join(lines) or "آدرس کانال را بعد از /remove بنویسید.")
        else:
            names = extract_names(rest if cmd == "/add" else text, cmd == "/add")
            if not names:
                tg_reply(chat_id, "آدرس کانالی پیدا نشد.\n\n" + HELP)
                continue
            lines = []
            for n in names:
                if n in channels:
                    lines.append("ℹ️ @%s از قبل در لیست است" % n)
                    continue
                try:
                    posts = [p for p in parse_channel(http_get("https://t.me/s/" + n))
                             if p["channel"].lower() == n]
                except Exception as e:
                    lines.append("❌ @%s: خطا در دسترسی (%s)" % (n, e))
                    continue
                if not posts:
                    lines.append("❌ @%s پیدا نشد یا پیش‌نمایش وب ندارد (باید کانال عمومی باشد)" % n)
                    continue
                channels.append(n)
                state[n] = posts[-1]["id"]  # start from now, don't flood old posts
                lines.append("✅ @%s اضافه شد" % n)
            tg_reply(chat_id, "\n".join(lines))
    return flags


# ───────────────────────── main ─────────────────────────
def main():
    channels = load_channels()
    state = {}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    settings = store.load_settings()
    recent = store.Recent()

    flags = handle_updates(channels, state, settings)
    save_channels(channels)
    if not channels:
        print("No channels yet. Send a channel address (e.g. @durov) to the bot.")

    trendset = {w for w, _, _ in analyze.trends(min_count=3)}
    fails = state.setdefault("_fail", {})
    posted = 0

    for ch in list(channels):
        try:
            page = http_get("https://t.me/s/" + urllib.parse.quote(ch))
            posts = [p for p in parse_channel(page) if p["channel"].lower() == ch.lower()]
            err = None if posts else "no posts (private / web preview disabled?)"
        except Exception as e:
            posts, err = [], str(e)
        if err:
            print("[%s] %s" % (ch, err))
            fails[ch] = fails.get(ch, 0) + 1
            if fails[ch] == FAIL_ALERT:
                dm_owner("⚠️ @%s چند اجرای پشت‌سرهم قابل خواندن نبود (%s).\nشاید خصوصی شده یا آدرسش عوض شده؛ با /remove حذفش کنید." % (ch, err))
            continue
        if fails.pop(ch, 0) >= FAIL_ALERT:
            dm_owner("✅ @%s دوباره در دسترس است." % ch)

        if ch not in state:
            n = SEND_ON_FIRST_RUN
            state[ch] = posts[-n - 1]["id"] if 0 < n < len(posts) else (
                posts[0]["id"] - 1 if n >= len(posts) else posts[-1]["id"])
            print("[%s] first run, baseline = %d" % (ch, state[ch]))

        new = [p for p in posts if p["id"] > state[ch]][:MAX_PER_RUN]
        print("[%s] %d new" % (ch, len(new)))
        for p in new:
            try:
                if process_post(ch, p, settings, recent, trendset):
                    posted += 1
                state[ch] = p["id"]
            except Exception as e:
                print("  error on %d: %s" % (p["id"], e))
                break
            time.sleep(1.5)

    try:
        n = flush_digest(settings, recent, FORCE_DIGEST or flags["digest"])
        if flags["digest"] and not n:
            dm_owner("صف خلاصه خالی است (فقط در حالت smart پر می‌شود).")
        trend_alert(state)
    except RuntimeError as e:
        print("digest/trend failed:", e)

    if flags["dashboard"] or posted or not os.path.exists(dashboard.OUT) or os.environ.get("REBUILD") == "1":
        analyze.save()  # make sure the dashboard sees this run's numbers
        data = dashboard.build()
        if flags["dashboard"]:
            try:
                api_file("sendDocument", {"chat_id": flags["dashboard"],
                                          "caption": "📡 داشبورد — فایل را در مرورگر باز کنید"},
                         "radar.html", data)
            except RuntimeError as e:
                tg_reply(flags["dashboard"], "ارسال داشبورد ناموفق بود: %s" % e)

    recent.save()
    store.save_settings(settings)
    analyze.save()
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
