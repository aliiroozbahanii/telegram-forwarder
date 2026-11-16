"""Git-as-database helpers: settings, archive (jsonl per month), near-duplicate memory, digest queue.

Everything lives in plain JSON files that the workflow commits back to the repo,
so history, diffs and rollbacks come for free.
"""
import datetime
import glob
import json
import os
import time

import analyze

DATA_DIR = "data"
SETTINGS_FILE = "settings.json"
RECENT_FILE = "recent.json"
QUEUE_FILE = "queue.json"

DEFAULT_SETTINGS = {
    "mode": "live",        # live: forward everything now | smart: only important now, rest in digest
    "watch": [],           # phrases that make a post important (🔔)
    "mute": [],            # phrases that silence a post (archived only)
    "digest_hours": 6,     # smart mode: send digest when oldest queued post is this old
    "threshold": 3,        # smart mode: importance score needed to forward instantly
}


def _read(path, default):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def _write(path, obj, indent=None):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent, separators=(",", ":") if indent is None else None)


# ---------- settings ----------
def load_settings():
    s = dict(DEFAULT_SETTINGS)
    s.update(_read(SETTINGS_FILE, {}))
    return s


def save_settings(s):
    _write(SETTINGS_FILE, s, indent=1)


# ---------- time ----------
def iso_utc(value=None):
    """Any ISO timestamp -> 'YYYY-MM-DDTHH:MM:SSZ' (UTC); falls back to now."""
    try:
        d = datetime.datetime.fromisoformat(value)
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
    except Exception:
        d = datetime.datetime.now(datetime.timezone.utc)
    return d.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- archive ----------
def archive(ch, post_id, ts, text, sentiment, keywords, cluster):
    os.makedirs(DATA_DIR, exist_ok=True)
    ts = iso_utc(ts)
    rec = {"ch": ch, "id": post_id, "ts": ts, "text": analyze.plain(text).strip()[:600],
           "s": sentiment, "kw": keywords, "cl": cluster}
    path = os.path.join(DATA_DIR, "posts-%s.jsonl" % ts[:7])
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def _iter_archive(max_files):
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "posts-*.jsonl")), reverse=True)[:max_files]:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        for line in reversed(lines):
            try:
                yield json.loads(line)
            except Exception:
                continue


def recent_posts(limit=500):
    """Newest `limit` archived posts, oldest first."""
    out = []
    for r in _iter_archive(2):
        out.append(r)
        if len(out) >= limit:
            break
    out.sort(key=lambda r: r.get("ts", ""))
    return out


def search(query, limit=5):
    q = analyze.plain(query).strip().lower()
    out = []
    if not q:
        return out
    for r in _iter_archive(3):
        if q in (r.get("text") or "").lower():
            out.append(r)
            if len(out) >= limit:
                break
    return out


# ---------- near-duplicate memory ----------
class Recent:
    """Last ~48h of forwarded/queued posts so the same news from several channels is merged."""
    TTL = 48 * 3600
    MAX = 150

    def __init__(self):
        cutoff = time.time() - self.TTL
        self.items = [c for c in _read(RECENT_FILE, []) if c.get("ts", 0) >= cutoff][-self.MAX:]

    def find(self, toks, threshold=0.55, min_tokens=6):
        if len(toks) < min_tokens:
            return None
        best, best_sim = None, 0.0
        for c in self.items:
            t = set(c.get("t", ()))
            if len(t) < min_tokens:
                continue
            sim = len(toks & t) / len(toks | t)
            if sim >= threshold and sim > best_sim:
                best, best_sim = c, sim
        return best

    def add(self, c):
        self.items.append(c)
        self.items = self.items[-self.MAX:]

    def save(self):
        _write(RECENT_FILE, self.items)


# ---------- digest queue ----------
def load_queue():
    return _read(QUEUE_FILE, [])


def save_queue(q):
    _write(QUEUE_FILE, q)
