#!/usr/bin/env python3
"""Snapshot mentions, engagement, and reuse for Prism research outputs.

Sources: DataCite REST + Event Data (primary), Zenodo REST, GitHub REST.
Writes data/snapshots/<date>.json, appends data/history.csv, rewrites report.md.
"""
import csv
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
TODAY = dt.date.today().isoformat()
DATACITE = "https://api.datacite.org"
S = requests.Session()
S.headers["User-Agent"] = "prism-research-tracking/0.1"

# Event relation types, seen from the side of OUR work.
# "in" = other work is subject and ours is object; "out" = ours is subject.
MENTION_IN = {"cites", "references", "reviews", "discusses", "mentions", "documents"}
MENTION_OUT = {"is-cited-by", "is-referenced-by", "is-reviewed-by", "is-documented-by"}
# Supplement links (IsSupplementTo/IsSupplementedBy) are our own materials, not reuse.
REUSE_IN = {"is-derived-from", "requires", "compiles", "uses"}
REUSE_OUT = {"is-source-of", "is-required-by", "is-compiled-by"}
SKIP = {"has-version", "is-version-of", "is-new-version-of", "is-previous-version-of",
        "is-identical-to", "is-part-of", "has-part"}


def get(url, params=None, headers=None, tries=4):
    for i in range(tries):
        r = S.get(url, params=params, headers=headers, timeout=60)
        if r.status_code < 500 and r.status_code != 429:
            return r
        time.sleep(2 ** i)
    return r


def norm_doi(x):
    x = x.lower().strip()
    for p in ("https://doi.org/", "http://doi.org/", "doi:"):
        if x.startswith(p):
            x = x[len(p):]
    return x


# ---------- DataCite ----------

def datacite_doi(doi):
    r = get(f"{DATACITE}/dois/{doi}")
    if r.status_code != 200:
        return None
    a = r.json()["data"]["attributes"]
    versions = [norm_doi(x["relatedIdentifier"]) for x in a.get("relatedIdentifiers", [])
                if x["relationType"] in ("HasVersion", "IsVersionOf")
                and x["relatedIdentifierType"] == "DOI"]
    return {
        "doi": doi,
        "title": a["titles"][0]["title"] if a.get("titles") else "",
        "url": a.get("url"),
        "type": (a.get("types") or {}).get("resourceTypeGeneral"),
        "citationCount": a.get("citationCount", 0),
        "viewCount": a.get("viewCount", 0),
        "downloadCount": a.get("downloadCount", 0),
        "versions": versions,
        "related": [x["relatedIdentifier"] for x in a.get("relatedIdentifiers", [])],
    }


def datacite_events(doi):
    """All events where the DOI is subject or object."""
    out, url = [], f"{DATACITE}/events"
    for side in ("obj-id", "subj-id"):
        params = {side: f"https://doi.org/{doi}", "page[size]": 1000}
        r = get(url, params=params)
        if r.status_code != 200:
            print(f"  ! events {side} {doi}: HTTP {r.status_code}", file=sys.stderr)
            continue
        for e in r.json().get("data", []):
            a = e["attributes"]
            out.append({"id": e["id"], "rel": a["relation-type-id"], "source": a["source-id"],
                        "subj": a["subj-id"], "obj": a["obj-id"],
                        "date": (a.get("occurred-at") or "")[:10], "side": side})
    return out


def classify(events, own_set):
    """Split events into mentions / reuse, external vs self (Prism-internal)."""
    found = {"mention": {}, "reuse": {}}
    for e in events:
        if e["rel"] in SKIP:
            continue
        if e["side"] == "obj-id":
            other, kind = e["subj"], ("mention" if e["rel"] in MENTION_IN
                                      else "reuse" if e["rel"] in REUSE_IN else None)
            target = e["obj"]
        else:
            other, kind = e["obj"], ("mention" if e["rel"] in MENTION_OUT
                                     else "reuse" if e["rel"] in REUSE_OUT else None)
            target = e["subj"]
        if kind is None:
            continue
        o = norm_doi(other)
        # A citation of a dataset or software DOI counts as reuse, not a mention.
        if kind == "mention" and "zenodo" in norm_doi(target):
            kind = "reuse"
        key = (o, kind)
        found[kind][key] = {"work": o, "rel": e["rel"], "source": e["source"],
                            "target": norm_doi(target), "date": e["date"],
                            "self": o in own_set}
    return {k: list(v.values()) for k, v in found.items()}


