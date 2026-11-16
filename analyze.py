"""Offline text analysis for forwarded posts (stdlib only, no API needed).

Per message: sentiment (lexicon based), keywords, hashtags, percentages, links.
Over time: counters in stats.json (also per-day keyword counters used for
"trending / burst" detection) shown with /stats and /trends.
Rule-based on purpose: fast and free, but crude (no negation / sarcasm handling).
"""
import datetime
import html
import json
import os
import re
from collections import Counter

STATS_FILE = "stats.json"
ENABLED = os.environ.get("ANALYZE", "1") != "0"
TZ = datetime.timezone(datetime.timedelta(hours=3, minutes=30))  # Tehran


def now():
    return datetime.datetime.now(TZ)


def today():
    return now().date().isoformat()


POS = set("""صعود صعودی رشد سود سودآوری مثبت افزایش افزایشی بهبود موفق موفقیت جهش رکورد خرید
تقویت پیشرفت عالی خوب مناسب فرصت بالا قله ترید
up gain gains bull bullish growth profit rise rises surge record win good great""".split())
NEG = set("""نزول نزولی ریزش ضرر زیان منفی کاهش کاهشی افت بحران ناکام شکست فروش ضعف بد خطر
تحریم سقوط توقف ممنوع کسری بدهی تورم
down loss losses bear bearish fall falls drop crash risk bad weak debt""".split())
STOP = set("""و در به از که این آن با برای را است بود شد شده می های ها یک هم تا یا اما اگر
هر همه بر نیز خود کرد کرده کنند کند بین پس بعد قبل روی زیر وی ما شما او من آنها
the a an of to in on for and or is are was were be by with at as it this that from""".split())

_P2E = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def plain(text):
    """Telegram-HTML / raw text -> normalized plain text (ASCII digits, Persian letters)."""
    t = re.sub(r"<[^>]+>", " ", text or "")
    t = html.unescape(t).translate(_P2E)
    return (t.replace("ي", "ی").replace("ك", "ک").replace("‌", " ")
             .replace("٪", "%").replace("٫", "."))


def tokens(text):
    """Token set used for near-duplicate detection (numbers included)."""
    return {w.lower() for w in re.findall(r"[^\W_]{2,}", plain(text))
            if len(w) >= 3 and w.lower() not in STOP}


def analyze(text):
    t = plain(text)
    words = [w.lower() for w in re.findall(r"[^\W\d_]{2,}", t)]
    pos = sum(w in POS for w in words)
    neg = sum(w in NEG for w in words)
    label = "pos" if pos > neg else "neg" if neg > pos else "neu"
    kws = Counter(w for w in words if len(w) >= 3 and w not in STOP)
    return {
        "sentiment": label,
        "score": pos - neg,
        "keywords": [w for w, _ in kws.most_common(5)],
        "hashtags": list(dict.fromkeys(re.findall(r"#[\w؀-ۿ]+", t)))[:5],
        "percents": re.findall(r"[-+]?\d+(?:[.,]\d+)?\s?%", t)[:4],
        "links": len(re.findall(r"https?://", t)),
        "words": len(words),
    }


ICON = {"pos": "🟢 مثبت", "neg": "🔴 منفی", "neu": "⚪️ خنثی"}


def summary_line(text):
    """One short line (Telegram HTML) appended under each forwarded post."""
    if not ENABLED or not (text or "").strip():
        return ""
    a = analyze(text)
    parts = [ICON[a["sentiment"]]]
    if a["keywords"]:
        parts.append("🔑 " + "، ".join(a["keywords"][:4]))
    if a["percents"]:
        parts.append("📊 " + " ".join(a["percents"]))
    return html.escape(" | ".join(parts), quote=False)


# ---------- accumulated stats ----------
def _load():
    base = {"total": 0, "sentiment": {"pos": 0, "neg": 0, "neu": 0},
            "channels": {}, "keywords": {}, "days": {}, "daykw": {}}
    if os.path.exists(STATS_FILE):
        try:
            with open(STATS_FILE, encoding="utf-8") as f:
                base.update(json.load(f))
        except Exception:
            pass
    return base


STATS = _load()


def record(channel, text):
    if not ENABLED:
        return
    a = analyze(text)
    s = STATS
    s["total"] += 1
    s["sentiment"][a["sentiment"]] += 1
    c = s["channels"].setdefault(channel, {"n": 0, "pos": 0, "neg": 0, "neu": 0})
    c["n"] += 1
    c[a["sentiment"]] += 1
    day = today()
    dk = s["daykw"].setdefault(day, {})
    for w in a["keywords"]:
        s["keywords"][w] = s["keywords"].get(w, 0) + 1
        dk[w] = dk.get(w, 0) + 1
    s["days"][day] = s["days"].get(day, 0) + 1


def save():
    if not ENABLED:
        return
    s = STATS
    s["keywords"] = dict(Counter(s["keywords"]).most_common(300))
    s["days"] = dict(sorted(s["days"].items())[-60:])
    s["daykw"] = {d: dict(Counter(v).most_common(150))
                  for d, v in sorted(s["daykw"].items())[-14:]}
    with open(STATS_FILE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)


def trends(min_count=3, ratio=3.0, top=5):
    """Words whose count today is >= `ratio` x their average of the previous 7 days."""
    dk = STATS.get("daykw", {})
    day = today()
    prev = [d for d in sorted(dk) if d < day][-7:]
    out = []
    for w, n in dk.get(day, {}).items():
        if n < min_count:
            continue
        base = sum(dk[d].get(w, 0) for d in prev) / max(len(prev), 1)
        r = (n + 1) / (base + 1)
        if r >= ratio:
            out.append((w, n, round(r, 1)))
    out.sort(key=lambda x: -(x[1] * x[2]))
    return out[:top]


def top_today(top=5):
    return Counter(STATS.get("daykw", {}).get(today(), {})).most_common(top)


def report():
    s = STATS
    if not s["total"]:
        return "هنوز پیامی تحلیل نشده."
    sent = s["sentiment"]
    lines = ["📈 آمار %d پیام:" % s["total"],
             "🟢 %d  🔴 %d  ⚪️ %d" % (sent["pos"], sent["neg"], sent["neu"]), ""]
    lines.append("کانال‌های پرپست:")
    for ch, c in sorted(s["channels"].items(), key=lambda x: -x[1]["n"])[:5]:
        lines.append("• @%s: %d پیام (🟢%d 🔴%d)" % (ch, c["n"], c["pos"], c["neg"]))
    top = Counter(s["keywords"]).most_common(10)
    if top:
        lines += ["", "پرتکرارترین کلیدواژه‌ها:", "، ".join("%s(%d)" % kv for kv in top)]
    days = list(s["days"].items())[-7:]
    if days:
        lines += ["", "پیام در ۷ روز اخیر:", " ".join("%s:%d" % (d[5:], n) for d, n in days)]
    return "\n".join(lines)
