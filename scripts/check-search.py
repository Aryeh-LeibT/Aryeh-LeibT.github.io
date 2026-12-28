#!/usr/bin/env python3
"""check-search.py: search checks for pages and printable PDFs changed in a diff.

Run from the repo root:
    python3 scripts/check-search.py --base <sha>
    python3 scripts/check-search.py              # uses the previous commit

On a pull request, pass the base-branch commit so only files added or changed
since that commit are checked. Older pages with long titles then do not block
an unrelated change, including a site-wide nav edit.

What is checked on each changed indexable HTML page:
  - the URL is in sitemap.xml with a lastmod
  - exactly one document <title> in <head> (SVG chart titles are ignored)
  - exactly one <h1>
  - a self-referencing canonical link on https://aryehleibtoren.com

If sitemap.xml drops an unchanged page that is still indexable, that is
reported too.

Title rules run on new pages, and on existing pages whose <title> or og:title
changed:
  - <title> ends with " · Aryeh Leib Thorne Toren" and is 60 characters or fewer
  - og:title matches <title>
  - Hebrew pages use " · אריה לייב תורן"
  - the homepage title is the site name; the Hebrew homepage title is
    "אריה לייב תורן · עברית"

Printable PDFs:
  - each new PDF under printables/ is in sitemap.xml with a lastmod
  - a PDF URL already in the base sitemap stays unless that PDF was removed

noindex pages, redirect stubs, 404.html, offline.html, and folders that start
with "_" are skipped. Page-specific share images are not checked.

If no base commit is available, the script compares with HEAD~1 when that
commit exists. With no earlier commit, it checks the current sitemap PDF
entries and skips the per-page diff.

Uses only Python's standard library.
"""
import argparse
import html
import os
import subprocess
import sys
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SITE = "https://aryehleibtoren.com"
SUFFIX_EN = " · Aryeh Leib Thorne Toren"
SUFFIX_HE = " · אריה לייב תורן"
TITLE_MAX = 60
SKIP_HTML = {"404.html", "offline.html", "about.html", "contact.html"}
HOMEPAGE_TITLES = {
    "index.html": "Aryeh Leib Thorne Toren",
    "he/index.html": "אריה לייב תורן · עברית",
}
HOMEPAGE_OG = {
    "index.html": "Aryeh Leib Thorne Toren",
    "he/index.html": "אריה לייב תורן",
}
ZERO_SHA = "0" * 40
NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


class HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.title_parts = []
        self.titles = 0
        self.og_title = None
        self.canonicals = []
        self.robots = ""
        self.refresh = False
        self.h1 = 0
        self._capture_h1 = False

    def handle_starttag(self, tag, attrs):
        ad = {k.lower(): (v or "") for k, v in attrs}
        if tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.titles += 1
            self.in_title = True
        elif tag == "meta":
            name = ad.get("name", "").lower()
            prop = ad.get("property", "").lower()
            equiv = ad.get("http-equiv", "").lower()
            if name == "robots":
                self.robots = ad.get("content", "")
            if equiv == "refresh":
                self.refresh = True
            if prop == "og:title":
                self.og_title = ad.get("content", "")
        elif tag == "link" and ad.get("rel", "").lower() == "canonical":
            self.canonicals.append(ad.get("href", ""))
        elif tag == "h1":
            self.h1 += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "head":
            self.in_head = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)

    @property
    def title(self):
        return html.unescape("".join(self.title_parts)).strip()


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True
    )


def git_ok(*args):
    result = git(*args)
    return result.returncode == 0, result.stdout


def resolve_base(explicit):
    candidates = []
    if explicit:
        candidates.append(explicit)
    for key in ("SEARCH_BASE", "GITHUB_BASE_SHA"):
        value = os.environ.get(key, "").strip()
        if value:
            candidates.append(value)
    candidates.append("HEAD~1")
    for sha in candidates:
        if not sha or sha == ZERO_SHA:
            continue
        ok, _ = git_ok("cat-file", "-e", f"{sha}^{{commit}}")
        if ok:
            return sha
        fetched = git("fetch", "--no-tags", "origin", sha)
        if fetched.returncode == 0:
            ok, _ = git_ok("cat-file", "-e", f"{sha}^{{commit}}")
            if ok:
                return sha
    return ""


