#!/usr/bin/env python3
"""Find pages that link to Prism blog posts, with the exact link to each.

Sources:
  - GitHub code search (READMEs, lab websites, notebooks)
  - GitHub issues, PRs, and discussions
  - Hacker News stories and comments
  - Wikipedia external links
  - Referring sites from Umami: the site's sitemap is scanned for the page
    that links to the post (run blog.py first)

Writes data/mentions/<date>.json. A mention is "new" the first week it is found.
"""
import base64
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data" / "mentions"
TODAY = dt.date.today().isoformat()
UA = {"User-Agent": "Mozilla/5.0 (compatible; prism-research-tracking/0.1)"}
SOCIAL = {"linkedin.com", "x.com", "bsky.app", "facebook.com", "reddit.com", "slack.com",
          "news.ycombinator.com", "mastodon.social", "threads.net", "instagram.com",
          "youtube.com", "astera.org"}  # astera.org: parent org, not worth crawling


def slugs_in(text, host, prefix):
    pat = re.escape(host + prefix) + r"([a-z0-9][a-z0-9-]*)"
    return sorted({prefix + s for s in re.findall(pat, text or "", re.I)})


# ---------- GitHub ----------

def gh_headers():
    tok = os.environ.get("GITHUB_TOKEN")
    if not tok:
        try:
            tok = subprocess.run(["gh", "auth", "token"], capture_output=True,
                                 text=True, check=True).stdout.strip()
        except Exception:
            tok = None
    h = {"Accept": "application/vnd.github+json", **UA}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def gh_search(kind, q, h):
    """Search results; raises if GitHub keeps refusing, so the source counts as failed."""
    items = []
    for page in range(1, 11):
        for attempt in range(4):
            r = requests.get(f"https://api.github.com/search/{kind}", headers=h, timeout=60,
                             params={"q": q, "per_page": 100, "page": page})
            limited = r.status_code == 429 or (r.status_code == 403 and "rate limit" in r.text.lower())
            if not limited:
                break
            wait = int(r.headers.get("Retry-After") or 0) or 30 * (attempt + 1)
            print(f"  GitHub {kind} search rate-limited, waiting {wait}s", file=sys.stderr)
            time.sleep(wait)
        if r.status_code != 200:
            raise RuntimeError(f"GitHub {kind} search: HTTP {r.status_code}")
        batch = r.json().get("items", [])
        items += batch
        if len(batch) < 100:
            break
        time.sleep(7)  # code search allows 10 requests per minute
    return items


_homepages = {}


def live_page(repo, path, host, posts, h):
    """For GitHub Pages repos, the published page for a source file, if it links a post."""
    name = repo["full_name"]
    if not name.lower().endswith(".github.io"):
        return None
    if name not in _homepages:
        r = requests.get(f"https://api.github.com/repos/{name}", headers=h, timeout=60)
        _homepages[name] = ((r.json().get("homepage") if r.status_code == 200 else None)
                            or f"https://{name.split('/')[1]}").rstrip("/")
    site = _homepages[name]
    if not site.startswith("http"):
        site = "https://" + site
    m = re.match(r"_posts/(\d{4})-(\d{2})-(\d{2})-(.+)\.(md|markdown|html)$", path)
    if m:
        cand = f"{site}/{m[1]}/{m[2]}/{m[3]}/{m[4]}/"
    elif path.startswith("_"):
        return None  # data, layouts, includes: not a page
    else:
        cand = f"{site}/" + re.sub(r"(index)?\.(md|markdown|html|qmd|ipynb)$", "", path)
    try:
        r = requests.get(cand, headers=UA, timeout=20)
    except requests.RequestException:
        return None
    return r.url if r.status_code == 200 and any(host + p in r.text for p in posts) else None


def github_code(host, prefix, self_owners, h):
    out = []
    for it in gh_search("code", f'"{host}{prefix}"', h):
        repo = it["repository"]
        if repo["owner"]["login"].lower() in self_owners:
            continue
        r = requests.get(it["url"], headers=h, timeout=60)
        text = base64.b64decode(r.json().get("content", "")).decode("utf-8", "replace") \
            if r.status_code == 200 else ""
        posts = slugs_in(text, host, prefix) or ["?"]
        # Commit-free link, so the same file is the same mention every week.
        url = f"https://github.com/{repo['full_name']}/blob/HEAD/{it['path']}"
        page = live_page(repo, it["path"], host, posts, h)
        for post in posts:
            out.append({"post": post, "source": "GitHub", "url": url, "page": page,
                        "where": f"{repo['full_name']}: {it['path']}"})
    return out


def github_issues(host, prefix, self_owners, h):
    out = []
    for it in gh_search("issues", f'"{host}{prefix}"', h):
        owner = it["repository_url"].split("/")[-2]
        if owner.lower() in self_owners:
            continue
        for post in slugs_in(f"{it.get('title')} {it.get('body')}", host, prefix) or ["?"]:
            out.append({"post": post, "source": "GitHub issue", "url": it["html_url"],
                        "where": f"{owner}/{it['repository_url'].split('/')[-1]}: {it['title']}"})
    return out


# ---------- Hacker News, Wikipedia ----------

