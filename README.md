# Prism research tracking

Tracks **mentions**, **engagement**, and **reuse** of Prism research outputs: each publication DOI plus its GitHub repositories and Zenodo records. Every run saves a dated snapshot, so trends build up over time.

## Tracked works

| Publication | DOI | Linked outputs |
|---|---|---|
| Recovering Conformational Heterogeneity from the PDB at Scale | [10.82153/pff0-ck46](https://doi.org/10.82153/pff0-ck46) | `ExcitedStates/qfit-3.0`, Zenodo 10.5281/zenodo.20801852 |
| Iterating diffuse scattering protocols in parallel (Mac1) | [10.82153/hrpy-t681](https://doi.org/10.82153/hrpy-t681) | 5 GitHub repos, 5 Zenodo records |
| Supplying a user-defined bulk solvent map for refinement | [10.82153/2me0-hd96](https://doi.org/10.82153/2me0-hd96) | `jmholton/phenix_user_solvent` |
| sampleworks: A Modular Platform for Experimentally Guided Biomolecular Ensemble Generation | [10.82153/jkxj-tw08](https://doi.org/10.82153/jkxj-tw08) | `prism-science/sampleworks`, Zenodo 10.5281/zenodo.20584988 |

The registry lives in [`works.yml`](works.yml). Version DOIs (for example `10.82153/hrpy-t681.1`) are discovered automatically from DataCite.

## Usage

```zsh
mamba env create -f environment.yml
mamba activate prism-research-tracking
python track.py
```

Outputs:

- `report.md`: latest summary table and per-work detail
- `data/snapshots/YYYY-MM-DD.json`: full snapshot, including every event
- `data/history.csv`: long-format time series (`date, work, category, metric, value`)

To add a work, append an entry to `works.yml` and rerun.

### Weekly digest

`python digest.py` compares the latest snapshot with the one from about 7 days earlier. It writes `data/digests/YYYY-MM-DD.md` with new citations and the weekly change in views, stars, forks, and downloads.

The workflow in [`.github/workflows/weekly-digest.yml`](.github/workflows/weekly-digest.yml) runs every Monday at 14:00 UTC:

1. Takes a snapshot and commits it to `data/`.
2. Builds the digest.
3. Opens a GitHub issue with the digest. GitHub emails it to the owner, who watches the repo, at their notification address. The issue has no assignee, so there is only one email.

Run it on demand from the **Actions** tab ("Run workflow").

For GitHub traffic and private repos, add a repository secret named `TRACKER_TOKEN`. Use a personal access token with read access to the tracked repos. Without it, the workflow only sees public stars and forks.

GitHub calls use `GITHUB_TOKEN` if set, otherwise `gh auth token`.

## Metrics

| Category | Metric | Source |
|---|---|---|
| Mentions | External citations (other works that cite or reference ours) | DataCite Event Data |
| Mentions | Self citations (Prism works citing each other, including version DOIs) | DataCite Event Data |
| Mentions | Raw `citationCount` | DataCite REST |
| Engagement | Views | DataCite REST |
| Engagement | Unique views (all versions) | Zenodo REST |
| Engagement | Stars, watchers, page views (14 day) | GitHub REST |
| Reuse | External citations of our datasets or software, and derivation links | DataCite Event Data |
| Reuse | Unique downloads (all versions) | Zenodo REST |
| Reuse | Forks, clones (14 day), release downloads | GitHub REST |

### Blog posts

`python blog.py` (needs `UMAMI_API_KEY`) tracks the posts at [prismscience.org/research](https://prismscience.org/research) using the site's Umami analytics. It writes `data/blog/YYYY-MM-DD.json`.

- **Posts**: read from the site's RSS feed, plus any `/research/` page with views.
- **Engagement**: page views and unique visitors per post over the last 7 days.
- **Mentions**: referring sites per post. A site is flagged **new** the first time it sends visitors to that post. The first run backfills referrer history from when analytics started (2026-09-01).
- **Links**: the exact referring page when the browser sends it. For LinkedIn, X, Bluesky, Reddit, and Hacker News, the digest links a search that finds the post linking to you.
- Search engines are grouped as `search`. `utm_source` tags on shared links show up as `utm:<source>`.

`python mentions.py` (run after `blog.py`) finds pages that link to a post, and gives the exact link to each. It writes `data/mentions/YYYY-MM-DD.json`.

| Source | What it finds |
|---|---|
| GitHub code search | READMEs, notebooks, and lab websites hosted on GitHub. For GitHub Pages sites, it links the live page too. |
| GitHub issues and PRs | Discussions that link a post |
| Hacker News | Stories and comments |
| Wikipedia | Articles citing a post as an external link |
| Referring sites | For each new Umami referrer, scans that site's sitemap for the page that links to the post |

A mention is **new** the week it is first found. The first run lists everything found as a baseline. Links from the GitHub owners in `self_owners` (Prism's own accounts) are ignored.

The settings live in the `blog:` block of `works.yml`. Store the key as the `UMAMI_API_KEY` repository secret, and locally in the macOS Keychain:

```zsh
export UMAMI_API_KEY=$(security find-generic-password -s umami-api-key -w)
```

The report also lists **metadata gaps**: outputs tracked here that are missing from the publication's DataCite related identifiers.

## Caveats

- **DataCite views and downloads read 0** because The Stacks does not report usage to DataCite. Zenodo and GitHub supply the engagement numbers instead.
- **DataCite `citationCount` includes self citations.** Use `external_citations` for impact.
- **GitHub traffic** only covers the last 14 days and needs push access. It reads `n/a` for repos outside `prism-science`. Run the tracker at least every 2 weeks to keep a continuous record.
- Zenodo counts follow the [COUNTER](https://www.countermetrics.org/) rules for unique views and downloads.
- Event Data only sees citations that are deposited with DataCite or Crossref. Citations in uncrawled sources (slides, some preprints) will be missed.

## How it was developed

- Inventory built from DataCite metadata for each DOI (`relatedIdentifiers`), checked against the links on each The Stacks publication page.
- Mentions and reuse come from the DataCite Events API, queried for every DOI in a work (publication, version DOIs, Zenodo concept and latest DOIs). Each event is classified from the relation type. Version and supplement links are excluded because they are Prism's own materials.
- Snapshot date of first run: 2026-11-10.
