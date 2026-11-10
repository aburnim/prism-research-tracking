#!/usr/bin/env python3
"""Weekly digest: what changed since the snapshot about 7 days ago.

Reads data/snapshots/*.json, writes data/digests/<date>.md, prints the path.
Usage: python digest.py [--days 7]
"""
import argparse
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

    L.append("Totals are cumulative; the number in brackets is the change this week. "
             "GitHub views and clones only cover repos Prism can administer.")
    out = ROOT / "data" / "digests"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{today}.md"
    path.write_text("\n".join(L) + "\n")
    print(path)


if __name__ == "__main__":
    main()
