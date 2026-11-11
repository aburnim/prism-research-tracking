#!/usr/bin/env python3
"""Weekly digest: what changed since the snapshot about 7 days ago.

Reads data/snapshots/*.json, writes data/digests/<date>.md, prints the path.
Usage: python digest.py [--days 7]
"""
import argparse
import html
import re
import datetime as dt
import json
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
SNAPS = ROOT / "data" / "snapshots"

METRICS = [  # (label, section, key)
    ("Zenodo unique views", "engagement", "zenodo_unique_views"),
    ("Zenodo unique downloads", "reuse", "zenodo_unique_downloads"),
    ("GitHub stars", "engagement", "github_stars"),
    ("GitHub forks", "reuse", "github_forks"),
    ("GitHub release downloads", "reuse", "github_release_downloads"),
]


def load(p):
    return {w["id"]: w for w in json.loads(p.read_text())["works"]}


def pick_baseline(today, days):
    """Most recent snapshot at least `days - 1` days older than today."""
    cutoff = today - dt.timedelta(days=days - 1)
    older = [p for p in sorted(SNAPS.glob("*.json")) if dt.date.fromisoformat(p.stem) <= cutoff]
    return older[-1] if older else None


def items(w):
    return {(i["work"], i["rel"], i["target"]): i
            for sec in ("mentions", "reuse") for i in w[sec]["items"]}


def traffic_7d(w, kind, start):
    """Sum GitHub daily traffic since `start` (GitHub keeps 14 days)."""
    vals = [n for g in w["github"] for d, n in (g.get(f"traffic_{kind}_daily") or {}).items()
            if d >= start.isoformat()]
    return sum(vals) if any(g.get(f"traffic_{kind}_daily") is not None for g in w["github"]) else None


def cite_link(x):
    """Markdown link for a citing work, titled via DOI content negotiation."""
    if x.startswith("http"):
        return f"[{x}]({x})"
    url = f"https://doi.org/{x}"
    try:
        j = requests.get(url, timeout=30,
                         headers={"Accept": "application/vnd.citationstyles.csl+json"}).json()
        title = j.get("title")
        title = (title[0] if title else None) if isinstance(title, list) else title
        venue = j.get("container-title") or j.get("publisher")
        venue = (venue[0] if venue else None) if isinstance(venue, list) else venue
        label = f"{title} ({venue})" if title and venue else title or x
    except Exception:
        label = x
    return f"[{label}]({url})"


def find_link(src, post_url):
    """Best link for a referring source: exact page, or a search that finds the post."""
    from urllib.parse import quote
    bare = post_url.split("//", 1)[1]
    return {
        "linkedin.com": f"https://www.linkedin.com/search/results/content/?keywords={quote(post_url)}",
        "x.com": f"https://x.com/search?q={quote('url:' + bare)}&f=live",
        "bsky.app": f"https://bsky.app/search?q={quote(bare)}",
        "reddit.com": f"https://www.reddit.com/search/?q={quote('url:' + bare)}",
        "news.ycombinator.com": f"https://hn.algolia.com/?query={quote(bare)}",
    }.get(src, None if src.startswith(("utm:", "search")) or "." not in src else f"https://{src}")


def mentions_section(m, b):
    """Pages that link to Prism posts, one line per page."""
    site = next(iter(b["posts"].values()))["url"].split("/research/")[0] if b["posts"] else ""
    cache = {}

    def title(post):
        t = b["posts"].get(post, {}).get("title")
        if t and t != post:
            return t
        if post not in cache:  # older post not in the feed: read its page title
            try:
                html_ = requests.get(site + post, timeout=20, headers={"User-Agent": "Mozilla/5.0"}).text
                mt = re.search(r'<meta property="og:title" content="([^"]+)"', html_)
                cache[post] = html.unescape(mt[1]) if mt else post
            except requests.RequestException:
                cache[post] = post
        return cache[post]

    def group(items):
        pages = {}
        for x in items:
            key = x.get("page") or x["url"]  # the live page if known, else the source file
            g = pages.setdefault(key, {"where": x["where"], "source": x["source"], "files": set(), "posts": []})
            if x.get("page") and x["url"] != key:
                g["files"].add(x["url"])
            if x["post"] not in g["posts"]:
                g["posts"].append(x["post"])
        return pages

    def lines(pages):
        out = []
        for url, g in sorted(pages.items(), key=lambda kv: -len(kv[1]["posts"])):
            src = "".join(f" ([source]({f}))" for f in sorted(g["files"]))
            what = (f"{len(g['posts'])} posts" if len(g["posts"]) > 5 else
                    ", ".join(f"[{title(p)}]({site}{p})" if p != "?" else "a Prism post" for p in g["posts"]))
            label = g["where"] if url.startswith("https://github.com/") else url.split("//", 1)[1].rstrip("/")
            out.append(f"- [{label}]({url}){src} ({g['source']}): links {what}")
        return out

    this_week = [x for x in m["mentions"] if x["first_seen"] == m["date"]]
    new = group([x for x in this_week if x.get("kind") == "new"])
    first = group([x for x in this_week if x.get("kind") != "new"])
    total = len({x.get("page") or x["url"] for x in m["mentions"]})
    L = ["New pages linking to Prism posts"]
    L += lines(new) or [f"- None this week ({total} known in total)."]
    if first:
        L += ["", f"Already linking, found on a first scan ({len(first)} pages)"] + lines(first)
    failed = sorted({"GitHub code", "GitHub issues", "Hacker News", "Wikipedia", "Referring sites"}
                    - set(m.get("sources_ok", [])))
    if failed:
        L.append(f"- Not checked this week (source unavailable): {', '.join(failed)}")
    return L + [""]


