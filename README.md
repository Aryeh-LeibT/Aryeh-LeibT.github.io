# Aryeh Leib Thorne Toren

Personal site on GitHub Pages: https://aryehleibtoren.com/

- Home, About, Contact, Subscribe, Support the writing
- Writing: `/writing/` is the essay hub (featured essays, with older pieces in `/writing/archive.html`)
- Elections 2026 (`/elections-2026/`) and Torah: The Parsha and the Jewish Year (`/torah/`)

## What GitHub Pages publishes

GitHub Pages builds this site with Jekyll from `main`. Folders whose names start with `_` (`_docs/`, `_held/`) or `.` (`.github/`) are not published. `_config.yml` also keeps these off the live site:

- `scripts/`, including the test fixtures under `scripts/fixtures/`
- `README.md`
- election data that no page, `js/` file, or `sw.js` reads: `data/elections/yomtov.json`, `data/elections/input/`, and the `meta.json` and `polls.json` files under `data/elections/`

The election pages still load the data they use: `results.json` and `seats.json` for each race, plus `brazil-2026-map.json` and `us-2026-map.json`. `_config.yml` itself is not published.

## The course checklist's "content page"

The course notes list `About.html` and then `content.html`, each with links.
On this site:

- `about.html` / `/about/` is the About page.
- `content.html` is the content page: one list linking every section of the
  site (Writing, Elections 2026, Torah, About, Contact, Subscribe, Support,
  Course), with one line on each. It is linked from the footer of every page
  ("Site contents"), not from the top menu, so the menu stays at 8 links.
- `/writing/` is the essay hub, where the essays themselves are listed.

## How to check links

Before you push a change, run this from the top folder of the repo:

```
python3 scripts/check-links.py
```

It reads every page the site serves (it skips `_held/` and folders that start
with `_` or `.`), follows every internal link and image, and tells you which
ones point to a file that does not exist. "No broken internal links." means
all is well. If it finds broken links it lists each page, line number and
link, and exits with an error, so a GitHub Action can stop a bad merge (the Action file
is not in the repo yet; it needs to be added by someone with workflow permission).
Outside links (https://...) are not checked.

To see the site on your own computer first:

```
python3 -m http.server 8000
```

then open http://localhost:8000/ in a browser. Press Ctrl+C to stop it.

## Sitemap and Hebrew pages

Hebrew pages live under `/he/` and mirror the English layout (`/he/about/`,
`/he/torah/`, ...). Each English/Hebrew pair links to the other at the top of
the page and carries `hreflang` links in its `<head>`.

After adding or removing a page or printable PDF, rebuild the sitemap from the top folder:

```
python3 scripts/build-sitemap.py
```

The generator keeps existing sitemap URLs, adds new indexable pages and newly added printables PDFs, and leaves out noindex pages, redirect stubs, `404.html`, and folders that start with `_`. An existing lastmod stays when that page or PDF has not changed since that date. The site header and menu, the footer, and the visitor-counter script are ignored, so a site-wide menu or footer edit does not refresh every date. In-page navigation, such as Keep reading links, still counts as a page change. If the file has changed since the stored date, lastmod becomes the date of that change, or today's date when the change is not committed yet. A stored date is kept when it is earlier than the file's first commit and the file has not changed since it was added.

## Live checks after a merge

After a merge is live, run the post-merge checks from the top folder:

```
python3 scripts/check-live.py --pr 233 --json /tmp/check-live.json
```

`--commit SHA` and `--urls` are also accepted. For `--pr` and `--commit`, deploy waiting is on by default (300 seconds); pass `--no-wait-deploy` to skip it. The script prints a summary and exits 1 if any check fails. The default share image `/images/og/default.png` and the shared author image `/images/aryeh.jpg` are reported as info, labelled as accepted by Aryeh's share-image decision. A meta description over 160 characters fails. Poll sentences are fail-safe: poll wording, including named pollsters, plus a number in the previous sentence, the same sentence, or the next sentence is a failure unless the window is listed in `scripts/check-live-poll-allowlist.json`. The allowlist hash covers that window with digits removed. `scripts/check-live-poll-allowlist.proposed.json` is a review list only and is not loaded. Adding an allowlist entry needs a reviewed pull request and Aryeh's yes. `python3 scripts/check-live.py --check-allowlist` checks every active entry against the live site. Allowlist hashes strip digits, so a reviewed false positive still matches if only a date or count changes. Baseline hashes keep digits, so a changed figure in a known poll window fails. An optional `scripts/check-live-poll-baseline.json` can mark reviewed poll windows as info, labelled `baseline poll window (reviewed, not approved)`. That path is gitignored so it cannot be committed by accident. Filling the baseline happens in its own held pull request, reviewed sentence by sentence, and needs Aryeh's yes; that pull request must force-add the file with `git add -f`. `python3 scripts/check-live.py --pr 234 --write-baseline-candidates /tmp/poll-baseline-candidates.json` writes candidate windows for that review and never writes the baseline file. If `--poll-baseline` names a missing file, the run fails. CI runs only the offline self-test (`python3 scripts/check-live.py --self-test`) and never contacts the live site.
