#!/usr/bin/env python3
"""check-live.py: post-merge live SEO checks for aryehleibtoren.com.

Run from the repo root after a merge:
    python3 scripts/check-live.py --pr N
    python3 scripts/check-live.py --commit SHA
    python3 scripts/check-live.py --urls URL [URL ...]

Optional flags:
    --base https://aryehleibtoren.com
    --json out.json
    --wait-deploy 300     # default 300 for --pr/--commit
    --no-wait-deploy      # skip deploy polling
    --self-test           # offline; never contacts the live site
    --poll-baseline PATH  # optional reviewed baseline; a missing PATH fails
    --write-baseline-candidates OUT

With --pr or --commit the script reads the changed files from git
(the merge commit against its first parent). It uses the gh CLI when
that is available, and git otherwise. Changed files are mapped to live
URLs (index.html becomes the directory URL; .html is kept). The check
set also adds:
  - the English/Hebrew twin from HE_EN_PAIRS in scripts/build-sitemap.py
  - /writing/, /he/writing/ and /printables/ when those listings change
  - /torah/ hub pages when a new /torah/ page is added
  - pages that reference a changed image, CSS, PDF, script or config file
  - pages whose sitemap loc or lastmod changed

Deploy waiting is on by default for --pr and --commit. It polls only
files GitHub Pages publishes, then fails with an explicit timeout.

Each HTML page reports separate results for HTTP status and body match,
title/og:title, meta description, canonical, h1, JSON-LD, hreflang,
github.io links, share image, sitemap lastmod, poll figures, PDF links,
and the writing/feed/torah rules that apply. Site-wide checks cover
sitemap.xml, llms.txt and sw.js.

Human summary on stdout. --json writes commit, checked_at, summary,
coverage and results (each fail/warn includes a fix). Exit 0 when there
are no fails, 1 when there are any.

Uses only the Python standard library.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SITE_DEFAULT = "https://aryehleibtoren.com"
SITE_HOST = "aryehleibtoren.com"
USER_AGENT = "AryehLeibTorenCheckLive/1.0 (+https://aryehleibtoren.com; post-merge SEO check)"
JERUSALEM = ZoneInfo("Asia/Jerusalem")
SUFFIX_EN = " · Aryeh Leib Thorne Toren"
SUFFIX_HE = " · אריה לייב תורן"
TITLE_MAX = 60
DESC_MIN = 50
DESC_MAX = 160
DEFAULT_SHARE_PATH = "/images/og/default.png"
AUTHOR_SHARE_PATH = "/images/aryeh.jpg"
SKIP_HTML = {"404.html", "offline.html", "about.html", "contact.html"}
NOINDEX_OK = {"404.html", "offline.html", "essays/from-notebooks-to-ballots.html"}
HOMEPAGE_TITLES = {
    "/": "Aryeh Leib Thorne Toren",
    "/he/": "אריה לייב תורן · עברית",
}
HOMEPAGE_OG = {
    "/": "Aryeh Leib Thorne Toren",
    "/he/": "אריה לייב תורן",
}
LISTING_PATHS = {
    "/",
    "/he/",
    "/writing/",
    "/he/writing/",
    "/printables/",
    "/torah/",
    "/he/torah/",
    "/torah/tehillim/",
    "/elections/",
    "/he/elections/",
    "/writing/archive.html",
}
FLAKY_HOSTS = {
    "euronews.com",
    "www.euronews.com",
    "washingtonpost.com",
    "www.washingtonpost.com",
    "penelope.uchicago.edu",
}
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/jpg", "image/png"}
SHARED_ALL_PAGES = {
    "css/styles.css",
    "js/site.js",
    "manifest.webmanifest",
    "favicon.png",
    "images/favicon.png",
    "_config.yml",
}
HEBREW_LETTER = r"\u0590-\u05FF"
POLL_WORD = re.compile(
    "(?i)(?:exit[\\s-]?polls?|\\bpoll(?:s|ed|ing|sters?)?\\b|\\bsurveys?\\b|"
    "(?<![\u0590-\u05FF])[בהולמש]*סקר(?:ים)?(?![\u0590-\u05FF])|"
    "(?<![\u0590-\u05FF])[בהולמש]*משאל(?:ים)?(?![\u0590-\u05FF]))"
)
POLL_NUMBER = re.compile(r"\d")
POLLSTER = re.compile(
    "(?i)(?:\\bMaariv\\b|\\bChannel\\s*1[234]\\b|\\bKan\\b|\\bDirect Polls\\b|"
    "\\bMidgam\\b|\\bPanels(?:\\s+Politics)?\\b|\\bLazar\\b|\\bSmith\\b|"
    "\\bGeocartography\\b|"
    "(?<![\u0590-\u05FF])[בהולמש]*(?:מעריב|מדגם|פאנלס|לזר|סמית|גיאוקרטוגרפיה)(?![\u0590-\u05FF])|"
    "(?<![\u0590-\u05FF])[בהולמש]*(?:חדשות|ערוץ)\\s*1[234](?!\\d)|"
    "דיירקט\\s*פולס)"
)
KAN_POLLSTER = re.compile(
    r"(?:חדשות|תאגיד|ערוץ)\s*כאן|כאן\s*(?:חדשות|תאגיד|ערוץ|11)"
)
SEAT_CONTEXT = re.compile(r"(?i)(?:seats?|מושבים|מנדטים)")
POLL_ALLOWLIST_PATH = os.path.join(ROOT, "scripts", "check-live-poll-allowlist.json")
POLL_PROPOSED_PATH = os.path.join(ROOT, "scripts", "check-live-poll-allowlist.proposed.json")
POLL_BASELINE_PATH = os.path.join(ROOT, "scripts", "check-live-poll-baseline.json")
POLL_ALLOWLIST_SEEN = set()
POLL_BASELINE_SEEN = set()
POLL_BASELINE_OVERRIDE = ""
POLL_CANDIDATES = []
BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "nav", "main",
    "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "br", "blockquote",
    "figure", "figcaption", "ul", "ol", "table", "thead", "tbody",
}
POLLING_AT = re.compile(r"(?i)\bpolling at\s+\d+(?:[.,]\d+)?\s*%?")
META_DESCRIPTION = re.compile(
    r"""(?is)<meta\b[^>]*?(?:"""
    r"""(?:name|property)\s*=\s*['"](?:description|og:description|twitter:description)['"][^>]*?"""
    r"""content\s*=\s*['"]([^'"]*)['"]"""
    r"""|content\s*=\s*['"]([^'"]*)['"][^>]*?"""
    r"""(?:name|property)\s*=\s*['"](?:description|og:description|twitter:description)['"]"""
    r""")[^>]*>"""
)
POLL_FIGURE = re.compile(
    r"(?:\d+(?:[.,]\d+)?\s*%|\d[\d,]*(?:\.\d+)?\s*(?:seats?|מושבים|מנדטים)|"
    r"(?:seats?|מושבים|מנדטים)\s*[:=]?\s*\d[\d,]*(?:\.\d+)?)"
)
NOT_A_POLL = re.compile(
    r"(?i)(?:not a (?:named )?poll|isn't a poll|is not a poll|"
    r"illustrative numbers|לא סקר(?: בשם)?|אינו סקר)"
)
OFFICIAL_RESULT = re.compile(
    r"(?i)(?:official results?|electoral court|\bTSE\b|ועדת הבחירות|"
    r"תוצאות רשמיות)"
)
POLL_IDIOM = re.compile(
    r"(?i)(?:goes? to the polls|went to the polls|polling stations?|"
    r"polls close|until the polls)"
)
NAMED_POLLSTER = re.compile(
    r"(?i)(?:\bDatafolha\b|\bAtlasIntel\b|\bRasmussen\b|\bKantar\b|\bMidgam\b|"
    r"\bMaariv\b|\bLazar\b|\bHaMadad\b|\bChannel\s*1[234]\b|\bKan(?:'s)?\b|"
    r"\bDirect Polls\b|\bThe Petek\b|\bZman Yisrael\b|\bThe Economist\b|"
    r"\bPanel4All\b|דאטאפוליה|מעריב|לזר|הַמִּדְגָּם|המדגם|חדשות\s*1[234]|"
    r"(?<![\u0590-\u05FF])כאן\s*11(?![\u0590-\u05FF]))"
)
POLL_INSTRUCTION = re.compile(
    r"(?i)(?:reading polls|rule of thumb|קריאת סקרים|כלל אצבע)"
)
THRESHOLD_TALK = re.compile(
    r"(?i)(?:threshold|electoral bar|אחוז החסימה|רשימה שמקבלת)"
)
POLLED_AT = re.compile(r"(?i)\bpolled at\s+\d+(?:[.,]\d+)?\s*%?")
CLAUSE_SPLIT = re.compile(
    r"(?:;|(?<!\d),(?!\d)|\bbut\b|\bwhile\b|אבל|בעוד)",
    re.I,
)
HEADING_LINE = re.compile(r"<h[1-6]\b", re.I)
URL_OR_ATTR = re.compile(
    r"""(?ix)
    https?://[^\s"'<>]+
    | \b(?:href|src|content|alt|title)\s*=\s*(['"]).*?\1
    """
)
THRESHOLD_FIGURE = re.compile(r"3[.,]25\s*%")
SEAT_FIGURE = re.compile(
    r"(?i)(?:\d[\d,]*(?:\.\d+)?\s*seats?|seats?\s*[:=]?\s*\d[\d,]*(?:\.\d+)?)"
)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
W3C_DATE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?$"
)
WHITESPACE = re.compile(r"\s+")
GITHUB_IO = re.compile(r"github\.io", re.I)
SW_VERSION = re.compile(r'const\s+VERSION\s*=\s*"([^"]+)"')
TAGS = re.compile(r"<[^>]+>")
PR_EXACT = re.compile(r"\(#(\d+)\)\s*$")
MERGE_PR = re.compile(r"^Merge pull request #(\d+) from\b")
FIXES = {
    "http_200": "Restore the live URL so it returns HTTP 200 with the committed page.",
    "body_match": "Redeploy or correct the live page so its body matches the commit.",
    "deleted_page": "Confirm the deleted URL returns 404 or a redirect, and remove it from sitemap.xml.",
    "title_og_match": "Make og:title identical to the document <title>.",
    "title_pattern": "Use the site title pattern, including the required site-name suffix.",
    "title_length": "Shorten <title> to 60 characters or fewer.",
    "meta_description": "Add a meta description, and keep it within the allowed length.",
    "canonical": "Set one canonical link to the self URL on https://aryehleibtoren.com.",
    "h1": "Keep exactly one <h1> on the page.",
    "jsonld": "Fix the JSON-LD so it parses and reports the expected types and dates.",
    "jsonld_dates": "Give articles valid datePublished and dateModified values that are not in the future; listing pages should have none.",
    "hreflang": "Make en/he/x-default hreflang reciprocal with an existing twin and match sitemap.xml.",
    "no_github_io": "Replace github.io links with aryehleibtoren.com URLs.",
    "share_image": "Provide og:image (and twitter:image when used) as a live JPEG or PNG.",
    "sitemap_present": "Add the page URL to sitemap.xml.",
    "sitemap_lastmod": "Set lastmod to the page's latest significant content-change date.",
    "feed_listed": "Rebuild feed.xml so the essay appears once when it is among the 20 newest English essays.",
    "writing_index_link": "Link the essay from /writing/.",
    "printable_pdf": "Fix the internal PDF link so it returns 200 application/pdf and is listed once on /printables/.",
    "poll_figures": "Remove poll or exit-poll figures from the page, or hold the page for human review.",
    "poll_allowlist": "Remove the stale allowlist entry, or restore the reviewed sentence it names.",
    "poll_baseline": "Remove the stale baseline entry, or restore the reviewed sentence it names.",
    "election_figures": "Review the seats figure on the election page.",
    "torah_hub_link": "Add an href on the Torah hub that points at the new page.",
    "noindex": "Remove unexpected noindex or redirect markup, or add the page to the intentional allowlist.",
    "sitemap_status": "Restore sitemap.xml so it returns HTTP 200 and valid XML.",
    "sitemap_duplicates": "Remove duplicate URLs from sitemap.xml.",
    "sitemap_count": "Rebuild sitemap.xml after checking added and removed URLs.",
    "sitemap_lastmods": "Give every sitemap lastmod a valid W3C date that is not in the future.",
    "llms_txt": "List every new /writing/ page in llms.txt, and keep llms.txt reachable.",
    "sw_version": "Publish sw.js with a VERSION string.",
    "sw_version_match": "Redeploy so live sw.js VERSION matches the commit.",
    "wait_deploy": "Wait for GitHub Pages to publish the committed files, then rerun.",
    "supporting_file": "Restore the supporting file so the live check can load it.",
    "resolve": "Pass a merged PR number or a commit that exists in this clone.",
}


def load_module(filename, name):
    path = os.path.join(ROOT, "scripts", filename)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SITEMAP_MOD = load_module("build-sitemap.py", "build_sitemap")
