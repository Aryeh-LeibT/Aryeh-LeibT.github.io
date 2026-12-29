#!/usr/bin/env python3
"""build-sitemap.py: write sitemap.xml for search engines.

Run it from the repo root after adding or removing a page or printable PDF:
    python3 scripts/build-sitemap.py

What it lists:
  - every indexable .html page the site serves, as its public URL
    (folder/index.html -> folder/)
  - printable PDFs under printables/ that are already in sitemap.xml, plus
    PDFs added since sitemap.xml was last committed

It leaves out folders that start with "_" or "." (such as _held/ and _docs/,
which GitHub Pages does not serve), 404.html, offline.html, pages marked
noindex, redirect stubs, and duplicate copies whose canonical URL is a
different page (about.html and contact.html).

English/Hebrew pairs: any page under /he/ whose English twin exists at the
same path (/he/about/ -> /about/), plus the Hebrew essays mapped to an English
essay with a different slug in HE_EN_PAIRS below, gets hreflang links
(en, he, and x-default -> English) on both entries.

lastmod: an existing URL keeps its stored date when the page or PDF has not
changed since that date. The comparison ignores shared chrome (the site
header and its menu, the footer, and the visitor-counter script), so a
site-wide menu or footer edit does not refresh every lastmod. Page content
does count, including the body, title, description, canonical, share tags,
structured data, and in-page navigation such as Keep reading or a booklet
contents list. If the file has changed since the stored date, lastmod becomes
the date of the latest such change, or today's date when that change is not
committed yet. A stored date can be earlier than the file's first commit, for
example a publication date; that date stays when the file has not changed
since it was added. A new URL gets the same change date, or today's date if
the file is not committed yet. Directory URLs such as /writing/ are read from
writing/index.html. Run it on a full clone (a shallow clone gives wrong
dates).

Existing sitemap order is kept; new URLs are appended.
Uses only Python's standard library.
"""
import datetime
import os
import re
import subprocess
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SITE = "https://aryehleibtoren.com"
SITEMAP = os.path.join(ROOT, "sitemap.xml")
EXCLUDE = {"404.html", "offline.html", "about.html", "contact.html"}
NOINDEX = re.compile(
    r'<meta\s+[^>]*name=["\']robots["\'][^>]*content=["\'][^"\']*noindex',
    re.I,
)
NOINDEX_REV = re.compile(
    r'<meta\s+[^>]*content=["\'][^"\']*noindex[^"\']*["\'][^>]*name=["\']robots["\']',
    re.I,
)
REFRESH = re.compile(r'<meta\s+[^>]*http-equiv=["\']refresh["\']', re.I)
CANONICAL = re.compile(
    r'<link\s+[^>]*rel=["\']canonical["\'][^>]*href=["\']([^"\']+)["\']'
    r'|<link\s+[^>]*href=["\']([^"\']+)["\'][^>]*rel=["\']canonical["\']',
    re.I,
)
NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "xhtml": "http://www.w3.org/1999/xhtml",
}
HEADER = re.compile(r"<header\b[^>]*>.*?</header>", re.I | re.S)
# Site menu only. In-page nav, such as Keep reading, has a class and stays.
SITE_NAV = re.compile(r"<nav\s*>.*?</nav>", re.I | re.S)
FOOTER = re.compile(r"<footer\b[^>]*>.*?</footer>", re.I | re.S)
GOATCOUNTER = re.compile(
    r"<script\b[^>]*goatcounter[^>]*>.*?</script>",
    re.I | re.S,
)
WHITESPACE = re.compile(r"\s+")
_HISTORY = {}
_BLOB = {}