def hacker_news(host, prefix):
    out = []
    for tag in ("story", "comment"):
        r = requests.get("https://hn.algolia.com/api/v1/search", timeout=60,
                         params={"query": host, "tags": tag, "hitsPerPage": 100})
        r.raise_for_status()
        for hit in r.json().get("hits", []):
            text = f"{hit.get('url')} {hit.get('comment_text')} {hit.get('story_text')}"
            for post in slugs_in(text, host, prefix):
                out.append({"post": post, "source": "Hacker News",
                            "url": f"https://news.ycombinator.com/item?id={hit['objectID']}",
                            "where": hit.get("title") or hit.get("story_title") or "comment"})
    return out


def wikipedia(host, prefix):
    out = []
    for proto in ("https", "http"):
        r = requests.get("https://en.wikipedia.org/w/api.php", headers=UA, timeout=60,
                         params={"action": "query", "list": "exturlusage", "format": "json",
                                 "euquery": host + prefix, "euprotocol": proto, "eulimit": 500})
        r.raise_for_status()
        for x in r.json().get("query", {}).get("exturlusage", []):
            for post in slugs_in(x["url"], host, prefix):
                out.append({"post": post, "source": "Wikipedia", "where": x["title"],
                            "url": "https://en.wikipedia.org/wiki/" + x["title"].replace(" ", "_")})
    return out


# ---------- Locate the linking page on a referring site ----------

def tokens(s):
    return {t for t in re.split(r"[^a-z0-9]+", s.lower()) if len(t) > 2}


def sitemap_urls(domain):
    urls, todo, seen = [], [f"https://{domain}/sitemap.xml", f"https://{domain}/sitemap_index.xml"], set()
    while todo and len(urls) < 5000:
        u = todo.pop()
        if u in seen:
            continue
        seen.add(u)
        try:
            r = requests.get(u, headers=UA, timeout=30)
        except requests.RequestException:
            continue
        if r.status_code != 200:
            continue
        locs = re.findall(r"<loc>\s*([^<]+?)\s*</loc>", r.text)
        if "<sitemapindex" in r.text:
            todo += locs[:20]
        else:
            urls += locs
    return [u for u in urls if not re.search(r"\.(pdf|png|jpe?g|gif|svg|zip|txt|xml|json)$", u, re.I)]


def locate(domain, post, title, host, max_pages=40):
    """Return the page on `domain` that links to the post, or None."""
    want = tokens(title) | tokens(post)
    cands = [f"https://{domain}/"] + sorted(sitemap_urls(domain), key=lambda u: -len(tokens(u) & want))
    for u in list(dict.fromkeys(cands))[:max_pages]:
        try:
            if host + post in requests.get(u, headers=UA, timeout=20).text:
                return u
        except requests.RequestException:
            pass
    return None


def located_referrers(host):
    path = ROOT / "data" / "blog" / f"{TODAY}.json"
    if not path.exists():
        return []
    out = []
    for post, p in json.loads(path.read_text())["posts"].items():
        for src in p["new_referrers"]:
            if src in SOCIAL or src.startswith(("utm:", "search")) or "." not in src:
                continue
            page = locate(src, post, p["title"], host)
            if page:
                out.append({"post": post, "source": "Referring site", "url": page, "where": src})
    return out


# ---------- main ----------

def main():
    cfg = yaml.safe_load((ROOT / "works.yml").read_text())["blog"]
    host = cfg["site"].split("//")[1].rstrip("/")
    prefix = cfg["path_prefix"]
    self_owners = {o.lower() for o in cfg.get("self_owners", [])}
    h = gh_headers()

    found, ok = [], set()
    for name, fn in [("GitHub code", lambda: github_code(host, prefix, self_owners, h)),
                     ("GitHub issues", lambda: github_issues(host, prefix, self_owners, h)),
                     ("Hacker News", lambda: hacker_news(host, prefix)),
                     ("Wikipedia", lambda: wikipedia(host, prefix)),
                     ("Referring sites", lambda: located_referrers(host))]:
        try:
            res = fn()
            ok.add(name)
            for m in res:
                m["scan"] = name
        except Exception as e:  # one failing source should not stop the rest
            print(f"  ! {name}: {e}", file=sys.stderr)
            res = []
        print(f"- {name}: {len(res)}")
        found += res

    prev_files = sorted(p for p in OUT.glob("*.json") if p.stem < TODAY) if OUT.exists() else []
    prev = json.loads(prev_files[-1].read_text()) if prev_files else {"mentions": []}
    # Sources that have completed a scan before. Results from a source's first
    # successful scan are "baseline" (already linking), not new this week.
    seen_sources = set(prev.get("sources_seen", []))
    old = {(m["post"], m["url"]): m for m in prev["mentions"]}

    uniq = {}
    for m in found:
        k = (m["post"], m["url"])
        if k in old:
            m["first_seen"], m["kind"] = old[k]["first_seen"], old[k].get("kind", "baseline")
        else:
            m["first_seen"] = TODAY
            m["kind"] = "new" if m["scan"] in seen_sources else "baseline"
        uniq.setdefault(k, m)
    for k, m in old.items():  # keep earlier mentions even if a search misses them this week
        uniq.setdefault(k, m)

    mentions = sorted(uniq.values(), key=lambda m: (m["post"], m["source"], m["url"]))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{TODAY}.json").write_text(json.dumps(
        {"date": TODAY, "sources_ok": sorted(ok), "sources_seen": sorted(seen_sources | ok),
         "mentions": mentions}, indent=2))
    new = sum(m["first_seen"] == TODAY and m["kind"] == "new" for m in mentions)
    print(f"Wrote data/mentions/{TODAY}.json: {len(mentions)} mentions, {new} new")


if __name__ == "__main__":
    main()