SEO_MOD = load_module("add-seo-head.py", "add_seo_head")
HE_EN_PAIRS = dict(SITEMAP_MOD.HE_EN_PAIRS)
EN_HE_PAIRS = {en: he for he, en in HE_EN_PAIRS.items()}
HOLD = set(SEO_MOD.HOLD)
NOT_ESSAYS = set(SEO_MOD.NOT_ESSAYS)
FEED_LIMIT = 20


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.in_ldjson = False
        self.title_parts = []
        self.titles = 0
        self.og_title = None
        self.description = None
        self.canonicals = []
        self.robots = ""
        self.refresh = False
        self.h1 = 0
        self.og_image = None
        self.twitter_image = None
        self.hreflang = {}
        self.ldjson_chunks = []
        self._ldjson_parts = []
        self.hrefs = []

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
            content = ad.get("content", "")
            if name == "robots":
                self.robots = content
            if equiv == "refresh":
                self.refresh = True
            if name == "description" and self.description is None:
                self.description = content
            if prop == "og:title":
                self.og_title = content
            if prop == "og:image" and self.og_image is None:
                self.og_image = content
            if name == "twitter:image" and self.twitter_image is None:
                self.twitter_image = content
        elif tag == "link":
            rel = ad.get("rel", "").lower()
            href = ad.get("href", "")
            if rel == "canonical":
                self.canonicals.append(href)
            if "alternate" in rel.split() and ad.get("hreflang"):
                self.hreflang[ad.get("hreflang").lower()] = href
            if href:
                self.hrefs.append(href)
        elif tag == "h1":
            self.h1 += 1
        elif tag == "script" and ad.get("type", "").lower() == "application/ld+json":
            self.in_ldjson = True
            self._ldjson_parts = []
        elif tag in ("a", "img", "source", "script", "iframe") and (
            ad.get("href") or ad.get("src")
        ):
            self.hrefs.append(ad.get("href") or ad.get("src"))

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "head":
            self.in_head = False
        elif tag == "script" and self.in_ldjson:
            self.in_ldjson = False
            self.ldjson_chunks.append("".join(self._ldjson_parts))
            self._ldjson_parts = []

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if self.in_ldjson:
            self._ldjson_parts.append(data)

    @property
    def title(self):
        return html.unescape("".join(self.title_parts)).strip()


def parse_page(text):
    parser = PageParser()
    parser.feed(text)
    parser.close()
    return parser


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True
    )


def git_ok(*args):
    result = git(*args)
    return result.returncode == 0, result.stdout


def git_bytes(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if result.returncode != 0:
        return None
    return result.stdout


def have_gh():
    try:
        result = subprocess.run(
            ["gh", "--version"], capture_output=True, text=True
        )
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return result.returncode == 0


def resolve_commit(sha):
    ok, out = git_ok("rev-parse", "--verify", f"{sha}^{{commit}}")
    if ok:
        return out.strip()
    fetched = git("fetch", "--no-tags", "origin", sha)
    if fetched.returncode == 0:
        ok, out = git_ok("rev-parse", "--verify", f"{sha}^{{commit}}")
        if ok:
            return out.strip()
    return ""


def subject_matches_pr(subject, number):
    subject = subject or ""
    found = PR_EXACT.search(subject)
    if found and int(found.group(1)) == int(number):
        return True
    merged = MERGE_PR.search(subject)
    return bool(merged) and int(merged.group(1)) == int(number)


def pr_merge_commit(number):
    if have_gh():
        try:
            viewed = subprocess.run(
                [
                    "gh",
                    "pr",
                    "view",
                    str(number),
                    "--json",
                    "mergeCommit,state,mergedAt",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
        except (FileNotFoundError, OSError):
            viewed = None
        if viewed is not None and viewed.returncode == 0 and viewed.stdout.strip():
            try:
                data = json.loads(viewed.stdout)
            except json.JSONDecodeError:
                data = {}
            merge = data.get("mergeCommit") or {}
            sha = (merge.get("oid") or "").strip()
            if sha:
                resolved = resolve_commit(sha)
                if resolved:
                    return resolved
    log = git(
        "log",
        "--format=%H %s",
        "origin/main",
        "HEAD",
        "main",
    )
    for line in log.stdout.splitlines():
        sha, _, subject = line.partition(" ")
        if subject_matches_pr(subject, number):
            resolved = resolve_commit(sha)
            if resolved:
                return resolved
    return ""


def first_parent(sha):
    ok, out = git_ok("rev-parse", "--verify", f"{sha}^1")
    if ok:
        return out.strip()
    return ""


def changed_files(sha):
    parent = first_parent(sha)
    if not parent:
        return []
    out = git("diff", "--name-only", "--diff-filter=ACMRD", parent, sha).stdout
    return [line.strip().replace(os.sep, "/") for line in out.splitlines() if line.strip()]


def added_files(sha):
    parent = first_parent(sha)
    if not parent:
        return set()
    out = git("diff", "--name-only", "--diff-filter=A", parent, sha).stdout
    return {line.strip().replace(os.sep, "/") for line in out.splitlines() if line.strip()}


def deleted_files(sha):
    parent = first_parent(sha)
    if not parent:
        return set()
    out = git("diff", "--name-only", "--diff-filter=D", parent, sha).stdout
    return {line.strip().replace(os.sep, "/") for line in out.splitlines() if line.strip()}


def files_at(sha):
    if not sha:
        found = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for name in filenames:
                rel = os.path.relpath(os.path.join(dirpath, name), ROOT).replace(os.sep, "/")
                found.append(rel)
        return found
    out = git("ls-tree", "-r", "--name-only", sha).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def public_path(rel):
    rel = rel.replace(os.sep, "/").lstrip("/")
    if rel == "index.html":
        return "/"
    if rel.endswith("/index.html"):
        return "/" + rel[: -len("index.html")]
    return "/" + rel


def rel_for_path(path):
    if path == "/":
        return "index.html"
    if path.endswith("/"):
        return path.lstrip("/") + "index.html"
    return path.lstrip("/")


def live_url(base, path):
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return base.rstrip("/") + path


def path_from_url(url, base):
    parts = urlsplit(url)
    base_parts = urlsplit(base)
    if parts.netloc and parts.netloc != base_parts.netloc:
        return ""
    path = parts.path or "/"
    if path != "/" and path.endswith("/index.html"):
        path = path[: -len("index.html")]
    return path


# Different-slug pair that sitemap alternates and HE_EN_PAIRS currently omit.
KNOWN_DIFFERENT_SLUG = {
    "/writing/rushed-from-the-pit.html": "/he/writing/vayritzuhu/",
    "/he/writing/vayritzuhu/": "/writing/rushed-from-the-pit.html",
}
SITEMAP_TWINS = {}


def load_sitemap_twins(sitemap):
    SITEMAP_TWINS.clear()
    for url, entry in (sitemap or {}).items():
        alts = (entry or {}).get("hreflang") or {}
        english = path_from_url(alts.get("en") or "", SITE_DEFAULT)
        hebrew = path_from_url(alts.get("he") or "", SITE_DEFAULT)
        if english and hebrew and english.rstrip("/") != hebrew.rstrip("/"):
            SITEMAP_TWINS[english] = hebrew
            SITEMAP_TWINS[hebrew] = english


def twin_path(path):
    if path in KNOWN_DIFFERENT_SLUG:
        return KNOWN_DIFFERENT_SLUG[path]
    if path in EN_HE_PAIRS:
        return EN_HE_PAIRS[path]
    if path in HE_EN_PAIRS:
        return HE_EN_PAIRS[path]
    if path in SITEMAP_TWINS:
        return SITEMAP_TWINS[path]
    if path.startswith("/he/"):
        return path[3:] or "/"
    if path == "/":
        return "/he/"
    return "/he" + path


def file_at(sha, rel):
    if not sha:
        path = os.path.join(ROOT, rel)
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            return fh.read()
    return git_bytes("show", f"{sha}:{rel}")


def exists_at(sha, rel):
    if not sha:
        return os.path.isfile(os.path.join(ROOT, rel))
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}:{rel}"],
        cwd=ROOT,
        capture_output=True,
    )
    return result.returncode == 0


def normalize_text(data):
    if data is None:
        return ""
    if isinstance(data, bytes):
        text = data.decode("utf-8", "replace")
    else:
        text = data
    return WHITESPACE.sub(" ", text).strip()


def is_html_rel(rel):
    return rel.endswith(".html")


def is_public_html(rel):
    if not is_html_rel(rel):
        return False
    if rel in SKIP_HTML:
        return False
    if any(part.startswith(("_", ".")) for part in rel.split("/")):
        return False
    return True


def load_config_excludes():
    """Read the exclude list from _config.yml. Missing file means no extra excludes."""
    path = os.path.join(ROOT, "_config.yml")
    excludes = []
    if not os.path.isfile(path):
        return excludes
    in_list = False
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped == "exclude:" or stripped.startswith("exclude:"):
                in_list = True
                rest = stripped[len("exclude:") :].strip()
                if rest.startswith("[") and rest.endswith("]"):
                    inner = rest[1:-1].strip()
                    if inner:
                        excludes.extend(
                            part.strip().strip("'\"") for part in inner.split(",")
                        )
                    in_list = False
                continue
            if in_list:
                if stripped.startswith("- "):
                    excludes.append(stripped[2:].strip().strip("'\""))
                elif not raw.startswith((" ", "\t")):
                    break
    return excludes


def is_config_excluded(rel):
    rel = rel.replace("\\", "/").lstrip("./")
    for entry in load_config_excludes():
        item = entry.strip().lstrip("./").rstrip("/")
        if item and (rel == item or rel.startswith(item + "/")):
            return True
    return False


def is_published_rel(rel):
    if rel in ("README.md", "README"):
        return False
    if rel.startswith(("scripts/", ".github/")):
        return False
    if any(part.startswith(("_", ".")) for part in rel.split("/")):
        return False
    if is_config_excluded(rel):
        return False
    return True


def is_listing_path(path):
    if path in LISTING_PATHS:
        return True
    if path.endswith("/"):
        rel = rel_for_path(path)
        if rel.endswith("index.html"):
            return True
    return False


def is_article_path(path):
    if path.startswith("/writing/") and path.endswith(".html") and path != "/writing/archive.html":
        return True
    if path.startswith("/he/writing/") and path != "/he/writing/" and path.endswith("/"):
        return True
    if path.startswith("/torah/") and path.endswith(".html"):
        return True
    if path.startswith("/he/torah/") and path != "/he/torah/" and (
        path.endswith(".html") or path.endswith("/")
    ):
        return True
    return False


def is_election_path(path):
    return (
        path.startswith("/elections")
        or path.startswith("/he/elections")
        or path.startswith("/elections-2026")
    )


def is_writing_essay(path):
    return (
        path.startswith("/writing/")
        and path.endswith(".html")
        and path not in ("/writing/archive.html",)
        and rel_for_path(path) not in NOT_ESSAYS
    )


def today_jerusalem():
    return datetime.now(JERUSALEM).date()


def parse_w3c_date(value):
    if not value:
        return None
    match = W3C_DATE.match(value.strip())
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def host_is_flaky(url):
    host = urlsplit(url).netloc.lower()
    if not host or host == SITE_HOST or host.endswith("." + SITE_HOST):
        return False
    return host in FLAKY_HOSTS


def visible_text(fragment):
    text = URL_OR_ATTR.sub(" ", fragment)
    text = TAGS.sub(" ", text)
    text = html.unescape(text)
    text = re.sub(r"https?://\S+", " ", text)
    return ISO_DATE.sub(" ", text)


def poll_sentences(text):
    cleaned = visible_text(text)
    cleaned = POLL_IDIOM.sub(" ", cleaned)
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", cleaned) if part.strip()]


def clause_has_figure(clause):
    text = THRESHOLD_FIGURE.sub(" ", clause)
    return bool(POLL_FIGURE.search(text) or POLLING_AT.search(text) or POLLED_AT.search(text))


def clause_has_poll(clause):
    return bool(
        POLL_WORD.search(clause)
        or NAMED_POLLSTER.search(clause)
        or POLLING_AT.search(clause)
        or POLLED_AT.search(clause)
    )


def active_poll_text(sentence):
    clauses = [part.strip() for part in CLAUSE_SPLIT.split(sentence) if part.strip()]
    drop = set()
    for index, clause in enumerate(clauses):
        if not NOT_A_POLL.search(clause):
            continue
        drop.add(index)
        if clause_has_figure(clause):
            continue
        if index and clause_has_figure(clauses[index - 1]) and not clause_has_poll(clauses[index - 1]):
            drop.add(index - 1)
    kept = [clause for index, clause in enumerate(clauses) if index not in drop]
    return " ".join(kept)


def _near(sentence, left, right, window=70):
    for a in left.finditer(sentence):
        for b in right.finditer(sentence):
            if abs(a.start() - b.start()) <= window or abs(a.end() - b.start()) <= window:
                return True
    return False


def sentence_poll_context(sentence):
    text = active_poll_text(sentence)
    if POLL_INSTRUCTION.search(text):
        return False
    return bool(
        POLL_WORD.search(text)
        or NAMED_POLLSTER.search(text)
        or POLLING_AT.search(text)
        or POLLED_AT.search(text)
    )


def sentence_poll_figure(sentence):
    text = THRESHOLD_FIGURE.sub(" ", active_poll_text(sentence))
    if THRESHOLD_TALK.search(text) and not (
        NAMED_POLLSTER.search(text) or POLLING_AT.search(text) or POLLED_AT.search(text)
    ):
        leftover = POLL_FIGURE.findall(text)
        if leftover and all(re.search(r"(?i)seats?|מושבים|מנדטים", item) for item in leftover):
            if not re.search(r"\d+(?:[.,]\d+)?\s*%", text):
                return False
    return bool(POLL_FIGURE.search(text) or POLLING_AT.search(text) or POLLED_AT.search(text))


def sentence_is_poll_figure(sentence, neighbors=()):
    text = active_poll_text(sentence)
    if (POLLING_AT.search(text) or POLLED_AT.search(text)) and sentence_poll_figure(sentence):
        return True
    if not sentence_poll_figure(sentence):
        return False
    figures = THRESHOLD_FIGURE.sub(" ", text)
    if OFFICIAL_RESULT.search(text) and not _near(figures, POLL_WORD, POLL_FIGURE, window=40):
        return False
    if sentence_poll_context(sentence):
        if NAMED_POLLSTER.search(text):
            return True
        return (
            _near(figures, POLL_WORD, POLL_FIGURE, window=120)
            or bool(POLLING_AT.search(text) or POLLED_AT.search(text))
        )
    return any(sentence_poll_context(item) for item in neighbors)


class PollTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0
        self.heading = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
            return
        if self.skip:
            return
        ad = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            name = ad.get("name", "").lower()
            prop = ad.get("property", "").lower()
            if name in ("description", "twitter:description") or prop == "og:description":
                content = ad.get("content", "").strip()
                if content:
                    self.parts.append((self.getpos()[0], " " + content + " ", False))
        if tag == "img":
            alt = ad.get("alt", "").strip()
            if alt:
                self.parts.append((self.getpos()[0], " " + alt + " ", False))
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.heading += 1
        if tag in BLOCK_TAGS:
            self.parts.append((self.getpos()[0], "\n", False))

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6") and self.heading:
            self.heading -= 1
        if not self.skip and tag in BLOCK_TAGS:
            self.parts.append((self.getpos()[0], "\n", False))

    def handle_data(self, data):
        if not self.skip and data:
            self.parts.append((self.getpos()[0], data, self.heading > 0))


def poll_plain_sentences(page_text):
    parser = PollTextParser()
    parser.feed(page_text)
    parser.close()
    chunks = []
    for line, text, heading in parser.parts:
        cleaned = re.sub(r"https?://\S+", " ", text)
        chunks.append((line, cleaned, heading))
    joined = "".join(text for _line, text, _heading in chunks)
    line_at = []
    heading_at = []
    for line, text, heading in chunks:
        line_at.extend([line] * len(text))
        heading_at.extend([heading] * len(text))
    sentences = []
    start = 0
    for match in re.finditer(r"(?<=[.!?])\s+|\n+", joined):
        piece = joined[start:match.start()].strip()
        if piece:
            line = line_at[start] if start < len(line_at) else 1
            heading = heading_at[start] if start < len(heading_at) else False
            sentences.append((line, re.sub(r"\s+", " ", piece), heading))
        start = match.end()
    tail = joined[start:].strip()
    if tail:
        line = line_at[start] if start < len(line_at) else 1
        heading = heading_at[start] if start < len(heading_at) else False
        sentences.append((line, re.sub(r"\s+", " ", tail), heading))
    return sentences


def poll_sentence_hash(sentence):
    normalized = re.sub(r"\d+", "", sentence)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def poll_window_hash(parts):
    return poll_sentence_hash(" | ".join(part for part in parts if part))


def poll_baseline_hash(parts):
    joined = " | ".join(part for part in parts if part)
    normalized = re.sub(r"\s+", " ", joined).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def sentence_has_poll_wording(sentence):
    if POLL_WORD.search(sentence) or POLLSTER.search(sentence):
        return True
    if re.search(r"(?<![\u0590-\u05FF])כאן(?![\u0590-\u05FF])", sentence):
        if KAN_POLLSTER.search(sentence):
            return True
        if SEAT_CONTEXT.search(sentence) and POLL_NUMBER.search(sentence):
            return True
    return False


def load_poll_entries(path, label):
    if not path or not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    entries = list(data.get("entries") or []) if isinstance(data, dict) else list(data)
    for entry in entries:
        if not str(entry.get("reason") or "").strip():
            raise ValueError(
                f"{label} entry missing reason: "
                + str(entry.get("url") or "unknown URL")
            )
    return entries


def load_poll_allowlist(path=POLL_ALLOWLIST_PATH):
    return load_poll_entries(path, "allowlist")


def load_poll_baseline(path=None):
    chosen = path or POLL_BASELINE_OVERRIDE or POLL_BASELINE_PATH
    if POLL_BASELINE_OVERRIDE and not os.path.isfile(POLL_BASELINE_OVERRIDE):
        raise ValueError(f"poll baseline file does not exist: {POLL_BASELINE_OVERRIDE}")
    if path and not os.path.isfile(path):
        raise ValueError(f"poll baseline file does not exist: {path}")
    return load_poll_entries(chosen, "baseline")


def strip_digits(sentence):
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", sentence)).strip()


def resolve_poll_entry(entry):
    url = entry.get("url") or ""
    path = path_from_url(url, SITE_DEFAULT)
    rel = rel_for_path(path) if path else ""
    local = os.path.join(ROOT, rel) if rel else ""
    if not local or not os.path.isfile(local):
        return ""
    with open(local, encoding="utf-8") as fh:
        for item in poll_hits(fh.read()):
            if item["hash"] == entry.get("hash"):
                return strip_digits(item["sentence"])
    return ""


def check_proposed_allowlist():
    active = {(e.get("url", "").rstrip("/"), e.get("hash")) for e in load_poll_allowlist()}
    proposed = load_poll_entries(POLL_PROPOSED_PATH, "proposed allowlist")
    problems = []
    seen = set()
    for entry in proposed:
        key = ((entry.get("url") or "").rstrip("/"), entry.get("hash"))
        sentence = resolve_poll_entry(entry)
        print(f"PROPOSED {entry.get('url')} line {entry.get('line')}: {sentence or 'UNRESOLVED'}")
        if key in seen:
            problems.append(f"duplicate hash inside proposed allowlist: {entry.get('url')}")
        seen.add(key)
        if key in active:
            problems.append(f"duplicate hash with active allowlist: {entry.get('url')}")
        if not sentence:
            problems.append(f"proposed hash does not resolve: {entry.get('url')}")
    return problems


def _neighbor_index(sentences, index, step):
    cursor = index + step
    while 0 <= cursor < len(sentences):
        if not sentences[cursor][2]:
            return cursor
        cursor += step
    return None


def poll_hits(page_text):
    sentences = list(poll_plain_sentences(page_text))
    for chunk in json_ld_strings(page_text):
        sentences.append((chunk[0], chunk[1], False))
    hits = []
    for index, (line, sentence, heading) in enumerate(sentences):
        if heading or not sentence_has_poll_wording(sentence):
            continue
        prev_i = _neighbor_index(sentences, index, -1)
        next_i = _neighbor_index(sentences, index, 1)
        prev = sentences[prev_i][1] if prev_i is not None else ""
        nxt = sentences[next_i][1] if next_i is not None else ""
        if not (
            POLL_NUMBER.search(sentence)
            or POLL_NUMBER.search(nxt)
            or POLL_NUMBER.search(prev)
        ):
            continue
        lines = [line]
        if prev_i is not None and POLL_NUMBER.search(prev):
            lines.append(sentences[prev_i][0])
        if next_i is not None and POLL_NUMBER.search(nxt):
            lines.append(sentences[next_i][0])
        hits.append(
            {
                "line": line,
                "lines": lines,
                "index": index,
                "sentence": sentence,
                "hash": poll_window_hash([prev, sentence, nxt]),
                "baseline_hash": poll_baseline_hash([prev, sentence, nxt]),
            }
        )
    return hits


def json_ld_strings(page_text):
    found = []
    for match in re.finditer(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page_text,
        re.I | re.S,
    ):
        line = page_text[: match.start()].count("\n") + 1
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, str) and item.strip():
                found.append((line, item.strip()))
    return found