# Hebrew essay -> English twin (path form used by urls()). Keep in sync when a pair is added.
HE_EN_PAIRS = {
    "/he/writing/1318-names/": "/writing/1318-names.html",
    "/he/writing/aniyah-soarah/": "/writing/the-storm-tossed-banner.html",
    "/he/writing/ayeka-7-oct-at-three/": "/writing/ayeka-7-oct-at-three.html",
    "/he/writing/kamza-bar-kamza-anvetanut/": "/writing/kamza-bar-kamza-covenantal-leadership.html",
    "/he/writing/korach-chukat-machloket/": "/writing/korach-chukat-covenantal-leadership.html",
    "/he/writing/nachamu-hester-vegilui/": "/writing/calibrated-concealment-nachamu.html",
    "/he/writing/named-for-no-one/": "/writing/named-for-no-one-the-draft-and-the.html",
    "/he/writing/odfim-heskem-odafim/": "/writing/odfim-how-a-surplus-vote-agreement.html",
    "/he/writing/one-more-seat/": "/writing/one-more-seat-if-both-clear.html",
    "/he/writing/right-or-palestine/": "/writing/right-or-palestine-the-arithmetic.html",
    "/he/writing/shalach-et-ami-veyaavduni/": "/writing/exodus-as-political-archetype.html",
    "/he/writing/the-61-that-isnt-there/": "/writing/the-61-that-isnt-there.html",
    "/he/writing/the-gate-at-alumim/": "/writing/the-gate-at-alumim-memory-non-domination.html",
    "/he/writing/the-village-ceiling/": "/writing/the-village-ceiling.html",
    "/he/writing/two-ballots-two-days-apart/": "/writing/two-ballots-two-days-apart.html",
    "/he/writing/where-is-your-brother/": "/writing/where-is-your-brother.html",
    "/he/writing/al-yithalel-chacham/": "/writing/from-desolation-to-daat.html",
    "/he/writing/ki-karov-elecha/": "/writing/the-commandment-that-stands-near.html",
    "/he/writing/leaders-and-dwarfs-october/": "/writing/leaders-and-dwarfs-october-2026.html",
    "/he/writing/shivat-yamim-bagvulin/": "/writing/seven-days-in-the-provinces.html",
    "/he/writing/shtei-shirot/": "/writing/two-songs-at-one-celebration.html",
    "/he/writing/ulmiknehu-asah-sukkot/": "/writing/yaakov-built-booths-for-his-flock.html",
}
# No English twin found (leave unpaired until Writing confirms):
# /he/writing/ayeka-short/, /he/writing/one-bus-one-big-question/,
# /he/writing/vayritzuhu/


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()


def public_path(rel):
    if rel == "index.html":
        return "/"
    if rel.endswith("/index.html"):
        return "/" + rel[: -len("index.html")]
    return "/" + rel


def file_for_url(path):
    if path == "/":
        return "index.html"
    if path.endswith("/"):
        return path.lstrip("/") + "index.html"
    return path.lstrip("/")


def page_text(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8", errors="replace") as fh:
        return fh.read()


def canonical_href(text):
    match = CANONICAL.search(text)
    if not match:
        return ""
    return match.group(1) or match.group(2) or ""


def is_indexable(rel, text):
    if rel in EXCLUDE or rel == "404.html":
        return False
    if NOINDEX.search(text) or NOINDEX_REV.search(text) or REFRESH.search(text):
        return False
    canon = canonical_href(text)
    expected = SITE + public_path(rel)
    if canon and canon.rstrip("/") != expected.rstrip("/"):
        # Duplicate copies such as about.html point at the folder URL.
        return False
    return True


def urls():
    found = set()
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith(("_", "."))]
        for name in filenames:
            if not name.endswith(".html"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, name), ROOT).replace(os.sep, "/")
            if rel in EXCLUDE:
                continue
            if not is_indexable(rel, page_text(rel)):
                continue
            found.add(public_path(rel))
    return found


def printable_pdfs():
    folder = os.path.join(ROOT, "printables")
    if not os.path.isdir(folder):
        return set()
    return {
        "/printables/" + name
        for name in os.listdir(folder)
        if name.lower().endswith(".pdf")
    }


def parse_sitemap(path=SITEMAP):
    """Return (ordered paths, {path: lastmod}) from an existing sitemap, or empty."""
    if not os.path.isfile(path):
        return [], {}
    tree = ET.parse(path)
    order = []
    lastmods = {}
    for url in tree.getroot():
        loc = None
        lastmod = ""
        for child in url:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "loc" and child.text:
                loc = child.text.strip()
            elif tag == "lastmod" and child.text:
                lastmod = child.text.strip()
        if not loc or not loc.startswith(SITE):
            continue
        page = loc[len(SITE) :] or "/"
        order.append(page)
        if lastmod:
            lastmods[page] = lastmod
    return order, lastmods


def sitemap_commit():
    return git("log", "-1", "--format=%H", "--", "sitemap.xml")


def pdfs_added_since_sitemap():
    """Printable PDFs that are new since sitemap.xml was last committed."""
    added = set()
    commit = sitemap_commit()
    ranges = []
    if commit:
        ranges.append(["git", "diff", "--name-only", "--diff-filter=A", commit, "--", "printables"])
        ranges.append(["git", "diff", "--name-only", "--diff-filter=A", "--cached", commit, "--", "printables"])
    ranges.append(["git", "diff", "--name-only", "--diff-filter=A", "HEAD", "--", "printables"])
    ranges.append(["git", "ls-files", "--others", "--exclude-standard", "--", "printables"])
    for cmd in ranges:
        out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True).stdout
        for line in out.splitlines():
            rel = line.strip().replace(os.sep, "/")
            if rel.startswith("printables/") and rel.lower().endswith(".pdf"):
                added.add("/" + rel)
    return added


def rel_for_url(path):
    if path.endswith(".pdf"):
        return path.lstrip("/")
    return file_for_url(path)