def merge_base(base):
    if not base:
        return ""
    result = git("merge-base", base, "HEAD")
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return base


def changed_files(base):
    names = set()
    if base:
        out = git("diff", "--name-only", "--diff-filter=ACMRD", base).stdout
        names.update(line.strip() for line in out.splitlines() if line.strip())
        untracked = git("ls-files", "--others", "--exclude-standard").stdout
        names.update(line.strip() for line in untracked.splitlines() if line.strip())
    return sorted(names)


def public_path(rel):
    if rel == "index.html":
        return "/"
    if rel.endswith("/index.html"):
        return "/" + rel[: -len("index.html")]
    return "/" + rel


def read_text(rel):
    path = os.path.join(ROOT, rel)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def parse_page(text):
    parser = HeadParser()
    parser.feed(text)
    parser.close()
    return parser


def is_skipped_html(rel, parsed):
    if rel in SKIP_HTML:
        return True
    if any(part.startswith(("_", ".")) for part in rel.split("/")):
        return True
    if "noindex" in parsed.robots.lower() or parsed.refresh:
        return True
    return False


def parse_sitemap(text):
    entries = {}
    if not text:
        return entries
    root = ET.fromstring(text)
    for url in root:
        loc = ""
        lastmod = ""
        for child in url:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "loc" and child.text:
                loc = child.text.strip()
            elif tag == "lastmod" and child.text:
                lastmod = child.text.strip()
        if loc:
            entries[loc] = lastmod
    return entries


def sitemap_at(base):
    if not base:
        return {}
    result = git("show", f"{base}:sitemap.xml")
    if result.returncode != 0:
        return {}
    return parse_sitemap(result.stdout)


def file_at(base, rel):
    result = git("show", f"{base}:{rel}")
    if result.returncode != 0:
        return None
    return result.stdout


def exists_at(base, rel):
    """True if rel exists at base. Does not decode the file contents."""
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{base}:{rel}"],
        cwd=ROOT,
        capture_output=True,
    )
    return result.returncode == 0


def rel_for_loc(loc):
    if not loc.startswith(SITE):
        return ""
    path = loc[len(SITE) :] or "/"
    if path == "/":
        return "index.html"
    if path.endswith("/"):
        return path.lstrip("/") + "index.html"
    return path.lstrip("/")


def title_changed(base, rel, parsed):
    previous = file_at(base, rel) if base else None
    if previous is None:
        return True
    old = parse_page(previous)
    return old.title != parsed.title or (old.og_title or "") != (parsed.og_title or "")


def check_title(rel, parsed, errors):
    title = parsed.title
    og = parsed.og_title
    if parsed.titles != 1 or not title:
        errors.append(f"{rel}: expected exactly one <title>")
        return
    if rel in HOMEPAGE_TITLES:
        if title != HOMEPAGE_TITLES[rel]:
            errors.append(
                f"{rel}: homepage <title> should be {HOMEPAGE_TITLES[rel]!r}, got {title!r}"
            )
        expected_og = HOMEPAGE_OG[rel]
        if og not in (expected_og, title):
            errors.append(f"{rel}: homepage og:title should match the homepage title rule")
        return
    hebrew = rel.startswith("he/")
    suffix = SUFFIX_HE if hebrew else SUFFIX_EN
    if not title.endswith(suffix):
        errors.append(f"{rel}: <title> must end with {suffix!r}")
    if len(title) > TITLE_MAX:
        errors.append(
            f"{rel}: <title> is {len(title)} characters; the limit is {TITLE_MAX}"
        )
    if og is None:
        errors.append(f"{rel}: missing og:title")
    elif html.unescape(og).strip() != title:
        errors.append(f"{rel}: og:title does not match <title>")