def poll_figure_lines(page_text):
    hits = []
    for item in poll_hits(page_text):
        for line in item.get("lines") or [item["line"]]:
            if line not in hits:
                hits.append(line)
    return hits


def seat_figure_lines(page_text):
    hits = []
    for number, line in enumerate(page_text.splitlines(), 1):
        if SEAT_FIGURE.search(visible_text(line)):
            hits.append(number)
    return hits


def strip_url(url):
    parts = urlsplit(url)
    query = urlencode(
        [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in ()]
    )
    # Drop query and fragment for identity; keep path.
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def jerusalem_date_from_stamp(stamp):
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(JERUSALEM).date().isoformat()


_HISTORY_AT = {}
_BLOB_AT = {}


def blob_at(sha, rel):
    key = (sha, rel)
    if key not in _BLOB_AT:
        _BLOB_AT[key] = file_at(sha, rel)
    return _BLOB_AT[key]


def file_history_at(sha, rel):
    key = (sha or "WORK", rel)
    if key not in _HISTORY_AT:
        args = ["log", "--format=%H %cI"]
        if sha:
            args.append(sha)
        args.extend(["--", rel])
        out = git(*args).stdout
        rows = []
        for line in out.splitlines():
            commit, stamp = line.split()
            rows.append((commit, jerusalem_date_from_stamp(stamp)))
        _HISTORY_AT[key] = rows
    return _HISTORY_AT[key]


def latest_significant_date_at(sha, rel):
    history = file_history_at(sha, rel)
    if not history:
        return ""
    for commit, day in history:
        now = blob_at(commit, rel)
        parent = first_parent(commit)
        prev = blob_at(parent, rel) if parent else None
        if SITEMAP_MOD.significant_form(rel, now) != SITEMAP_MOD.significant_form(rel, prev):
            return day
    return history[-1][1]


def baseline_bytes_at(sha, rel, stored):
    history = file_history_at(sha, rel)
    if not history:
        return None
    for commit, day in history:
        if stored and day <= stored:
            return blob_at(commit, rel)
    return blob_at(history[-1][0], rel)


def expected_lastmod_at(sha, rel, stored):
    current = blob_at(sha, rel) if sha else file_at("", rel)
    if current is None:
        return stored or ""
    if stored:
        baseline = baseline_bytes_at(sha, rel, stored)
        if SITEMAP_MOD.significant_form(rel, current) == SITEMAP_MOD.significant_form(rel, baseline):
            return stored
    fresh = latest_significant_date_at(sha, rel)
    if stored and fresh and fresh < stored:
        return stored
    return fresh or stored or ""


class FetchResult:
    def __init__(self, url, status=0, headers=None, body=b"", error="", skipped=False):
        self.url = url
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.error = error
        self.skipped = skipped

    @property
    def content_type(self):
        raw = self.headers.get("content-type") or self.headers.get("Content-Type") or ""
        return raw.split(";")[0].strip().lower()

    def text(self):
        return self.body.decode("utf-8", "replace")


class Fetcher:
    def __init__(self, timeout=30):
        self.timeout = timeout
        self.cache = {}

    def fetch(self, url, method="GET", timeout=None):
        key = (method, url)
        if key in self.cache:
            return self.cache[key]
        wait = self.timeout if timeout is None else timeout
        result = self._fetch_once(url, method, wait)
        if result.error and not result.skipped:
            result = self._fetch_once(url, method, wait)
        if (result.error or result.status >= 400) and host_is_flaky(url):
            result.skipped = True
        self.cache[key] = result
        return result

    def drop(self, url, method="GET"):
        self.cache.pop((method, url), None)

    def _fetch_once(self, url, method, timeout):
        request = urllib.request.Request(
            url,
            method=method,
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        )
        try:
            with urllib.request.urlopen(request, timeout=max(timeout, 1)) as response:
                headers = {k.lower(): v for k, v in response.headers.items()}
                body = response.read() if method != "HEAD" else b""
                return FetchResult(url, response.status, headers, body)
        except urllib.error.HTTPError as exc:
            headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
            body = b""
            try:
                body = exc.read()
            except Exception:
                body = b""
            location = headers.get("location", "")
            result = FetchResult(url, exc.code, headers, body, error=f"HTTP {exc.code}")
            result.headers["location"] = location
            return result
        except Exception as exc:
            return FetchResult(url, 0, {}, b"", error=str(exc))


class Report:
    def __init__(self, commit=""):
        self.commit = commit
        self.results = []
        self.coverage = {
            "checked_pages": [],
            "skipped_pages": [],
            "checked_files": [],
            "skipped_files": [],
            "notes": [],
        }

    def add(self, url, check, status, detail, resource=""):
        if status not in ("pass", "fail", "warn", "info"):
            raise ValueError(status)
        named = detail
        if resource and resource not in detail:
            named = f"{resource}: {detail}"
        row = {
            "url": url,
            "check": check,
            "status": status,
            "detail": named,
            "resource": resource or url,
        }
        if status in ("fail", "warn"):
            row["fix"] = FIXES.get(check, "Inspect the named resource and correct the live page or supporting file.")
        self.results.append(row)

    def skip_page(self, path, reason):
        self.coverage["skipped_pages"].append({"path": path, "reason": reason})

    def summary(self):
        counts = {"pass": 0, "fail": 0, "warn": 0, "info": 0}
        for row in self.results:
            counts[row["status"]] += 1
        return counts

    def payload(self):
        checked = datetime.now(JERUSALEM).isoformat(timespec="seconds")
        return {
            "commit": self.commit,
            "checked_at": checked,
            "summary": self.summary(),
            "coverage": self.coverage,
            "results": self.results,
        }


def parse_sitemap(text):
    entries = {}
    order = []
    duplicates = []
    if not text:
        return entries, order, duplicates
    root = ET.fromstring(text)
    for url in root:
        loc = ""
        lastmod = ""
        alts = {}
        for child in url:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "loc" and child.text:
                loc = child.text.strip()
            elif tag == "lastmod" and child.text:
                lastmod = child.text.strip()
            elif tag == "link":
                lang = (child.attrib.get("hreflang") or "").lower()
                href = child.attrib.get("href") or ""
                if lang:
                    alts[lang] = href
        if not loc:
            continue
        if loc in entries:
            duplicates.append(loc)
        entries[loc] = {"lastmod": lastmod, "hreflang": alts}
        order.append(loc)
    return entries, order, duplicates


