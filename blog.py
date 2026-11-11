#!/usr/bin/env python3
"""Weekly blog snapshot: views and referring sites per post, from Umami.

Needs UMAMI_API_KEY. Writes data/blog/<date>.json.
A referrer is "new" if it has never sent visitors to that post before.
The first run seeds that history from the start of the site's analytics.
"""
import datetime as dt
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs

import requests
import yaml

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data" / "blog"
API = "https://api.umami.is/v1"
DAY_MS = 86_400_000

SEARCH = {"google", "bing", "duckduckgo", "yahoo", "ecosia", "baidu", "yandex",
          "search.brave.com", "kagi.com", "startpage.com", "perplexity.ai", "chatgpt.com"}
ALIASES = {"com.linkedin.android": "linkedin.com", "lnkd.in": "linkedin.com",
           "t.co": "x.com", "twitter.com": "x.com", "com.twitter.android": "x.com",
           "go.bsky.app": "bsky.app", "m.facebook.com": "facebook.com",
           "l.facebook.com": "facebook.com", "out.reddit.com": "reddit.com",
           "old.reddit.com": "reddit.com", "com.slack": "slack.com"}


def umami(path, key, **params):
    for i in range(4):
        r = requests.get(f"{API}{path}", params=params, timeout=60,
                         headers={"x-umami-api-key": key, "Accept": "application/json"})
        if r.status_code == 200:
            return r.json()
        if r.status_code not in (429, 500, 502, 503, 504):
            sys.exit(f"Umami {path}: HTTP {r.status_code}")
        time.sleep(2 ** i)
    sys.exit(f"Umami {path}: gave up")


def events(key, site_id, start, end):
    """All pageview events in [start, end), paginated."""
    out, page = [], 1
    while True:
        d = umami(f"/websites/{site_id}/events", key, startAt=start, endAt=end,
                  page=page, pageSize=1000)
        rows = d.get("data", [])
        out += [r for r in rows if r.get("eventType") == 1]
        if page * 1000 >= d.get("count", 0) or not rows:
            return out
        page += 1


def source(e, own_host):
    """Normalized referring source, or None for direct/internal traffic."""
    q = parse_qs(e.get("urlQuery") or "")
    if q.get("utm_source"):
        return f"utm:{q['utm_source'][0]}"
    dom = (e.get("referrerDomain") or "").lower().removeprefix("www.")
    if not dom or dom == own_host:
        return None
    dom = ALIASES.get(dom, dom)
    if any(s in dom for s in SEARCH):
        return "search"
    return dom


def feed_posts(feed_url, site, prefix):
    root = ET.fromstring(requests.get(feed_url, timeout=60).content)
    posts = {}
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        if link.startswith(site + prefix):
            posts[link[len(site):].rstrip("/")] = it.findtext("title") or link
    return posts


def aggregate(evts, prefix, own_host):
    posts = {}
    for e in evts:
        path = (e.get("urlPath") or "").rstrip("/")
        if not path.startswith(prefix):
            continue
        p = posts.setdefault(path, {"title": e.get("pageTitle"), "views": 0,
                                    "sessions": set(), "referrers": {}})
        p["views"] += 1
        p["sessions"].add(e.get("sessionId"))
        src = source(e, own_host)
        if src:
            r = p["referrers"].setdefault(src, {"count": 0, "urls": set()})
            r["count"] += 1
            rp = e.get("referrerPath") or "/"
            if rp != "/" and not src.startswith(("utm:", "search")):
                r["urls"].add(f"https://{e['referrerDomain']}{rp}")
    return posts


def main():
    key = os.environ.get("UMAMI_API_KEY")
    if not key:
        sys.exit("UMAMI_API_KEY not set; skipping blog snapshot")
    cfg = yaml.safe_load((ROOT / "works.yml").read_text())["blog"]
    site, prefix, sid = cfg["site"].rstrip("/"), cfg["path_prefix"], cfg["umami_website_id"]
    own_host = site.split("//")[1].removeprefix("www.")

    end = int(time.time() * 1000)
    start = end - 7 * DAY_MS
    today = dt.date.today().isoformat()

    prev = sorted(p for p in OUT.glob("*.json") if p.stem < today) if OUT.exists() else []
    if prev:
        known = json.loads(prev[-1].read_text())["known_referrers"]
        prev_views = {k: v["views"] for k, v in json.loads(prev[-1].read_text())["posts"].items()}
    else:  # first run: seed referrer history from when analytics started
        created = umami(f"/websites/{sid}", key)["createdAt"]
        seed_start = int(dt.datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp() * 1000)
        print(f"Seeding referrer history from {created[:10]}")
        seed = aggregate(events(key, sid, seed_start, start), prefix, own_host)
        known = {k: sorted(v["referrers"]) for k, v in seed.items()}
        prev_views = {}

    week = aggregate(events(key, sid, start, end), prefix, own_host)
    titles = feed_posts(cfg["feed"], site, prefix)
    stats = umami(f"/websites/{sid}/stats", key, startAt=start, endAt=end)

    posts = {}
    for path in sorted(set(titles) | set(week)):
        w = week.get(path, {"views": 0, "sessions": set(), "referrers": {}, "title": None})
        refs = {s: {"count": r["count"], "urls": sorted(r["urls"])}
                for s, r in sorted(w["referrers"].items(), key=lambda kv: -kv[1]["count"])}
        new = [s for s in refs if s not in known.get(path, []) and s != "search"]
        known[path] = sorted(set(known.get(path, [])) | set(refs))
        posts[path] = {"title": titles.get(path) or w["title"] or path, "url": site + path,
                       "views": w["views"], "visitors": len(w["sessions"]),
                       "views_prev_week": prev_views.get(path),
                       "referrers": refs, "new_referrers": new}

    OUT.mkdir(parents=True, exist_ok=True)
    snap = {"date": today, "window_days": 7,
            "site": {"pageviews": stats["pageviews"], "visitors": stats["visitors"]},
            "posts": posts, "known_referrers": known}
    (OUT / f"{today}.json").write_text(json.dumps(snap, indent=2))
    n_new = sum(len(p["new_referrers"]) for p in posts.values())
    print(f"Wrote data/blog/{today}.json: {len(posts)} posts, {n_new} new referrers")


if __name__ == "__main__":
    main()