def blog_section(today):
    path = ROOT / "data" / "blog" / f"{today}.json"
    if not path.exists():
        return []
    b = json.loads(path.read_text())
    mpath = ROOT / "data" / "mentions" / f"{today}.json"
    m = json.loads(mpath.read_text()) if mpath.exists() else None
    located = {(x["post"], x["where"]): x["url"] for x in (m or {}).get("mentions", [])
               if x["source"] == "Referring site"}
    L = ["BLOG POSTS (prismscience.org/research)",
         f"Whole site, last 7 days: {b['site']['pageviews']} page views, {b['site']['visitors']} visitors", ""]
    if m:
        L += mentions_section(m, b)
    L.append("New referring sites (first time this site sent visitors to the post)")
    new = [(p, s) for p in b["posts"].values() for s in p["new_referrers"]]
    if not new:
        L.append("- None this week.")
    for p, s in new:
        r = p["referrers"][s]
        links = [f"[{u}]({u})" for u in r["urls"]]
        post_path = "/" + p["url"].split("/", 3)[3]
        if not links and (post_path, s) in located:
            links = [f"[linking page]({located[(post_path, s)]})"]
        if not links and (fl := find_link(s, p["url"])):
            links = [f"[{s if fl == f'https://{s}' else 'find the post'}]({fl})"]
        L.append(f"- [{p['title']}]({p['url']}): **{s}**, {r['count']} visit{'s' if r['count'] != 1 else ''}"
                 + (f" ({', '.join(links)})" if links else ""))
    L += ["", "Most-read posts this week"]
    top = sorted((p for p in b["posts"].values() if p["views"]), key=lambda p: -p["views"])[:10]
    for p in top:
        ch = "" if p["views_prev_week"] is None else f", {p['views'] - p['views_prev_week']:+d} vs last week"
        src = ", ".join(f"{s} {r['count']}" for s, r in list(p["referrers"].items())[:4])
        L.append(f"- [{p['title']}]({p['url']}): {p['views']} views, {p['visitors']} visitors{ch}"
                 + (f". From: {src}" if src else ""))
    return L + [""]


def delta(new, old):
    if new is None:
        return "n/a"
    if old is None:
        return f"{new}"
    d = new - old
    return f"{new} ({'+' if d >= 0 else ''}{d})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()

    latest = sorted(SNAPS.glob("*.json"))[-1]
    today = dt.date.fromisoformat(latest.stem)
    base = pick_baseline(today, args.days)
    cur, prev = load(latest), (load(base) if base else {})
    start = today - dt.timedelta(days=args.days)

    L = [f"Prism research output: weekly digest", "",
         f"Week ending {today}" + (f" (compared with {base.stem})" if base else
                                   " (first report, no earlier snapshot to compare)"), ""]

    new_cites = []
    for wid, w in cur.items():
        old = items(prev[wid]) if wid in prev else {}
        for k, i in items(w).items():
            if k not in old and base:
                new_cites.append((wid, i))
    L.append("NEW CITATIONS AND REUSE LINKS")
    if not base:
        L.append("- Baseline week. New citations will be listed from next week.")
    elif not new_cites:
        L.append("- None this week.")
    # One line per citing paper and Prism work (version DOIs of a paper share a title).
    seen = {}
    for wid, i in new_cites:
        link = cite_link(i["work"])
        seen.setdefault((link.split("](")[0], wid), (i["self"], link, i["rel"]))
    for (_, wid), (is_self, link, rel) in sorted(seen.items(), key=lambda kv: kv[1][0]):
        tag = "self" if is_self else "EXTERNAL"
        L.append(f"- **{tag}**: {link}, {rel} {wid}")
    L.append("")

    for wid, w in cur.items():
        p = prev.get(wid)
        ext = w["mentions"]["external_citations"]
        L += [f"{w['title']}", f"https://doi.org/{w['doi']}",
              f"- External citations: {delta(ext, p and p['mentions']['external_citations'])}"]
        for label, sec, key in METRICS:
            L.append(f"- {label}: {delta(w[sec][key], p and p[sec].get(key))}")
        for kind in ("views", "clones"):
            v = traffic_7d(w, kind, start)
            if v is not None:
                L.append(f"- GitHub {kind}, last {args.days} days: {v}")
        L.append("")

    L += blog_section(today)
    L.append("Totals are cumulative; the number in brackets is the change this week. "
             "GitHub views and clones only cover repos Prism can administer.")
    out = ROOT / "data" / "digests"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{today}.md"
    path.write_text("\n".join(L) + "\n")
    print(path)


if __name__ == "__main__":
    main()