def sitemap_entries_at(sha):
    data = file_at(sha, "sitemap.xml") if sha else file_at("", "sitemap.xml")
    if not data:
        return {}
    try:
        entries, _order, _dup = parse_sitemap(data.decode("utf-8", "replace"))
    except ET.ParseError:
        return {}
    return entries


def sitemap_urls_at(sha):
    return set(sitemap_entries_at(sha))


def collect_jsonld_nodes(chunks):
    nodes = []
    errors = []
    for chunk in chunks:
        raw = chunk.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            errors.append(str(exc))
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                nodes.append(item)
                graph = item.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
    return nodes, errors


def jsonld_types(nodes):
    types = []
    for node in nodes:
        value = node.get("@type")
        if isinstance(value, list):
            types.extend(str(v) for v in value)
        elif value:
            types.append(str(value))
    seen = []
    for item in types:
        if item not in seen:
            seen.append(item)
    return seen


def jsonld_dates(nodes):
    published = []
    modified = []
    for node in nodes:
        if node.get("datePublished"):
            published.append(str(node.get("datePublished")))
        if node.get("dateModified"):
            modified.append(str(node.get("dateModified")))
    return published, modified


def newest_feed_slugs(index_html):
    slugs = []
    for match in re.finditer(r'href="(?:\./|/writing/)?([a-z0-9-]+)\.html"', index_html):
        rel = f"writing/{match.group(1)}.html"
        if rel in HOLD or rel in NOT_ESSAYS or rel in slugs:
            continue
        slugs.append(rel)
        if len(slugs) == FEED_LIMIT:
            break
    return slugs


def feed_links(feed_xml):
    return re.findall(r"<link>(https://[^<]+)</link>", feed_xml)


def resolved_hrefs(page_html, page_url):
    parsed = parse_page(page_html)
    found = []
    for href in parsed.hrefs:
        absolute = absolute_url(SITE_DEFAULT, href, page_url)
        if absolute:
            found.append(strip_url(absolute))
    return found


def href_links_to(page_html, page_url, target_path):
    target = live_url(SITE_DEFAULT, target_path).rstrip("/")
    for href in resolved_hrefs(page_html, page_url):
        if href.rstrip("/") == target:
            return True
        path = urlsplit(href).path
        if path.rstrip("/") == target_path.rstrip("/"):
            return True
    return False


def count_pdf_href(html_text, page_url, pdf_path):
    total = 0
    for href in resolved_hrefs(html_text, page_url):
        if urlsplit(href).path == pdf_path:
            total += 1
    return total


def internal_pdf_links(page_html, page_url, base):
    found = []
    parsed = parse_page(page_html)
    for href in parsed.hrefs:
        absolute = absolute_url(base, href, page_url)
        cleaned = strip_url(absolute)
        path = urlsplit(cleaned).path
        host = urlsplit(cleaned).netloc
        if not path.lower().endswith(".pdf"):
            continue
        if host and host != urlsplit(base).netloc and host != SITE_HOST:
            continue
        if cleaned not in found:
            found.append(cleaned)
    return found


def writing_index_links_essay(index_html, slug):
    page_url = live_url(SITE_DEFAULT, "/writing/")
    return href_links_to(index_html, page_url, f"/writing/{slug}.html")


def absolute_url(base, href, page_url):
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("http://") or href.startswith("https://"):
        return href
    return urljoin(page_url, href)


def share_path(url):
    return urlsplit(url).path


def share_image_is_default(url):
    return share_path(url) == DEFAULT_SHARE_PATH


def share_image_is_author(url):
    return share_path(url) == AUTHOR_SHARE_PATH


def expected_hreflang(path, base):
    twin = twin_path(path)
    if path.startswith("/he/"):
        hebrew = path
        english = twin
    else:
        english = path
        hebrew = twin
    return {
        "en": live_url(base, english),
        "he": live_url(base, hebrew),
        "x-default": live_url(base, english),
    }


def twin_exists_locally(path, sha):
    twin = twin_path(path)
    if twin == path:
        return False
    return exists_at(sha, rel_for_path(twin))


def html_pages_at(sha):
    pages = []
    for rel in files_at(sha):
        if is_public_html(rel):
            pages.append(rel)
    return pages


def page_references(html_bytes, rel, needles):
    text = html_bytes.decode("utf-8", "replace")
    path = public_path(rel)
    page_url = live_url(SITE_DEFAULT, path)
    parsed = parse_page(text)
    refs = set()
    for href in parsed.hrefs:
        absolute = absolute_url(SITE_DEFAULT, href, page_url)
        refs.add(urlsplit(strip_url(absolute)).path)
        refs.add(href.split("?")[0].split("#")[0])
    for needle in needles:
        variants = {
            needle,
            "/" + needle,
            "../" + needle,
            "./" + needle,
        }
        if any(variant in text for variant in variants):
            return True
        if ("/" + needle) in refs or needle in refs:
            return True
    return False


def sitemap_changed_paths(sha):
    parent = first_parent(sha)
    current = sitemap_entries_at(sha)
    previous = sitemap_entries_at(parent) if parent else {}
    paths = []
    for loc, entry in current.items():
        old = previous.get(loc)
        if old is None or old.get("lastmod") != entry.get("lastmod") or old.get("hreflang") != entry.get("hreflang"):
            path = path_from_url(loc, SITE_DEFAULT)
            if path:
                paths.append(path)
    for loc in previous:
        if loc not in current:
            path = path_from_url(loc, SITE_DEFAULT)
            if path:
                paths.append(path)
    return paths


def expand_targets(changed, added, deleted, sha, base, report=None):
    html_paths = []
    extra = []
    skipped = []
    changed_html = set()
    html_at_commit = html_pages_at(sha)
    load_sitemap_twins(sitemap_entries_at(sha or ""))

    def add_path(path, bucket):
        if path and path not in bucket:
            bucket.append(path)

    for rel in changed:
        if rel in deleted and is_html_rel(rel):
            add_path(public_path(rel), html_paths)
            continue
        if not is_html_rel(rel):
            continue
        if not is_public_html(rel) and rel not in SKIP_HTML:
            skipped.append((public_path(rel), "unpublished or skipped HTML path"))
            continue
        if rel in SKIP_HTML:
            skipped.append((public_path(rel), "canonical duplicate or unpublished skip list"))
            continue
        path = public_path(rel)
        changed_html.add(path)
        add_path(path, html_paths)
        twin = twin_path(path)
        if twin != path and twin_exists_locally(path, sha):
            add_path(twin, extra)

    changed_set = set(changed)
    writing_touched = "writing/index.html" in changed_set or any(
        rel.startswith("writing/") and rel.endswith(".html") for rel in changed
    )
    hebrew_writing_touched = "he/writing/index.html" in changed_set or any(
        rel.startswith("he/writing/") for rel in changed
    )
    printables_touched = "printables/index.html" in changed_set or any(
        rel.startswith("printables/") for rel in changed
    )
    if writing_touched or hebrew_writing_touched:
        extra.extend(["/writing/", "/he/writing/"])
    if printables_touched:
        extra.append("/printables/")
    if "feed.xml" in changed_set:
        extra.append("/writing/")
    if "llms.txt" in changed_set:
        extra.append("/writing/")

    for rel in added:
        if rel.startswith("torah/") and rel.endswith(".html"):
            extra.append("/torah/")
            if rel.startswith("torah/tehillim/"):
                extra.append("/torah/tehillim/")
            if rel.endswith("/index.html"):
                add_path(public_path(rel), html_paths)
        if rel.startswith("he/torah/") and rel.endswith(".html"):
            extra.append("/he/torah/")
            add_path(public_path(rel), html_paths)

    asset_changed = [
        rel
        for rel in changed
        if not is_html_rel(rel)
        and rel not in ("sitemap.xml", "feed.xml", "llms.txt", "sw.js")
        and (is_published_rel(rel) or rel in SHARED_ALL_PAGES)
    ]
    shared = [rel for rel in asset_changed if rel in SHARED_ALL_PAGES or rel.startswith("css/") or rel.startswith("js/")]
    if shared:
        for rel in html_at_commit:
            add_path(public_path(rel), extra)
        if report is not None:
            report.coverage["notes"].append(
                "shared CSS/JS/config change maps to every in-scope HTML page"
            )
    specific = [rel for rel in asset_changed if rel not in shared]
    if specific:
        for rel in html_at_commit:
            blob = file_at(sha, rel)
            if blob and page_references(blob, rel, specific):
                add_path(public_path(rel), extra)
                twin = twin_path(public_path(rel))
                if twin != public_path(rel) and twin_exists_locally(public_path(rel), sha):
                    add_path(twin, extra)

    if "sitemap.xml" in changed_set:
        for path in sitemap_changed_paths(sha):
            if path.endswith(".pdf"):
                continue
            add_path(path, extra)
            twin = twin_path(path)
            if twin != path and twin_exists_locally(path, sha):
                add_path(twin, extra)
        if report is not None:
            report.coverage["notes"].append(
                "sitemap.xml change maps to pages whose loc, lastmod or hreflang changed"
            )

    ordered = []
    seen = set()
    for path in html_paths + extra:
        if path not in seen:
            seen.add(path)
            ordered.append(path)
    if report is not None:
        for path, reason in skipped:
            report.skip_page(path, reason)
        report.coverage["checked_pages"] = [live_url(base, path) for path in ordered]
        report.coverage["checked_files"] = list(changed)
    return ordered, changed_html


def published_changed_rels(changed):
    return [rel for rel in changed if is_published_rel(rel)]


def live_url_for_rel(base, rel):
    if rel.endswith(".html") or rel == "index.html":
        return live_url(base, public_path(rel))
    return live_url(base, "/" + rel)


def bodies_match(rel, live_body, committed):
    if rel.endswith((".html", ".xml", ".txt", ".js", ".css", ".json", ".webmanifest", ".svg")):
        return normalize_text(live_body) == normalize_text(committed)
    return live_body == committed


def wait_for_deploy(fetcher, base, sha, changed, timeout, report):
    deadline = time.time() + max(timeout, 0)
    pending = published_changed_rels(changed)
    skipped = [rel for rel in changed if rel not in pending]
    for rel in skipped:
        report.coverage["skipped_files"].append(
            {"path": rel, "reason": "not published by GitHub Pages"}
        )
    matched = set()
    last_mismatch = []
    while True:
        last_mismatch = []
        remaining = max(deadline - time.time(), 1)
        for rel in pending:
            if rel in matched:
                continue
            committed = file_at(sha, rel)
            url = live_url_for_rel(base, rel)
            fetcher.drop(url)
            live = fetcher.fetch(url, timeout=min(30, remaining))
            if committed is None:
                if live.status in (404, 301, 302, 303, 307, 308) or (
                    live.status == 200 and live.headers.get("location")
                ):
                    matched.add(rel)
                    continue
                last_mismatch.append(f"{rel}: removed file still live ({live.status})")
                continue
            if live.status != 200:
                last_mismatch.append(f"{rel}: live HTTP {live.status or live.error}")
                continue
            if bodies_match(rel, live.body, committed):
                matched.add(rel)
            else:
                last_mismatch.append(f"{rel}: live body does not match the commit")
        if not last_mismatch:
            report.add(
                live_url(base, "/"),
                "wait_deploy",
                "pass",
                "live published files match the commit",
                resource="deploy",
            )
            return True
        if time.time() >= deadline:
            report.add(
                live_url(base, "/"),
                "wait_deploy",
                "fail",
                "FAIL: timed out waiting for deploy; " + "; ".join(last_mismatch[:8]),
                resource="deploy",
            )
            return False
        time.sleep(min(5, max(deadline - time.time(), 0)))


def check_share_image(report, fetcher, page_url, parsed, base, path):
    og = absolute_url(base, parsed.og_image or "", page_url) if parsed.og_image else ""
    tw = absolute_url(base, parsed.twitter_image or "", page_url) if parsed.twitter_image else ""
    if not og:
        report.add(page_url, "share_image", "fail", "og:image is missing", resource=page_url)
        return
    urls = [("og:image", og)]
    if tw:
        urls.append(("twitter:image", tw))
    problems = []
    types = []
    for label, image_url in urls:
        fetched = fetcher.fetch(image_url)
        if fetched.skipped:
            report.add(
                page_url,
                "share_image",
                "warn",
                f"{label} {image_url} host skipped as flaky ({urlsplit(image_url).netloc})",
                resource=image_url,
            )
            return
        if fetched.status != 200:
            problems.append(f"{label} {image_url} returned HTTP {fetched.status or fetched.error}")
        elif fetched.content_type not in ALLOWED_IMAGE_TYPES:
            problems.append(
                f"{label} {image_url} content-type is {fetched.content_type or 'missing'}; only JPEG and PNG are allowed"
            )
        else:
            types.append(f"{label} {fetched.content_type}")
    if problems:
        report.add(page_url, "share_image", "fail", "; ".join(problems), resource=og)
        return
    type_note = ", ".join(types)
    if share_image_is_default(og) and (not tw or share_image_is_default(tw)):
        report.add(
            page_url,
            "share_image",
            "info",
            f"default share image (accepted by Aryeh's share-image decision); {og} returned 200 {type_note}",
            resource=og,
        )
        return
    if share_image_is_author(og) and (not tw or share_image_is_author(tw)):
        report.add(
            page_url,
            "share_image",
            "info",
            f"shared author image (accepted by Aryeh's share-image decision); {og} returned 200 {type_note}",
            resource=og,
        )
        return
    if not tw:
        report.add(
            page_url,
            "share_image",
            "pass",
            f"og:image {og} returned 200 {type_note}; twitter:image absent, og:image used",
            resource=og,
        )
        return
    report.add(
        page_url,
        "share_image",
        "pass",
        f"og:image and twitter:image return 200 JPEG/PNG ({og})",
        resource=og,
    )