def check_page(rel, parsed, sitemap, errors, check_titles):
    path = public_path(rel)
    loc = SITE + path
    if loc not in sitemap:
        errors.append(f"{rel}: indexable page is missing from sitemap.xml")
    elif not sitemap[loc]:
        errors.append(f"{rel}: sitemap.xml entry has no lastmod")
    if parsed.h1 != 1:
        errors.append(f"{rel}: expected exactly one <h1>, found {parsed.h1}")
    expected = SITE + path
    if len(parsed.canonicals) != 1:
        errors.append(f"{rel}: expected exactly one canonical link")
    else:
        href = parsed.canonicals[0]
        if href.rstrip("/") != expected.rstrip("/") or not href.startswith(SITE):
            errors.append(
                f"{rel}: canonical must be the self URL {expected}, got {href!r}"
            )
    if check_titles:
        check_title(rel, parsed, errors)


def pdf_name_ok(rel):
    return (
        rel.startswith("printables/")
        and rel.lower().endswith(".pdf")
        and "/" not in rel[len("printables/") :]
    )


def main():
    parser = argparse.ArgumentParser(description="Search checks for changed pages and PDFs")
    parser.add_argument("--base", default="", help="Base commit to compare against")
    parser.add_argument("--gh", action="store_true", help="Prefix errors for GitHub Actions")
    args = parser.parse_args()

    errors = []
    base = merge_base(resolve_base(args.base))
    current_text = read_text("sitemap.xml")
    if current_text is None:
        errors.append("sitemap.xml is missing")
        current = {}
    else:
        try:
            current = parse_sitemap(current_text)
        except ET.ParseError as exc:
            errors.append(f"sitemap.xml is not valid XML: {exc}")
            current = {}

    previous = sitemap_at(base)
    for loc, _lastmod in previous.items():
        if not loc.startswith(SITE + "/printables/") or not loc.endswith(".pdf"):
            continue
        rel = loc[len(SITE) + 1 :]
        still_there = os.path.isfile(os.path.join(ROOT, rel))
        if still_there and loc not in current:
            errors.append(f"{rel}: PDF was in sitemap.xml and the file is still present")
        if still_there and loc in current and not current[loc]:
            errors.append(f"{rel}: sitemap.xml entry has no lastmod")

    changed = set(changed_files(base)) if base else set()
    for loc, _lastmod in previous.items():
        if loc.endswith(".pdf") or not loc.startswith(SITE):
            continue
        rel = rel_for_loc(loc)
        if not rel or rel in changed or rel.endswith(".pdf"):
            continue
        text = read_text(rel)
        if text is None:
            continue
        parsed = parse_page(text)
        if is_skipped_html(rel, parsed):
            continue
        if loc not in current:
            errors.append(f"{rel}: indexable page is missing from sitemap.xml")
        elif not current[loc]:
            errors.append(f"{rel}: sitemap.xml entry has no lastmod")

    checked_pages = 0
    checked_pdfs = 0
    if not base:
        print("No base commit found; checked sitemap PDF entries only.")
    else:
        for rel in changed_files(base):
            rel = rel.replace(os.sep, "/")
            if rel.endswith(".html"):
                text = read_text(rel)
                if text is None:
                    loc = SITE + public_path(rel)
                    if loc in current:
                        errors.append(f"{rel}: removed page is still in sitemap.xml")
                    continue
                parsed = parse_page(text)
                if is_skipped_html(rel, parsed):
                    continue
                checked_pages += 1
                check_page(
                    rel,
                    parsed,
                    current,
                    errors,
                    check_titles=title_changed(base, rel, parsed),
                )
            elif pdf_name_ok(rel):
                loc = SITE + "/" + rel
                exists = os.path.isfile(os.path.join(ROOT, rel))
                was_new = not exists_at(base, rel)
                if not exists:
                    if loc in current:
                        errors.append(f"{rel}: removed PDF is still in sitemap.xml")
                    continue
                if was_new:
                    checked_pdfs += 1
                    if loc not in current:
                        errors.append(f"{rel}: new printable PDF is missing from sitemap.xml")
                    elif not current[loc]:
                        errors.append(f"{rel}: sitemap.xml entry has no lastmod")
                elif loc in previous and loc not in current:
                    errors.append(f"{rel}: PDF entry was dropped from sitemap.xml")

    prefix = "::error::" if args.gh else ""
    if errors:
        for err in errors:
            print(prefix + err)
        print(f"{len(errors)} problem(s)")
        return 1
    if base:
        print(
            f"Search checks passed for {checked_pages} changed page(s) "
            f"and {checked_pdfs} new printable PDF(s)."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