def git_bytes(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if result.returncode != 0:
        return None
    return result.stdout


def blob_at(rev, rel):
    key = (rev, rel)
    if key not in _BLOB:
        _BLOB[key] = git_bytes("show", f"{rev}:{rel}")
    return _BLOB[key]


def file_history(rel):
    if rel not in _HISTORY:
        out = git("log", "--format=%H %cI", "--", rel)
        rows = []
        for line in out.splitlines():
            sha, stamp = line.split()
            rows.append((sha, stamp[:10]))
        _HISTORY[rel] = rows
    return _HISTORY[rel]


def working_bytes(rel):
    path = os.path.join(ROOT, rel)
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def significant_form(rel, data):
    """Comparable content for lastmod. PDFs use raw bytes."""
    if data is None:
        return None
    if rel.lower().endswith(".pdf"):
        return data
    text = data.decode("utf-8", "replace")
    text = HEADER.sub("", text)
    text = SITE_NAV.sub("", text)
    text = FOOTER.sub("", text)
    text = GOATCOUNTER.sub("", text)
    return WHITESPACE.sub(" ", text).strip()


def parent_bytes(sha, rel):
    return blob_at(f"{sha}^", rel)


def latest_significant_date(rel):
    """Date of the latest non-chrome change, or today for an uncommitted one."""
    current = working_bytes(rel)
    head = blob_at("HEAD", rel)
    if current is not None and significant_form(rel, current) != significant_form(rel, head):
        return datetime.date.today().isoformat()
    history = file_history(rel)
    if not history:
        return datetime.date.today().isoformat()
    for sha, date in history:
        now = blob_at(sha, rel)
        prev = parent_bytes(sha, rel)
        if significant_form(rel, now) != significant_form(rel, prev):
            return date
    return history[-1][1]


def baseline_bytes(rel, stored):
    """File bytes on the stored lastmod date, or at first commit if newer."""
    history = file_history(rel)
    if not history:
        return None
    for sha, date in history:
        if date <= stored:
            return blob_at(sha, rel)
    return blob_at(history[-1][0], rel)


def refreshed_lastmod(path, stored):
    rel = rel_for_url(path)
    if not stored:
        return latest_significant_date(rel)
    current = working_bytes(rel)
    baseline = baseline_bytes(rel, stored)
    if significant_form(rel, current) == significant_form(rel, baseline):
        return stored
    fresh = latest_significant_date(rel)
    if fresh > stored:
        return fresh
    return stored


def git_lastmod(path):
    return latest_significant_date(rel_for_url(path))


def hreflang_pairs(pages):
    pairs = {}
    for u in pages:
        if u.startswith("/he/"):
            en = u[3:]  # "/he/about/" -> "/about/"
            if en in pages:
                pairs[en] = u
                pairs[u] = u
    for he, en in HE_EN_PAIRS.items():
        if he in pages and en in pages:
            pairs[en] = he
            pairs[he] = he
    return pairs


def twin_of(u):
    english = {he: en for he, en in HE_EN_PAIRS.items()}
    if u in english:
        return english[u]
    return u[3:] if u.startswith("/he/") else u


def write_sitemap(ordered, lastmods, pages, pairs):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
        '        xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ]
    for u in ordered:
        lines.append("  <url>")
        lines.append(f"    <loc>{escape(SITE + u)}</loc>")
        lm = lastmods.get(u) or git_lastmod(u)
        lines.append(f"    <lastmod>{lm}</lastmod>")
        if u in pairs:
            en, he = twin_of(u), pairs[u]
            for lang, href in (("en", en), ("he", he), ("x-default", en)):
                lines.append(
                    f'    <xhtml:link rel="alternate" hreflang="{lang}" href="{escape(SITE + href)}" />'
                )
        lines.append("  </url>")
    lines.append("</urlset>")
    with open(SITEMAP, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    pdf_count = sum(1 for u in ordered if u.endswith(".pdf"))
    print(
        f"sitemap.xml: {len(pages)} pages, {pdf_count} PDFs, "
        f"{len(pairs) // 2} English/Hebrew pairs"
    )


def main():
    pages = urls()
    on_disk_pdfs = printable_pdfs()
    previous_order, previous_lastmods = parse_sitemap()
    previous_pdfs = {u for u in previous_order if u.endswith(".pdf")}
    keep_pdfs = previous_pdfs & on_disk_pdfs
    new_pdfs = (on_disk_pdfs - previous_pdfs) & pdfs_added_since_sitemap()
    pdfs = keep_pdfs | new_pdfs

    wanted = set(pages) | pdfs
    ordered = [u for u in previous_order if u in wanted]
    seen = set(ordered)
    newcomers = sorted(wanted - seen, key=lambda x: (x.startswith("/he/"), x.endswith(".pdf"), x != "/", x))
    ordered.extend(newcomers)

    lastmods = {}
    for u in ordered:
        lastmods[u] = refreshed_lastmod(u, previous_lastmods.get(u, ""))

    write_sitemap(ordered, lastmods, pages, hreflang_pairs(pages))


if __name__ == "__main__":
    main()