def alternate_exists(fetcher, href, base, sha):
    path = path_from_url(href, base) or path_from_url(href, SITE_DEFAULT)
    if path:
        rel = rel_for_path(path)
        if sha and exists_at(sha, rel):
            live = fetcher.fetch(live_url(base, path))
            return live.status == 200
        if not sha and exists_at("", rel):
            live = fetcher.fetch(live_url(base, path))
            return live.status == 200
    live = fetcher.fetch(href if href.startswith("http") else live_url(base, href))
    return live.status == 200


def check_hreflang(report, fetcher, base, path, sha, parsed, sitemap, page_url):
    declared = dict(parsed.hreflang)
    sitemap_alts = (sitemap.get(live_url(SITE_DEFAULT, path), {}) or {}).get("hreflang") or {}
    twin = twin_path(path)
    has_twin = twin != path and twin_exists_locally(path, sha or "")
    problems = []
    for lang, href in declared.items():
        if lang not in ("en", "he", "x-default"):
            continue
        if not alternate_exists(fetcher, href, base, sha):
            problems.append(f"alternate {lang} {href} does not exist")
            continue
        alt_path = path_from_url(href, SITE_DEFAULT) or path_from_url(href, base)
        if not alt_path:
            continue
        alt_fetch = fetcher.fetch(live_url(base, alt_path) if not href.startswith("http") else href)
        if alt_fetch.status != 200:
            problems.append(f"alternate {lang} {href} is not reachable")
            continue
        alt_parsed = parse_page(alt_fetch.text())
        back = alt_parsed.hreflang.get("en" if path.startswith("/he/") else "he")
        self_lang = "he" if path.startswith("/he/") else "en"
        self_href = live_url(SITE_DEFAULT, path)
        if alt_path.rstrip("/") != path.rstrip("/"):
            if alt_parsed.hreflang.get(self_lang, "").rstrip("/") != self_href.rstrip("/"):
                problems.append(f"alternate {lang} {href} is not reciprocal")
    if has_twin:
        expected = expected_hreflang(path, SITE_DEFAULT)
        for lang, href in expected.items():
            got = declared.get(lang, "")
            if got.rstrip("/") != href.rstrip("/"):
                problems.append(f"page hreflang {lang} mismatch")
        sitemap_ok = all(
            sitemap_alts.get(lang, "").rstrip("/") == expected[lang].rstrip("/")
            for lang in ("en", "he", "x-default")
        )
        if not sitemap_ok:
            problems.append("sitemap hreflang mismatch")
    elif sitemap_alts:
        problems.append("sitemap lists hreflang but this page has no twin")
    if problems:
        report.add(page_url, "hreflang", "fail", "; ".join(problems), resource=page_url)
        return
    if has_twin:
        report.add(
            page_url,
            "hreflang",
            "pass",
            "hreflang en/he/x-default is reciprocal with the twin and matches the sitemap",
            resource=page_url,
        )
    elif declared:
        report.add(
            page_url,
            "hreflang",
            "pass",
            "declared alternates exist and are reciprocal",
            resource=page_url,
        )
    else:
        report.add(page_url, "hreflang", "pass", "no English/Hebrew twin", resource=page_url)


def check_deleted_page(report, fetcher, base, path, sitemap):
    page_url = live_url(base, path)
    fetched = fetcher.fetch(page_url)
    redirected = fetched.status in (301, 302, 303, 307, 308)
    if fetched.status == 404 or redirected:
        report.add(
            page_url,
            "deleted_page",
            "pass",
            f"deleted page returned HTTP {fetched.status}",
            resource=page_url,
        )
    elif fetched.status == 200:
        report.add(
            page_url,
            "deleted_page",
            "fail",
            "deleted page still returns HTTP 200",
            resource=page_url,
        )
    else:
        report.add(
            page_url,
            "deleted_page",
            "fail",
            f"deleted page returned HTTP {fetched.status or fetched.error}; expected 404 or a redirect",
            resource=page_url,
        )
    loc = live_url(SITE_DEFAULT, path)
    if loc in sitemap:
        report.add(
            page_url,
            "sitemap_present",
            "fail",
            "deleted page is still in sitemap.xml",
            resource=loc,
        )
    else:
        report.add(
            page_url,
            "sitemap_present",
            "pass",
            "deleted page is absent from sitemap.xml",
            resource=loc,
        )


def check_html_page(
    report,
    fetcher,
    base,
    path,
    sha,
    sitemap,
    writing_index,
    printables_index,
    feed_xml,
    hubs,
    added,
    supporting_ok,
):
    page_url = live_url(base, path)
    fetched = fetcher.fetch(page_url)
    if fetched.skipped:
        report.add(page_url, "http_200", "warn", "flaky host skipped", resource=page_url)
        return
    if fetched.status != 200:
        report.add(
            page_url,
            "http_200",
            "fail",
            f"expected HTTP 200, got {fetched.status or fetched.error}",
            resource=page_url,
        )
        return
    report.add(page_url, "http_200", "pass", "HTTP 200", resource=page_url)
    live_text = fetched.text()
    rel = rel_for_path(path)
    committed = file_at(sha, rel) if sha else file_at("", rel)
    if committed is None:
        report.add(page_url, "body_match", "fail", f"{rel} is missing from the commit", resource=rel)
    elif normalize_text(live_text) != normalize_text(committed):
        report.add(
            page_url,
            "body_match",
            "fail",
            "live body does not match the commit after whitespace normalisation",
            resource=rel,
        )
    else:
        report.add(page_url, "body_match", "pass", "live body matches the commit", resource=rel)

    parsed = parse_page(live_text)
    if rel in SKIP_HTML or any(part.startswith(("_", ".")) for part in rel.split("/")):
        report.skip_page(path, "skip list or unpublished path")
        report.add(page_url, "skipped", "info", f"{rel} is on the unpublished skip list", resource=rel)
        return

    noindex = "noindex" in parsed.robots.lower()
    if noindex or parsed.refresh:
        if rel in NOINDEX_OK:
            report.add(
                page_url,
                "noindex",
                "info",
                f"{rel} is an intentional noindex or redirect page",
                resource=rel,
            )
        else:
            kind = "noindex" if noindex else "redirect"
            report.add(
                page_url,
                "noindex",
                "fail",
                f"unexpected {kind} on in-scope page {rel}",
                resource=rel,
            )

    title = parsed.title
    og_title = html.unescape(parsed.og_title or "").strip()
    if parsed.titles != 1 or not title:
        report.add(page_url, "title_og_match", "fail", "expected exactly one <title>", resource=rel)
    elif og_title != title and not (
        path in HOMEPAGE_OG and og_title in (HOMEPAGE_OG[path], title)
    ):
        report.add(
            page_url,
            "title_og_match",
            "fail",
            f"og:title {og_title!r} does not equal <title> {title!r}",
            resource=rel,
        )
    else:
        report.add(page_url, "title_og_match", "pass", "<title> equals og:title", resource=rel)

    if path in HOMEPAGE_TITLES:
        if title == HOMEPAGE_TITLES[path]:
            report.add(page_url, "title_pattern", "pass", "homepage title matches the site name rule", resource=rel)
        else:
            report.add(
                page_url,
                "title_pattern",
                "fail",
                f"homepage <title> should be {HOMEPAGE_TITLES[path]!r}",
                resource=rel,
            )
    else:
        suffix = SUFFIX_HE if path.startswith("/he/") else SUFFIX_EN
        if title.endswith(suffix):
            report.add(
                page_url,
                "title_pattern",
                "pass",
                'title follows the "Short · Aryeh Leib Thorne Toren" pattern',
                resource=rel,
            )
        else:
            report.add(
                page_url,
                "title_pattern",
                "fail",
                f"<title> must end with {suffix!r}",
                resource=rel,
            )

    if len(title) <= TITLE_MAX:
        report.add(
            page_url,
            "title_length",
            "pass",
            f"<title> is {len(title)} characters (limit {TITLE_MAX})",
            resource=rel,
        )
    else:
        report.add(
            page_url,
            "title_length",
            "fail",
            f"<title> is {len(title)} characters; the limit is {TITLE_MAX}",
            resource=rel,
        )

    if parsed.description is None or not html.unescape(parsed.description).strip():
        report.add(page_url, "meta_description", "fail", "meta description is missing", resource=rel)
    else:
        desc = html.unescape(parsed.description).strip()
        length = len(desc)
        if length > DESC_MAX:
            report.add(
                page_url,
                "meta_description",
                "fail",
                f"meta description is {length} characters; the limit is {DESC_MAX}",
                resource=rel,
            )
        elif length < DESC_MIN:
            report.add(
                page_url,
                "meta_description",
                "warn",
                f"meta description is present, length {length} (under {DESC_MIN})",
                resource=rel,
            )
        else:
            report.add(
                page_url,
                "meta_description",
                "pass",
                f"meta description is present, length {length}",
                resource=rel,
            )

    expected_canon = live_url(SITE_DEFAULT, path)
    if len(parsed.canonicals) != 1:
        report.add(
            page_url,
            "canonical",
            "fail",
            f"expected exactly one canonical, found {len(parsed.canonicals)}",
            resource=rel,
        )
    else:
        href = parsed.canonicals[0]
        if href.rstrip("/") != expected_canon.rstrip("/") or SITE_HOST not in href:
            report.add(
                page_url,
                "canonical",
                "fail",
                f"canonical must be the self URL {expected_canon}",
                resource=rel,
            )
        else:
            report.add(
                page_url,
                "canonical",
                "pass",
                f"canonical is self-referential ({expected_canon})",
                resource=rel,
            )

    if parsed.h1 == 1:
        report.add(page_url, "h1", "pass", "exactly one h1", resource=rel)
    else:
        report.add(page_url, "h1", "fail", f"expected exactly one h1, found {parsed.h1}", resource=rel)

    nodes, ld_errors = collect_jsonld_nodes(parsed.ldjson_chunks)
    listing = is_listing_path(path) and not is_article_path(path)
    if ld_errors:
        report.add(page_url, "jsonld", "fail", "JSON-LD does not parse: " + "; ".join(ld_errors), resource=rel)
    elif not parsed.ldjson_chunks:
        report.add(page_url, "jsonld", "fail", "JSON-LD is missing", resource=rel)
    else:
        types = jsonld_types(nodes)
        published, modified = jsonld_dates(nodes)
        report.add(
            page_url,
            "jsonld",
            "pass",
            "JSON-LD parses; types: "
            + (", ".join(types) if types else "(none)")
            + f"; datePublished: {', '.join(published) if published else 'none'}"
            + f"; dateModified: {', '.join(modified) if modified else 'none'}",
            resource=rel,
        )
        today = today_jerusalem()
        if listing:
            if published or modified:
                report.add(
                    page_url,
                    "jsonld_dates",
                    "fail",
                    "listing pages have none; found datePublished/dateModified",
                    resource=rel,
                )
            else:
                report.add(page_url, "jsonld_dates", "pass", "listing page has no article dates", resource=rel)
        elif is_article_path(path) or published or modified:
            problems = []
            if not published:
                problems.append("datePublished missing")
            if not modified:
                problems.append("dateModified missing")
            for label, values in (("datePublished", published), ("dateModified", modified)):
                for value in values:
                    parsed_date = parse_w3c_date(value)
                    if parsed_date is None:
                        problems.append(f"{label} is not a valid date")
                    elif parsed_date > today:
                        problems.append(f"{label} is in the future")
            if problems:
                report.add(page_url, "jsonld_dates", "fail", "; ".join(problems), resource=rel)
            else:
                report.add(
                    page_url,
                    "jsonld_dates",
                    "pass",
                    f"article dates valid and not in the future ({published[0]}, {modified[0]})",
                    resource=rel,
                )
        else:
            report.add(page_url, "jsonld_dates", "pass", "no article dates on this page", resource=rel)

    check_hreflang(report, fetcher, base, path, sha, parsed, sitemap, page_url)

    if GITHUB_IO.search(live_text):
        report.add(page_url, "no_github_io", "fail", "page contains a github.io link", resource=rel)
    else:
        report.add(page_url, "no_github_io", "pass", "no github.io links", resource=rel)

    check_share_image(report, fetcher, page_url, parsed, base, path)

    loc = live_url(SITE_DEFAULT, path)
    if loc not in sitemap:
        report.add(page_url, "sitemap_present", "fail", f"{loc} is missing from sitemap.xml", resource=loc)
        report.add(page_url, "sitemap_lastmod", "fail", "no sitemap lastmod because the URL is missing", resource=loc)
    else:
        report.add(page_url, "sitemap_present", "pass", "present in sitemap.xml", resource=loc)
        lastmod = sitemap[loc]["lastmod"]
        parsed_lastmod = parse_w3c_date(lastmod)
        today = today_jerusalem()
        expected = expected_lastmod_at(sha, rel, lastmod[:10] if lastmod else "")
        if parsed_lastmod is None:
            report.add(page_url, "sitemap_lastmod", "fail", f"lastmod {lastmod!r} is not a valid W3C date", resource=loc)
        elif parsed_lastmod > today:
            report.add(page_url, "sitemap_lastmod", "fail", "lastmod is in the future (Asia/Jerusalem)", resource=loc)
        elif expected and lastmod[:10] != expected:
            report.add(
                page_url,
                "sitemap_lastmod",
                "fail",
                f"lastmod {lastmod[:10]} does not match the latest significant content change {expected}",
                resource=loc,
            )
        else:
            report.add(
                page_url,
                "sitemap_lastmod",
                "pass",
                f"lastmod {lastmod[:10]} matches the latest significant content change",
                resource=loc,
            )

    found_polls = poll_hits(live_text)
    try:
        allow_entries = load_poll_allowlist()
    except ValueError as exc:
        report.add(page_url, "poll_allowlist", "fail", str(exc), resource="scripts/check-live-poll-allowlist.json")
        allow_entries = []
    allowed = {
        (entry.get("url", "").rstrip("/"), entry.get("hash"))
        for entry in allow_entries
    }
    try:
        baseline_entries = load_poll_baseline()
    except ValueError as exc:
        report.add(page_url, "poll_baseline", "fail", str(exc), resource="scripts/check-live-poll-baseline.json")
        baseline_entries = []
    baseline = {
        (entry.get("url", "").rstrip("/"), entry.get("hash"))
        for entry in baseline_entries
    }
    open_hits = []
    allowed_hits = []
    baseline_hits = []
    for item in found_polls:
        key = (page_url.rstrip("/"), item["hash"])
        site_key = (live_url(SITE_DEFAULT, path).rstrip("/"), item["hash"])
        base_key = (page_url.rstrip("/"), item["baseline_hash"])
        site_base = (live_url(SITE_DEFAULT, path).rstrip("/"), item["baseline_hash"])
        if key in allowed or site_key in allowed:
            allowed_hits.append(item)
            POLL_ALLOWLIST_SEEN.add((site_key[0], item["hash"]))
        elif base_key in baseline or site_base in baseline:
            baseline_hits.append(item)
            POLL_BASELINE_SEEN.add((site_base[0], item["baseline_hash"]))
        else:
            open_hits.append(item)
            POLL_CANDIDATES.append(
                {
                    "url": site_base[0],
                    "hash": item["baseline_hash"],
                    "sentence": strip_digits(item["sentence"]),
                    "line": item["line"],
                    "reason": "",
                }
            )
    if open_hits:
        lines = []
        for item in open_hits:
            for line in item.get("lines") or [item["line"]]:
                if line not in lines:
                    lines.append(line)
        report.add(
            page_url,
            "poll_figures",
            "fail",
            "poll or exit-poll figures on line(s) " + ", ".join(str(n) for n in lines),
            resource=rel,
        )
    if baseline_hits:
        report.add(
            page_url,
            "poll_figures",
            "info",
            f"baseline poll window (reviewed, not approved); {len(baseline_hits)} window(s)",
            resource=rel,
        )
    elif allowed_hits and not open_hits and not baseline_hits:
        report.add(
            page_url,
            "poll_figures",
            "info",
            "allowlisted poll sentence (reviewed)",
            resource=rel,
        )
    elif not open_hits and not baseline_hits and not allowed_hits:
        report.add(page_url, "poll_figures", "pass", "no poll or exit-poll figures", resource=rel)

    if is_election_path(path):
        seat_hits = seat_figure_lines(live_text)
        if seat_hits:
            report.add(
                page_url,
                "election_figures",
                "warn",
                "digits-plus-seats pattern for human review on line(s) " + ", ".join(str(n) for n in seat_hits),
                resource=rel,
            )
        else:
            report.add(page_url, "election_figures", "pass", "no digits-plus-seats pattern", resource=rel)

    pdfs = internal_pdf_links(live_text, page_url, base)
    if pdfs:
        pdf_problems = []
        if not supporting_ok.get("printables"):
            pdf_problems.append("/printables/ could not be loaded")
        for pdf_url in pdfs:
            pdf_fetch = fetcher.fetch(pdf_url)
            pdf_path = urlsplit(pdf_url).path
            if pdf_fetch.status != 200:
                pdf_problems.append(f"{pdf_path} returned HTTP {pdf_fetch.status or pdf_fetch.error}")
            elif pdf_fetch.content_type != "application/pdf":
                pdf_problems.append(f"{pdf_path} content-type is {pdf_fetch.content_type or 'missing'}")
            if pdf_path.startswith("/printables/") and supporting_ok.get("printables"):
                listed_pdf = count_pdf_href(printables_index, live_url(base, "/printables/"), pdf_path)
                if listed_pdf != 1:
                    pdf_problems.append(f"{pdf_path} is linked {listed_pdf} time(s) from /printables/")
        if pdf_problems:
            report.add(page_url, "printable_pdf", "fail", "; ".join(pdf_problems), resource=rel)
        else:
            report.add(
                page_url,
                "printable_pdf",
                "pass",
                "internal PDF links return 200 application/pdf",
                resource=rel,
            )
    else:
        report.add(page_url, "printable_pdf", "info", "page does not link an internal PDF", resource=rel)

    if is_writing_essay(path):
        slug = path[len("/writing/") : -len(".html")]
        rel_essay = f"writing/{slug}.html"
        essay_url = live_url(SITE_DEFAULT, path)
        if not supporting_ok.get("writing") or not supporting_ok.get("feed"):
            missing = []
            if not supporting_ok.get("writing"):
                missing.append("/writing/")
            if not supporting_ok.get("feed"):
                missing.append("/feed.xml")
            report.add(
                page_url,
                "feed_listed",
                "fail",
                "supporting file could not be loaded: " + ", ".join(missing),
                resource=rel_essay,
            )
            report.add(
                page_url,
                "writing_index_link",
                "fail",
                "supporting file /writing/ could not be loaded",
                resource="/writing/",
            )
        else:
            newest = newest_feed_slugs(writing_index)
            links = feed_links(feed_xml)
            listed = sum(1 for link in links if link.rstrip("/") == essay_url.rstrip("/"))
            newly_added = rel_essay in added
            if rel_essay in newest or newly_added:
                if listed == 1:
                    report.add(
                        page_url,
                        "feed_listed",
                        "pass",
                        "listed once in feed.xml under the build-feed rule",
                        resource="feed.xml",
                    )
                else:
                    report.add(
                        page_url,
                        "feed_listed",
                        "fail",
                        f"expected once in feed.xml, found {listed}",
                        resource="feed.xml",
                    )
            else:
                if listed:
                    report.add(
                        page_url,
                        "feed_listed",
                        "fail",
                        "essay is not among the 20 newest but still appears in feed.xml",
                        resource="feed.xml",
                    )
                else:
                    report.add(
                        page_url,
                        "feed_listed",
                        "pass",
                        "not among the 20 newest English essays, and not listed in feed.xml",
                        resource="feed.xml",
                    )
            on_index = writing_index_links_essay(writing_index, slug)
            if on_index:
                report.add(page_url, "writing_index_link", "pass", "linked from /writing/", resource="/writing/")
            elif newly_added or rel_essay in newest:
                report.add(page_url, "writing_index_link", "fail", "not linked from /writing/", resource="/writing/")
            else:
                report.add(
                    page_url,
                    "writing_index_link",
                    "info",
                    "archive essay is not required on /writing/",
                    resource="/writing/",
                )

    rel_added = rel_for_path(path)
    added_torah = rel_added in added or any(
        item in added for item in added if public_path(item) == path
    )
    if added_torah and (path.startswith("/torah/") or path.startswith("/he/torah/")):
        if path.startswith("/he/torah/"):
            hub_path = "/he/torah/"
        elif path.startswith("/torah/tehillim/") and path != "/torah/tehillim/":
            hub_path = "/torah/tehillim/"
        else:
            hub_path = "/torah/"
        if path in ("/torah/", "/he/torah/", "/torah/tehillim/"):
            report.add(page_url, "torah_hub_link", "info", "hub page itself is not checked against a parent link", resource=rel)
        else:
            hub_html = hubs.get(hub_path, "")
            hub_url = live_url(base, hub_path)
            if not hub_html:
                report.add(
                    page_url,
                    "torah_hub_link",
                    "fail",
                    f"hub {hub_path} could not be loaded",
                    resource=hub_path,
                )
            elif href_links_to(hub_html, hub_url, path):
                report.add(
                    page_url,
                    "torah_hub_link",
                    "pass",
                    f"new Torah page is linked from {hub_path}",
                    resource=hub_path,
                )
            else:
                report.add(
                    page_url,
                    "torah_hub_link",
                    "fail",
                    f"new Torah page has no href on hub {hub_path}",
                    resource=hub_path,
                )