# ---------- Zenodo ----------

def zenodo(concept_doi):
    recid = concept_doi.split("zenodo.")[-1]
    r = get(f"https://zenodo.org/api/records/{recid}", headers={"Accept": "application/json"})
    if r.status_code != 200:
        return {"concept_doi": concept_doi, "error": r.status_code}
    d = r.json()
    s = d.get("stats", {})
    return {"concept_doi": concept_doi, "latest_doi": d.get("doi"),
            "title": d["metadata"]["title"], "type": d["metadata"].get("resource_type", {}).get("type"),
            "views": s.get("views", 0), "unique_views": s.get("unique_views", 0),
            "downloads": s.get("downloads", 0), "unique_downloads": s.get("unique_downloads", 0)}


# ---------- GitHub ----------

def gh_headers():
    tok = os.environ.get("GITHUB_TOKEN")
    if not tok:
        try:
            tok = subprocess.run(["gh", "auth", "token"], capture_output=True,
                                 text=True, check=True).stdout.strip()
        except Exception:
            tok = None
    h = {"Accept": "application/vnd.github+json"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def github(repo, h):
    base = f"https://api.github.com/repos/{repo}"
    r = get(base, headers=h)
    if r.status_code != 200:
        return {"repo": repo, "error": r.status_code}
    d = r.json()
    out = {"repo": repo, "stars": d["stargazers_count"], "forks": d["forks_count"],
           "watchers": d["subscribers_count"], "open_issues": d["open_issues_count"]}
    rel = get(f"{base}/releases", params={"per_page": 100}, headers=h)
    out["release_downloads"] = sum(a["download_count"] for x in rel.json() for a in x["assets"]) \
        if rel.status_code == 200 else None
    # Traffic needs push access and only covers the last 14 days.
    for kind in ("views", "clones"):
        t = get(f"{base}/traffic/{kind}", headers=h)
        if t.status_code == 200:
            j = t.json()
            out[f"traffic_{kind}_14d"] = j["count"]
            out[f"traffic_{kind}_unique_14d"] = j["uniques"]
            out[f"traffic_{kind}_daily"] = {x["timestamp"][:10]: x["count"] for x in j[kind]}
        else:
            out[f"traffic_{kind}_14d"] = None
    return out


# ---------- main ----------

def total(items, key):
    vals = [i.get(key) for i in items if isinstance(i.get(key), int)]
    return sum(vals) if vals else None


def main():
    cfg = yaml.safe_load((ROOT / "works.yml").read_text())
    h = gh_headers()

    # First pass: resolve every DOI we own, so self-citations can be spotted.
    meta = {}
    for w in cfg["works"]:
        m = datacite_doi(w["doi"])
        if not m:
            sys.exit(f"DataCite lookup failed for {w['doi']}")
        meta[w["id"]] = m
    own_set = set()
    for w in cfg["works"]:
        own_set |= {norm_doi(w["doi"]), *meta[w["id"]]["versions"]}
        own_set |= {norm_doi(z) for z in w.get("zenodo", [])}

    snap = {"date": TODAY, "works": []}
    for w in cfg["works"]:
        print(f"- {w['id']}")
        m = meta[w["id"]]
        zen = [zenodo(z) for z in w.get("zenodo", [])]
        for z in zen:
            if z.get("latest_doi"):
                own_set.add(norm_doi(z["latest_doi"]))
        dois = [norm_doi(w["doi"]), *m["versions"]] + \
               [norm_doi(z["concept_doi"]) for z in zen] + \
               [norm_doi(z["latest_doi"]) for z in zen if z.get("latest_doi")]
        events = [e for d in dict.fromkeys(dois) for e in datacite_events(d)]
        ev = classify(events, own_set)
        gh = [github(r, h) for r in w.get("github", [])]

        related = " ".join(m["related"]).lower()
        def linked(z):
            ids = {z["concept_doi"].split("zenodo.")[-1], (z.get("latest_doi") or "x.").split("zenodo.")[-1]}
            return any(i in related for i in ids)
        gaps = [r for r in w.get("github", [])
                if not re.search(rf"github\.com/[^/\s]+/{re.escape(r.split('/')[1].lower())}(\s|/|$)", related)] + \
               [z["concept_doi"] for z in zen if not linked(z)]

        ext_m = [x for x in ev["mention"] if not x["self"]]
        ext_r = [x for x in ev["reuse"] if not x["self"]]
        snap["works"].append({
            "id": w["id"], "doi": w["doi"], "title": m["title"], "url": m["url"],
            "versions": m["versions"],
            "mentions": {
                "external_citations": len(ext_m),
                "self_citations": len(ev["mention"]) - len(ext_m),
                "datacite_citationCount": m["citationCount"],
                "items": ev["mention"],
            },
            "engagement": {
                "datacite_views": m["viewCount"],
                "zenodo_unique_views": total(zen, "unique_views"),
                "github_stars": total(gh, "stars"),
                "github_watchers": total(gh, "watchers"),
                "github_views_14d": total(gh, "traffic_views_14d"),
            },
            "reuse": {
                "external_data_software_citations": len(ext_r),
                "datacite_downloads": m["downloadCount"],
                "zenodo_unique_downloads": total(zen, "unique_downloads"),
                "github_forks": total(gh, "forks"),
                "github_clones_14d": total(gh, "traffic_clones_14d"),
                "github_release_downloads": total(gh, "release_downloads"),
                "items": ev["reuse"],
            },
            "zenodo": zen, "github": gh,
            "metadata_gaps": gaps,
        })

    out = ROOT / "data" / "snapshots"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{TODAY}.json").write_text(json.dumps(snap, indent=2))
    write_history(snap)
    write_report(snap)
    print(f"Wrote data/snapshots/{TODAY}.json, data/history.csv, report.md")


def write_history(snap):
    path = ROOT / "data" / "history.csv"
    rows = []
    if path.exists():
        rows = [r for r in csv.DictReader(path.open()) if r["date"] != snap["date"]]
    for w in snap["works"]:
        for cat in ("mentions", "engagement", "reuse"):
            for k, v in w[cat].items():
                if k != "items":
                    rows.append({"date": snap["date"], "work": w["id"], "category": cat,
                                 "metric": k, "value": "" if v is None else v})
    with path.open("w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=["date", "work", "category", "metric", "value"])
        wr.writeheader()
        wr.writerows(rows)


def fmt(v):
    return "n/a" if v is None else str(v)


def write_report(snap):
    L = [f"# Prism research output report", "", f"Snapshot: {snap['date']}", "",
         "| Work | Ext. citations | Self citations | Zenodo unique views | GitHub stars | "
         "Zenodo unique downloads | GitHub forks | GitHub clones (14d) |",
         "|---|---|---|---|---|---|---|---|"]
    for w in snap["works"]:
        m, e, r = w["mentions"], w["engagement"], w["reuse"]
        L.append(f"| [{w['id']}](https://doi.org/{w['doi']}) | {m['external_citations']} | "
                 f"{m['self_citations']} | {fmt(e['zenodo_unique_views'])} | {fmt(e['github_stars'])} | "
                 f"{fmt(r['zenodo_unique_downloads'])} | {fmt(r['github_forks'])} | "
                 f"{fmt(r['github_clones_14d'])} |")
    for w in snap["works"]:
        L += ["", f"## {w['title']}", "", f"- DOI: https://doi.org/{w['doi']}"]
        for cat in ("mentions", "engagement", "reuse"):
            L.append(f"- **{cat.capitalize()}**")
            for k, v in w[cat].items():
                if k != "items":
                    L.append(f"  - {k}: {fmt(v)}")
            for it in w[cat].get("items", []):
                tag = "self" if it["self"] else "EXTERNAL"
                link = it["work"] if it["work"].startswith("http") else f"https://doi.org/{it['work']}"
                L.append(f"  - [{tag}] [{it['work']}]({link}) {it['rel']} {it['target']} ({it['source']}, {it['date']})")
        if w["github"]:
            L.append("- **GitHub repos**")
            for g in w["github"]:
                L.append(f"  - {g['repo']}: stars {fmt(g.get('stars'))}, forks {fmt(g.get('forks'))}, "
                         f"views 14d {fmt(g.get('traffic_views_14d'))}, clones 14d {fmt(g.get('traffic_clones_14d'))}")
        if w["zenodo"]:
            L.append("- **Zenodo records**")
            for z in w["zenodo"]:
                L.append(f"  - {z.get('title', z['concept_doi'])}: unique views {fmt(z.get('unique_views'))}, "
                         f"unique downloads {fmt(z.get('unique_downloads'))}")
        if w["metadata_gaps"]:
            L.append("- **Metadata gaps** (tracked here but not in the DOI's DataCite related identifiers)")
            L += [f"  - {g}" for g in w["metadata_gaps"]]
    (ROOT / "report.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