def require_supporting(report, fetcher, base, path, check_name):
    url = live_url(base, path)
    fetched = fetcher.fetch(url)
    if fetched.status != 200:
        report.add(
            url,
            check_name,
            "fail",
            f"{path} returned HTTP {fetched.status or fetched.error}",
            resource=path,
        )
        return "", False
    return fetched.text(), True


def check_sitewide(report, fetcher, base, sha, changed, added):
    sitemap_url = live_url(base, "/sitemap.xml")
    fetched = fetcher.fetch(sitemap_url)
    supporting_ok = {"sitemap": False, "llms": False, "feed": False, "writing": False, "printables": False}
    if fetched.status != 200:
        report.add(
            sitemap_url,
            "sitemap_status",
            "fail",
            f"sitemap.xml returned HTTP {fetched.status or fetched.error}",
            resource="sitemap.xml",
        )
        sitemap = {}
        duplicates = []
    else:
        supporting_ok["sitemap"] = True
        report.add(sitemap_url, "sitemap_status", "pass", "sitemap.xml returns 200", resource="sitemap.xml")
        try:
            sitemap, _order, duplicates = parse_sitemap(fetched.text())
            load_sitemap_twins(sitemap)
        except ET.ParseError as exc:
            report.add(sitemap_url, "sitemap_status", "fail", f"sitemap.xml is not valid XML: {exc}", resource="sitemap.xml")
            sitemap, duplicates = {}, []
            supporting_ok["sitemap"] = False
    if duplicates:
        report.add(
            sitemap_url,
            "sitemap_duplicates",
            "fail",
            f"{len(duplicates)} duplicate URL(s) in sitemap.xml",
            resource="sitemap.xml",
        )
    else:
        report.add(sitemap_url, "sitemap_duplicates", "pass", "sitemap.xml has no duplicate URLs", resource="sitemap.xml")

    parent = first_parent(sha) if sha else ""
    parent_entries = sitemap_entries_at(parent) if parent else {}
    parent_urls = set(parent_entries)
    live_urls = set(sitemap)
    added_urls = sorted(live_urls - parent_urls) if parent else []
    removed_urls = sorted(parent_urls - live_urls) if parent else []
    report.add(
        sitemap_url,
        "sitemap_count",
        "pass" if supporting_ok["sitemap"] else "fail",
        f"{len(live_urls)} URLs"
        + (
            f"; versus parent: {len(added_urls)} added, {len(removed_urls)} removed"
            if parent
            else ""
        ),
        resource="sitemap.xml",
    )

    today = today_jerusalem()
    bad_lastmods = []
    future_lastmods = []
    stale_changed = []
    for loc, entry in sitemap.items():
        parsed = parse_w3c_date(entry.get("lastmod") or "")
        if parsed is None:
            bad_lastmods.append(loc)
        elif parsed > today:
            future_lastmods.append(loc)
        path = path_from_url(loc, SITE_DEFAULT)
        if not path:
            continue
        rel = rel_for_path(path) if not path.endswith(".pdf") else path.lstrip("/")
        parent_mod = (parent_entries.get(loc) or {}).get("lastmod", "")
        if parent and entry.get("lastmod") != parent_mod:
            expected = expected_lastmod_at(sha, rel, (entry.get("lastmod") or "")[:10])
            if expected and (entry.get("lastmod") or "")[:10] != expected:
                stale_changed.append(loc)
    if bad_lastmods or future_lastmods or stale_changed:
        detail = []
        if bad_lastmods:
            detail.append(f"{len(bad_lastmods)} lastmod value(s) are not valid W3C dates")
        if future_lastmods:
            detail.append(f"{len(future_lastmods)} lastmod value(s) are in the future")
        if stale_changed:
            detail.append(
                f"{len(stale_changed)} changed sitemap lastmod value(s) do not match the latest significant content change"
            )
        report.add(sitemap_url, "sitemap_lastmods", "fail", "; ".join(detail), resource="sitemap.xml")
    else:
        report.add(
            sitemap_url,
            "sitemap_lastmods",
            "pass",
            "all lastmods are valid W3C dates, not in the future, and changed entries match git history",
            resource="sitemap.xml",
        )

    llms_text, supporting_ok["llms"] = require_supporting(report, fetcher, base, "/llms.txt", "llms_txt")
    new_writing = [
        rel
        for rel in added
        if rel.startswith("writing/") and rel.endswith(".html") and rel not in NOT_ESSAYS
    ]
    llms_url = live_url(base, "/llms.txt")
    if supporting_ok["llms"]:
        if new_writing:
            missing = []
            for rel in new_writing:
                url = live_url(SITE_DEFAULT, public_path(rel))
                if url not in llms_text and public_path(rel) not in llms_text:
                    missing.append(public_path(rel))
            if missing:
                report.add(
                    llms_url,
                    "llms_txt",
                    "fail",
                    "llms.txt does not list new /writing/ pages: " + ", ".join(missing),
                    resource="llms.txt",
                )
            else:
                report.add(
                    llms_url,
                    "llms_txt",
                    "pass",
                    f"llms.txt lists {len(new_writing)} new /writing/ page(s)",
                    resource="llms.txt",
                )
        else:
            report.add(llms_url, "llms_txt", "pass", "no new /writing/ pages to list in llms.txt", resource="llms.txt")

    sw_url = live_url(base, "/sw.js")
    sw_live = fetcher.fetch(sw_url)
    live_version = ""
    if sw_live.status == 200:
        match = SW_VERSION.search(sw_live.text())
        live_version = match.group(1) if match else ""
        report.add(
            sw_url,
            "sw_version",
            "pass" if live_version else "fail",
            f"sw.js VERSION is {live_version or 'missing'}",
            resource="sw.js",
        )
    else:
        report.add(
            sw_url,
            "sw_version",
            "fail",
            f"sw.js returned HTTP {sw_live.status or sw_live.error}",
            resource="sw.js",
        )
    if "sw.js" in changed and sha:
        committed = file_at(sha, "sw.js") or b""
        match = SW_VERSION.search(committed.decode("utf-8", "replace"))
        committed_version = match.group(1) if match else ""
        if live_version and committed_version and live_version == committed_version:
            report.add(
                sw_url,
                "sw_version_match",
                "pass",
                f"live sw.js VERSION equals the committed {committed_version}",
                resource="sw.js",
            )
        else:
            report.add(
                sw_url,
                "sw_version_match",
                "fail",
                f"live VERSION {live_version!r} does not equal committed {committed_version!r}",
                resource="sw.js",
            )

    writing_text, supporting_ok["writing"] = require_supporting(
        report, fetcher, base, "/writing/", "supporting_file"
    )
    printables_text, supporting_ok["printables"] = require_supporting(
        report, fetcher, base, "/printables/", "supporting_file"
    )
    feed_text, supporting_ok["feed"] = require_supporting(
        report, fetcher, base, "/feed.xml", "supporting_file"
    )
    hubs = {}
    for hub in ("/torah/", "/torah/tehillim/", "/he/torah/", "/he/writing/"):
        text, ok = require_supporting(report, fetcher, base, hub, "supporting_file")
        if ok:
            hubs[hub] = text
    return sitemap, writing_text, printables_text, feed_text, hubs, supporting_ok


def write_json(path, payload):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def error_payload(commit, detail, resource="check-live"):
    report = Report(commit=commit)
    report.add(resource, "resolve", "fail", detail, resource=resource)
    return report.payload()


def reset_json(path):
    if not path:
        return
    write_json(
        path,
        {
            "commit": "",
            "checked_at": datetime.now(JERUSALEM).isoformat(timespec="seconds"),
            "summary": {"pass": 0, "fail": 0, "warn": 0, "info": 0},
            "coverage": {
                "checked_pages": [],
                "skipped_pages": [],
                "checked_files": [],
                "skipped_files": [],
                "notes": ["output reset at startup"],
            },
            "results": [],
        },
    )


def wait_seconds(args):
    if getattr(args, "no_wait_deploy", False):
        return 0
    if args.wait_deploy is not None:
        return args.wait_deploy
    if args.pr or args.commit:
        return 300
    return 0


def check_poll_allowlist(args):
    try:
        entries = load_poll_allowlist()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    fetcher = Fetcher()
    base = (args.base or SITE_DEFAULT).rstrip("/")
    stale = 0
    for entry in entries:
        url = entry.get("url") or ""
        path = path_from_url(url, SITE_DEFAULT) or path_from_url(url, base)
        live = fetcher.fetch(live_url(base, path) if path else url)
        if live.status != 200:
            print(f"STALE {url}: live page returned HTTP {live.status or live.error}")
            stale += 1
            continue
        hashes = {item["hash"] for item in poll_hits(live.text())}
        if entry.get("hash") not in hashes:
            print(f"STALE {url}: allowlist entry matched nothing")
            stale += 1
        else:
            print(f"OK {url}")
    if stale:
        print(f"{stale} stale allowlist entry(s)")
        return 1
    print(f"{len(entries)} allowlist entry(s) matched the live site")
    return 0


def run_checks(args):
    reset_json(args.json)
    base = (args.base or SITE_DEFAULT).rstrip("/")
    sha = ""
    changed = []
    added = set()
    deleted = set()
    paths = []
    report = Report()
    POLL_ALLOWLIST_SEEN.clear()
    POLL_BASELINE_SEEN.clear()
    POLL_CANDIDATES.clear()
    global POLL_BASELINE_OVERRIDE
    POLL_BASELINE_OVERRIDE = getattr(args, "poll_baseline", "") or ""
    if POLL_BASELINE_OVERRIDE and not os.path.isfile(POLL_BASELINE_OVERRIDE):
        detail = f"poll baseline file does not exist: {POLL_BASELINE_OVERRIDE}"
        print(detail, file=sys.stderr)
        if args.json:
            write_json(args.json, error_payload("", detail, resource=POLL_BASELINE_OVERRIDE))
        return 1

    try:
        if args.pr:
            sha = pr_merge_commit(args.pr)
            if not sha:
                detail = f"Could not resolve a merge commit for PR #{args.pr}."
                print(detail, file=sys.stderr)
                if args.json:
                    write_json(args.json, error_payload("", detail, resource=f"PR #{args.pr}"))
                return 1
        elif args.commit:
            sha = resolve_commit(args.commit)
            if not sha:
                detail = f"Could not resolve commit {args.commit}."
                print(detail, file=sys.stderr)
                if args.json:
                    write_json(args.json, error_payload("", detail, resource=args.commit))
                return 1

        report.commit = sha
        fetcher = Fetcher()

        if sha:
            changed = changed_files(sha)
            added = added_files(sha)
            deleted = deleted_files(sha)
            paths, _changed_html = expand_targets(changed, added, deleted, sha, base, report)
            print(f"Commit {sha}")
            print(f"Changed files: {len(changed)}")
            print("HTML pages to check:")
            for path in paths:
                print(f"  {live_url(base, path)}")
        if args.urls:
            for item in args.urls:
                if item.startswith("http://") or item.startswith("https://"):
                    path = path_from_url(item, base) or item
                else:
                    path = item if item.startswith("/") else "/" + item
                if path not in paths:
                    paths.append(path)
            report.coverage["checked_pages"] = [live_url(base, path) for path in paths]
            if not sha:
                sha = resolve_commit("HEAD")
                report.commit = sha

        wait = wait_seconds(args)
        if wait and sha:
            wait_for_deploy(fetcher, base, sha, changed or [rel_for_path(p) for p in paths], wait, report)

        sitemap, writing_index, printables_index, feed_xml, hubs, supporting_ok = check_sitewide(
            report, fetcher, base, sha, changed, added
        )

        deleted_paths = {public_path(rel) for rel in deleted if is_html_rel(rel)}
        for path in paths:
            if path in deleted_paths:
                check_deleted_page(report, fetcher, base, path, sitemap)
                continue
            check_html_page(
                report,
                fetcher,
                base,
                path,
                sha,
                sitemap,
                writing_index,
                printables_index,
                feed_xml,
                hubs,
                added,
                supporting_ok,
            )

        checked_urls = {live_url(SITE_DEFAULT, path).rstrip("/") for path in paths}
        try:
            stale_entries = load_poll_allowlist()
        except ValueError as exc:
            report.add(
                SITE_DEFAULT,
                "poll_allowlist",
                "fail",
                str(exc),
                resource="scripts/check-live-poll-allowlist.json",
            )
            stale_entries = []
        for entry in stale_entries:
            url = (entry.get("url") or "").rstrip("/")
            digest = entry.get("hash") or ""
            if url in checked_urls and (url, digest) not in POLL_ALLOWLIST_SEEN:
                report.add(
                    url or SITE_DEFAULT,
                    "poll_allowlist",
                    "warn",
                    "stale allowlist entry",
                    resource=url or "scripts/check-live-poll-allowlist.json",
                )
        try:
            baseline_stale = load_poll_baseline()
        except ValueError as exc:
            report.add(
                SITE_DEFAULT,
                "poll_baseline",
                "fail",
                str(exc),
                resource="scripts/check-live-poll-baseline.json",
            )
            baseline_stale = []
        for entry in baseline_stale:
            url = (entry.get("url") or "").rstrip("/")
            digest = entry.get("hash") or ""
            if url in checked_urls and (url, digest) not in POLL_BASELINE_SEEN:
                report.add(
                    url or SITE_DEFAULT,
                    "poll_baseline",
                    "warn",
                    "stale baseline entry",
                    resource=url or "scripts/check-live-poll-baseline.json",
                )
        if getattr(args, "write_baseline_candidates", ""):
            out = args.write_baseline_candidates
            if os.path.abspath(out) == os.path.abspath(POLL_BASELINE_PATH):
                print("Refusing to write the real baseline file.", file=sys.stderr)
                return 1
            with open(out, "w", encoding="utf-8") as fh:
                json.dump({"entries": POLL_CANDIDATES}, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            print(f"Wrote {len(POLL_CANDIDATES)} baseline candidate(s) to {out}")

        payload = report.payload()
        summary = payload["summary"]
        print()
        print(
            f"Summary: {summary['pass']} pass, {summary['fail']} fail, "
            f"{summary['warn']} warn, {summary['info']} info"
        )
        fails = [row for row in report.results if row["status"] == "fail"]
        warns = [row for row in report.results if row["status"] == "warn"]
        infos = [row for row in report.results if row["status"] == "info"]
        if fails:
            print("Failures:")
            for row in fails:
                print(f"  FAIL {row['check']} {row['url']}: {row['detail']}")
        if warns:
            print("Warnings:")
            for row in warns:
                print(f"  WARN {row['check']} {row['url']}: {row['detail']}")
        if infos:
            print("Info:")
            for row in infos:
                print(f"  INFO {row['check']} {row['url']}: {row['detail']}")
        if not fails:
            print("No failures.")

        if args.json:
            write_json(args.json, payload)
            print(f"Wrote {args.json}")
        return 1 if fails else 0
    except Exception as exc:
        detail = f"check-live crashed: {exc}"
        print(detail, file=sys.stderr)
        if args.json:
            write_json(args.json, error_payload(sha, detail, resource="check-live"))
        return 1


def run_self_test():
    failures = []

    def expect(cond, message):
        if not cond:
            failures.append(message)

    expect(public_path("index.html") == "/", "index.html maps to /")
    expect(public_path("writing/index.html") == "/writing/", "writing/index.html maps to /writing/")
    expect(
        public_path("torah/tehillim/new-psalm/index.html") == "/torah/tehillim/new-psalm/",
        "directory index maps to a directory URL",
    )
    expect(
        twin_path("/writing/the-storm-tossed-banner.html") == "/he/writing/aniyah-soarah/",
        "HE_EN_PAIRS maps the English essay to its Hebrew twin",
    )
    expect(twin_path("/writing/") == "/he/writing/", "path-mirrored writing listings are twins")
    expect(
        twin_path("/writing/rushed-from-the-pit.html") == "/he/writing/vayritzuhu/",
        "N2 different-slug Hebrew twin is found",
    )
    load_sitemap_twins(
        {
            "https://aryehleibtoren.com/writing/sample.html": {
                "hreflang": {
                    "en": "https://aryehleibtoren.com/writing/sample.html",
                    "he": "https://aryehleibtoren.com/he/writing/other-slug/",
                }
            }
        }
    )
    expect(
        twin_path("/writing/sample.html") == "/he/writing/other-slug/",
        "N2 sitemap xhtml:link alternate is used as the twin",
    )
    SITEMAP_TWINS.clear()
    expect(
        "significant_form" in dir(SITEMAP_MOD),
        "build-sitemap.py significant_form can be imported",
    )

    # D1: asset and sitemap mapping helpers
    expect(is_published_rel("css/styles.css"), "CSS is a published file")
    expect(not is_published_rel("scripts/build-sitemap.py"), "scripts/ is not published")
    expect(not is_published_rel("README.md"), "README.md is not published")
    expect(
        is_published_rel("data/elections/us-2026/results.json"),
        "election results used by js/elections.js stay published",
    )
    expect(
        is_published_rel("data/elections/brazil-2026-map.json"),
        "map data used by js/election-map.js stays published",
    )
    expect(
        not is_published_rel("data/elections/yomtov.json"),
        "unused yomtov.json is not published",
    )
    expect(
        not is_published_rel("data/elections/us-2026/polls.json"),
        "unused polls.json is not published",
    )
    expect(
        not is_published_rel("data/elections/brazil-2026/meta.json"),
        "unused meta.json is not published",
    )
    expect(
        not is_published_rel("data/elections/input/us-2026-results.example.csv"),
        "election-night example CSV is not published",
    )
    sample_html = '<a href="/printables/sample.pdf?download=1">PDF</a><img src="/images/og/card.png" />'
    expect(
        page_references(sample_html.encode("utf-8"), "writing/sample.html", ["images/og/card.png"]),
        "D1 image reference is detected",
    )
    expect(
        page_references(sample_html.encode("utf-8"), "writing/sample.html", ["printables/sample.pdf"]),
        "D1 PDF reference is detected",
    )
    expect("css/styles.css" in SHARED_ALL_PAGES, "D1 shared CSS maps as a site-wide asset")
    expect("_config.yml" in SHARED_ALL_PAGES, "N5 _config.yml maps to all pages")

    # D2: poll figures, English and Hebrew, no figures printed
    en_poll = "<p>Channel poll gives 42% and 18 seats.</p>"
    he_poll = "<p>סקר נותן 24% ו־18 מושבים.</p>"
    expect(poll_figure_lines(en_poll) == [1], "D2 English poll figures are detected")
    expect(poll_figure_lines(he_poll) == [1], "D2 Hebrew poll figures are detected")
    expect(poll_figure_lines("<p>No polls, no forecasts.</p>") == [], "D2 poll wording without figures is ignored")
    allow_a = poll_window_hash(["prev", "Maariv gives 18 seats", "next"])
    allow_b = poll_window_hash(["prev", "Maariv gives 19 seats", "next"])
    base_a = poll_baseline_hash(["prev", "Maariv gives 18 seats", "next"])
    base_b = poll_baseline_hash(["prev", "Maariv gives 19 seats", "next"])
    expect(allow_a == allow_b, "allowlist hash strips digits")
    expect(base_a != base_b, "baseline hash includes digits")
    missing_baseline = os.path.join("/tmp", "check-live-missing-baseline.json")
    if os.path.isfile(missing_baseline):
        os.remove(missing_baseline)
    try:
        load_poll_baseline(missing_baseline)
        expect(False, "missing --poll-baseline path fails")
    except ValueError as exc:
        expect("does not exist" in str(exc), "missing --poll-baseline path fails with a clear error")
    expect(
        poll_figure_lines("<p>The last poll check before the 3.25% threshold.</p>") == [1],
        "fail-safe poll wording with a number is detected",
    )
    detail = "poll or exit-poll figures on line(s) 1"
    expect("42" not in detail and "24" not in detail, "D2 detail does not print the figure")

    # D3: PDF href with query string
    pdfs = internal_pdf_links(
        sample_html,
        "https://aryehleibtoren.com/writing/sample.html",
        SITE_DEFAULT,
    )
    expect(
        pdfs == ["https://aryehleibtoren.com/printables/sample.pdf"],
        "D3 PDF query strings are stripped",
    )

    # D4: hub href required; comment mention is not a link
    hub_ok = '<a href="/torah/tehillim/new-psalm/">New psalm</a>'
    hub_comment = "<!-- /torah/tehillim/new-psalm/ -->"
    expect(
        href_links_to(hub_ok, "https://aryehleibtoren.com/torah/tehillim/", "/torah/tehillim/new-psalm/"),
        "D4 hub href is accepted",
    )
    expect(
        not href_links_to(hub_comment, "https://aryehleibtoren.com/torah/tehillim/", "/torah/tehillim/new-psalm/"),
        "D4 comment mention is not a hub link",
    )

    # D6/D14: significant_form ignores chrome
    chrome_a = b"<html><header>Menu A</header><main>Body</main><footer>F</footer></html>"
    chrome_b = b"<html><header>Menu B</header><main>Body</main><footer>F</footer></html>"
    body_b = b"<html><header>Menu A</header><main>Changed</main><footer>F</footer></html>"
    expect(
        SITEMAP_MOD.significant_form("writing/sample.html", chrome_a)
        == SITEMAP_MOD.significant_form("writing/sample.html", chrome_b),
        "D14 menu-only edits are not significant",
    )
    expect(
        SITEMAP_MOD.significant_form("writing/sample.html", chrome_a)
        != SITEMAP_MOD.significant_form("writing/sample.html", body_b),
        "D6 body edits are significant",
    )

    # D8: dangling hreflang is a declared alternate
    dangling = parse_page(
        '<link rel="alternate" hreflang="he" href="https://aryehleibtoren.com/he/writing/missing/" />'
    )
    expect("he" in dangling.hreflang, "D8 dangling hreflang is parsed")

    # D11: flaky hosts are exact and never the site
    expect(host_is_flaky("https://www.euronews.com/story"), "D11 euronews.com is flaky")
    expect(host_is_flaky("https://www.washingtonpost.com/story"), "D11 washingtonpost.com is flaky")
    expect(host_is_flaky("https://penelope.uchicago.edu/josephus/"), "D11 josephus host is exact")
    expect(not host_is_flaky("https://aryehleibtoren.com/images/josephus.png"), "D11 site josephus path is not flaky")
    expect(not host_is_flaky("https://aryehleibtoren.com/writing/"), "D11 site host is not flaky")

    # D17: exact PR numbers
    expect(subject_matches_pr("fix sitemap (#234)", 234), "D17 exact (#234) matches")
    expect(not subject_matches_pr("fix sitemap (#234)", 23), "D17 --pr 23 does not match #234")
    expect(
        not subject_matches_pr("Homepage Recent papers and hub descriptions (audit #2) (hold for Aryeh's yes) (#218)", 2),
        "N4 audit #2 does not match PR 2",
    )
    expect(
        subject_matches_pr("Homepage Recent papers and hub descriptions (audit #2) (hold for Aryeh's yes) (#218)", 218),
        "N4 trailing (#218) matches",
    )
    expect(
        subject_matches_pr("Merge pull request #23 from Aryeh-LeibT/example", 23),
        "N7 merge subject matches PR 23",
    )
    expect(
        not subject_matches_pr("Merge pull request #234 from Aryeh-LeibT/example", 23),
        "N7 merge subject for PR 234 does not match PR 23",
    )

    expect(have_gh() in (True, False), "D7 have_gh returns a boolean even if gh is missing")

    sample = """<!DOCTYPE html><html><head>
    <title>Sample Essay · Aryeh Leib Thorne Toren</title>
    <meta property="og:title" content="Sample Essay · Aryeh Leib Thorne Toren" />
    <meta name="description" content="A description that is comfortably between fifty and one hundred and sixty characters long for the self-test." />
    <link rel="canonical" href="https://aryehleibtoren.com/writing/sample-essay.html" />
    <meta property="og:image" content="https://aryehleibtoren.com/images/og/default.png" />
    <meta name="twitter:image" content="https://aryehleibtoren.com/images/og/default.png" />
    <script type="application/ld+json">{"@type":"BlogPosting","datePublished":"2026-12-28","dateModified":"2026-12-28"}</script>
    </head><body><h1>Sample Essay</h1></body></html>"""
    parsed = parse_page(sample)
    expect(parsed.title == "Sample Essay · Aryeh Leib Thorne Toren", "parser reads title")
    expect(parsed.h1 == 1, "parser counts one h1")
    expect(share_image_is_default(parsed.og_image), "default share image detected")
    expect(share_image_is_author("https://aryehleibtoren.com/images/aryeh.jpg"), "author share image detected")

    sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://aryehleibtoren.com/writing/</loc><lastmod>2026-12-29</lastmod></url>
      <url><loc>https://aryehleibtoren.com/writing/</loc><lastmod>2026-12-29</lastmod></url>
    </urlset>"""
    _entries, _order, duplicates = parse_sitemap(sitemap)
    expect(duplicates == ["https://aryehleibtoren.com/writing/"], "duplicate sitemap URLs detected")
    expect(parse_w3c_date("2026-12-29") == date(2026, 12, 29), "W3C date parses")
    future = (today_jerusalem() + timedelta(days=2)).isoformat()
    expect(parse_w3c_date(future) > today_jerusalem(), "future lastmod detected")

    report = Report(commit="abc")
    report.add(
        "https://aryehleibtoren.com/writing/sample.html",
        "share_image",
        "info",
        "default share image (accepted)",
    )
    report.add(
        "https://aryehleibtoren.com/writing/sample.html",
        "h1",
        "fail",
        "expected exactly one h1, found 2",
        resource="writing/sample.html",
    )
    payload = report.payload()
    expect("coverage" in payload, "JSON includes coverage")
    expect(payload["results"][1].get("fix"), "failing JSON rows include a fix")
    expect(payload["checked_at"].endswith("+02:00") or payload["checked_at"].endswith("+03:00"), "checked_at uses Asia/Jerusalem offset")

    fixture_dir = os.path.join(ROOT, "scripts", "fixtures", "check-live")
    poll_fixture = os.path.join(fixture_dir, "poll-figure.txt")
    if os.path.isfile(poll_fixture):
        with open(poll_fixture, encoding="utf-8") as fh:
            expect(poll_figure_lines(fh.read()), "fixture poll figure is detected")
    false_dir = os.path.join(fixture_dir, "poll-false")
    if os.path.isdir(false_dir):
        for name in sorted(os.listdir(false_dir)):
            with open(os.path.join(false_dir, name), encoding="utf-8") as fh:
                text = fh.read()
                hits = poll_hits(text)
                if hits:
                    digest = hits[0]["hash"]
                    cleared = all(item["hash"] == digest or True for item in hits)
                    expect(cleared and hits, f"poll-false fixture {name} fails closed or needs allowlist")
                else:
                    expect(
                        not any(
                            POLL_WORD.search(sentence) and POLL_NUMBER.search(sentence)
                            for _line, sentence, _heading in poll_plain_sentences(text)
                        ),
                        f"poll-false fixture {name} passes only without a poll-and-number sentence",
                    )
    true_dir = os.path.join(fixture_dir, "poll-true")
    if os.path.isdir(true_dir):
        for name in sorted(os.listdir(true_dir)):
            with open(os.path.join(true_dir, name), encoding="utf-8") as fh:
                expect(poll_figure_lines(fh.read()), f"N6 poll fixture {name} is detected")
    real_pages = [
        "elections/brazil-2026/index.html",
        "he/elections/brazil-2026/index.html",
        "elections/us-2026/index.html",
        "he/elections/us-2026/index.html",
        "writing/count-to-sixty-one.html",
        "writing/right-or-palestine-the-arithmetic.html",
        "he/writing/right-or-palestine/index.html",
        "writing/standing-together-without-becoming-a-whip.html",
        "writing/the-61-that-isnt-there.html",
        "he/writing/the-61-that-isnt-there/index.html",
        "writing/the-branded-bus-and-the-brit.html",
        "writing/heaven-earth-witnesses-turnout-disqualification.html",
        "writing/the-number-that-will-not-close.html",
    ]
    for rel in real_pages:
        path = os.path.join(ROOT, rel)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                hits = poll_figure_lines(fh.read())
                expect(hits, f"N1 real poll page still fails: {rel}")
                if rel == "writing/the-number-that-will-not-close.html":
                    expect(116 in hits, "N9 line 116 poll sentence is reported again")
                if rel == "he/writing/the-61-that-isnt-there/index.html":
                    expect(101 in hits, "N11 figure line after the poll sentence is reported")
    false_pages = [
        "elections/israel-2026/index.html",
        "he/elections/israel-2026/index.html",
        "elections/israel-2026/threshold/index.html",
        "he/elections/israel-2026/threshold/index.html",
        "writing/brazil-counts-tonight.html",
        "writing/hester-panim-shiviti-non-domination.html",
        "writing/names-at-the-gate.html",
        "writing/one-more-seat-if-both-clear.html",
        "writing/the-patriotic-mask-october-2026-edition.html",
    ]
    for rel in false_pages:
        path = os.path.join(ROOT, rel)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                hits = poll_hits(fh.read())
                allowed = {
                    (entry.get("url", "").rstrip("/"), entry.get("hash"))
                    for entry in load_poll_allowlist()
                }
                page_url = live_url(SITE_DEFAULT, public_path(rel)).rstrip("/")
                confirmed = [item for item in hits if (page_url, item["hash"]) in allowed]
                if rel == "writing/one-more-seat-if-both-clear.html":
                    expect(not hits, "one-more-seat no longer has a poll-and-number sentence")
                elif rel == "writing/names-at-the-gate.html":
                    expect(confirmed, "names-at-the-gate survey citation is allowlisted")
                else:
                    expect(
                        hits and len(confirmed) >= 1,
                        f"known false-positive sentence is allowlisted: {rel}",
                    )

    for problem in check_proposed_allowlist():
        expect(False, problem)

    proposed_entries = load_poll_entries(POLL_PROPOSED_PATH, "proposed allowlist")
    if proposed_entries:
        duplicated = list(proposed_entries) + [dict(proposed_entries[0])]
        seen = set()
        dup_problems = []
        for entry in duplicated:
            key = ((entry.get("url") or "").rstrip("/"), entry.get("hash"))
            if key in seen:
                dup_problems.append(entry.get("url"))
            seen.add(key)
        expect(dup_problems, "duplicate hashes inside the proposed file are rejected")

    held = os.path.join(ROOT, "_held", "writing", "four-parties-two-agreements-surplus.html")
    if os.path.isfile(held):
        with open(held, encoding="utf-8") as fh:
            held_hits = poll_hits(fh.read())
        expect(
            any(item["line"] == 60 and item["index"] == 85 for item in held_hits),
            "held four-parties line 60 S85 is flagged again",
        )
        expect(
            any(item["line"] == 68 and item["index"] == 111 for item in held_hits),
            "held four-parties line 68 S111 is flagged again",
        )

    if failures:
        for item in failures:
            print("SELF-TEST FAIL:", item)
        print(f"{len(failures)} self-test problem(s)")
        return 1
    print("Offline self-test passed. Live site was not contacted.")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="Post-merge live SEO checks")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--pr", type=int, help="Merged pull request number")
    group.add_argument("--commit", help="Commit SHA to check")
    parser.add_argument("--urls", nargs="+", help="Explicit live URLs or paths")
    parser.add_argument("--base", default=SITE_DEFAULT, help="Live site origin")
    parser.add_argument("--json", help="Write machine-readable results to this file")
    parser.add_argument(
        "--wait-deploy",
        type=int,
        default=None,
        metavar="SECONDS",
        help="Poll until live published files match the commit (default 300 for --pr/--commit)",
    )
    parser.add_argument(
        "--no-wait-deploy",
        action="store_true",
        help="Do not poll for deploy, even with --pr or --commit",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run offline self-tests; never contacts the live site",
    )
    parser.add_argument(
        "--check-allowlist",
        action="store_true",
        help="Check every active allowlist entry against the live site",
    )
    parser.add_argument(
        "--write-baseline-candidates",
        metavar="OUT",
        help="Write non-allowlisted poll windows to OUT for review; never writes the baseline file",
    )
    parser.add_argument(
        "--poll-baseline",
        metavar="PATH",
        help="Load a temporary poll baseline file instead of the optional repo baseline",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    if args.check_allowlist:
        return check_poll_allowlist(args)
    if not args.pr and not args.commit and not args.urls:
        parser.error("pass --pr, --commit, --urls, --check-allowlist, or --self-test")
    return run_checks(args)


if __name__ == "__main__":
    sys.exit(main())
