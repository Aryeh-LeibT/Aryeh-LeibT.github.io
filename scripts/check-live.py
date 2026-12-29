#!/usr/bin/env python3
"""check-live.py: post-merge live SEO checks for aryehleibtoren.com.

Run from the repo root after a merge:
    python3 scripts/check-live.py --pr N
    python3 scripts/check-live.py --commit SHA
    python3 scripts/check-live.py --urls URL [URL ...]

Optional flags:
    --base https://aryehleibtoren.com
    --json out.json
    --wait-deploy 300
    --self-test          # offline; never contacts the live site

With --pr or --commit the script reads the changed files from git
(the merge commit against its first parent). It uses the gh CLI when
that is available, and git otherwise. Changed files are mapped to live
URLs (index.html becomes the directory URL; .html is kept). The check
set also adds:
  - the English/Hebrew twin from HE_EN_PAIRS in scripts/build-sitemap.py
  - /writing/, /he/writing/ and /printables/ when those listings change
  - /torah/ hub pages when a new /torah/ page is added

--wait-deploy polls until the live changed files match the commit, then
fails with an explicit timeout.

Each HTML page reports separate results for HTTP status and body match,
title/og:title, meta description, canonical, h1, JSON-LD, hreflang,
github.io links, share image, sitemap lastmod, and the writing/feed/
printable/torah/election rules that apply. Site-wide checks cover
sitemap.xml, llms.txt and sw.js.

Human summary on stdout. --json writes
{"commit", "checked_at", "summary", "results"}.
Exit 0 when there are no fails, 1 when there are any.

Uses only the Python standard library.
"""
from __future__ import annotations

import argparse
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
from urllib.parse import urljoin, urlsplit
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
SKIP_HTML = {"404.html", "offline.html", "about.html", "contact.html"}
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
FLAKY_HOST_MARKERS = ("josephus", "euronews", "washingtonpost", "wapo.")
ELECTION_FIGURE = re.compile(
    r"(?i)(?:\d[\d,]*(?:\.\d+)?\s*(?:seats?|polls?|exit\s+polls?)"
    r"|(?:exit\s+polls?|polls?|seats?)\s*[:=]?\s*\d[\d,]*(?:\.\d+)?)"
)
W3C_DATE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?$"
)
WHITESPACE = re.compile(r"\s+")
GITHUB_IO = re.compile(r"github\.io", re.I)
SW_VERSION = re.compile(r'const\s+VERSION\s*=\s*"([^"]+)"')
PDF_HREF = re.compile(
    r"""href=["']([^"']*printables/[^"']+\.pdf)["']""",
    re.I,
)
NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "xhtml": "http://www.w3.org/1999/xhtml",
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
            if rel == "canonical":
                self.canonicals.append(ad.get("href", ""))
            if "alternate" in rel.split() and ad.get("hreflang"):
                self.hreflang[ad.get("hreflang").lower()] = ad.get("href", "")
        elif tag == "h1":
            self.h1 += 1
        elif tag == "script" and ad.get("type", "").lower() == "application/ld+json":
            self.in_ldjson = True
            self._ldjson_parts = []
        elif tag == "a" and ad.get("href"):
            self.hrefs.append(ad.get("href"))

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
    result = subprocess.run(
        ["gh", "--version"], capture_output=True, text=True
    )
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


def pr_merge_commit(number):
    if have_gh():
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
        if viewed.returncode == 0 and viewed.stdout.strip():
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
        "--grep",
        f"#{number}",
        "--format=%H %s",
        "origin/main",
        "HEAD",
        "main",
    )
    for line in log.stdout.splitlines():
        sha, _, subject = line.partition(" ")
        if f"#{number}" in subject:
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


def commit_date_jerusalem(sha):
    ok, out = git_ok("log", "-1", "--format=%cI", sha)
    if not ok or not out.strip():
        return ""
    stamp = datetime.fromisoformat(out.strip())
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(JERUSALEM).date().isoformat()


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


def twin_path(path):
    if path in EN_HE_PAIRS:
        return EN_HE_PAIRS[path]
    if path in HE_EN_PAIRS:
        return HE_EN_PAIRS[path]
    if path.startswith("/he/"):
        english = path[3:] or "/"
        return english
    if path == "/":
        return "/he/"
    hebrew = "/he" + path
    return hebrew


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


def is_skipped_html(rel, parsed):
    if rel in SKIP_HTML:
        return True
    if any(part.startswith(("_", ".")) for part in rel.split("/")):
        return True
    if parsed and ("noindex" in parsed.robots.lower() or parsed.refresh):
        return True
    return False


def is_listing_path(path):
    if path in LISTING_PATHS:
        return True
    if path.endswith("/") and path.count("/") <= 3:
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
    return any(marker in host or marker in url.lower() for marker in FLAKY_HOST_MARKERS)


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

    def fetch(self, url, method="GET"):
        key = (method, url)
        if key in self.cache:
            return self.cache[key]
        result = self._fetch_once(url, method)
        if result.error and not result.skipped:
            result = self._fetch_once(url, method)
        if (result.error or result.status >= 400) and host_is_flaky(url):
            result.skipped = True
        self.cache[key] = result
        return result

    def _fetch_once(self, url, method):
        request = urllib.request.Request(
            url,
            method=method,
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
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
            return FetchResult(url, exc.code, headers, body, error=f"HTTP {exc.code}")
        except Exception as exc:
            return FetchResult(url, 0, {}, b"", error=str(exc))


class Report:
    def __init__(self, commit=""):
        self.commit = commit
        self.results = []

    def add(self, url, check, status, detail):
        if status not in ("pass", "fail", "warn", "info"):
            raise ValueError(status)
        self.results.append(
            {"url": url, "check": check, "status": status, "detail": detail}
        )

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


def sitemap_urls_at(sha):
    data = file_at(sha, "sitemap.xml") if sha else file_at("", "sitemap.xml")
    if not data:
        return set()
    try:
        entries, _order, _dup = parse_sitemap(data.decode("utf-8", "replace"))
    except ET.ParseError:
        return set()
    return set(entries)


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
    # Preserve order, drop duplicates.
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


def count_href(html_text, needle):
    patterns = [
        needle,
        needle.replace("https://aryehleibtoren.com", ""),
    ]
    total = 0
    for href in re.findall(r'href=["\']([^"\']+)["\']', html_text, flags=re.I):
        cleaned = href.split("#")[0].split("?")[0]
        if cleaned in patterns or cleaned.endswith(needle) or cleaned == needle:
            total += 1
            continue
        if needle.startswith("/") and cleaned.endswith(needle):
            total += 1
    return total


def writing_index_links_essay(index_html, slug):
    patterns = (
        f'href="./{slug}.html"',
        f'href="/writing/{slug}.html"',
        f'href="{slug}.html"',
        f'href="https://aryehleibtoren.com/writing/{slug}.html"',
    )
    return any(pat in index_html for pat in patterns)


def absolute_url(base, href, page_url):
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("http://") or href.startswith("https://"):
        return href
    return urljoin(page_url, href)


def share_image_is_default(url):
    path = urlsplit(url).path
    return path == DEFAULT_SHARE_PATH or url.rstrip("/").endswith(DEFAULT_SHARE_PATH)


def expected_hreflang(path, base):
    twin = twin_path(path)
    english = path if not path.startswith("/he/") else twin
    hebrew = twin if path.startswith("/he/") else twin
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
    rel = rel_for_path(twin)
    if exists_at(sha, rel):
        return True
    # Path-mirrored twins such as /about/ <-> /he/about/.
    if path.startswith("/he/") or twin.startswith("/he/"):
        return exists_at(sha, rel)
    return False


def expand_targets(changed, added, sha, base):
    html_paths = []
    extra = []
    changed_html = set()
    for rel in changed:
        if not is_html_rel(rel):
            continue
        if any(part.startswith(("_", ".")) for part in rel.split("/")):
            continue
        if rel in SKIP_HTML:
            continue
        path = public_path(rel)
        changed_html.add(path)
        html_paths.append(path)
        twin = twin_path(path)
        if twin != path and twin_exists_locally(path, sha):
            extra.append(twin)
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
    for rel in added:
        if rel.startswith("torah/") and rel.endswith(".html") and not rel.endswith("index.html"):
            extra.append("/torah/")
            if rel.startswith("torah/tehillim/"):
                extra.append("/torah/tehillim/")
        if rel.startswith("he/torah/") and rel.endswith(".html") and not rel.endswith("index.html"):
            extra.append("/he/torah/")
    ordered = []
    seen = set()
    for path in html_paths + extra:
        if path not in seen:
            seen.add(path)
            ordered.append(path)
    return ordered, changed_html


def public_changed_rels(changed):
    public = []
    for rel in changed:
        if any(part.startswith(("_", ".")) for part in rel.split("/")):
            continue
        public.append(rel)
    return public


def wait_for_deploy(fetcher, base, sha, changed, timeout, report):
    deadline = time.time() + max(timeout, 0)
    pending = public_changed_rels(changed)
    last_mismatch = []
    while True:
        last_mismatch = []
        for rel in pending:
            committed = file_at(sha, rel)
            url = live_url(base, public_path(rel) if rel.endswith(".html") or rel.endswith("/") else "/" + rel)
            if rel.endswith(".html"):
                url = live_url(base, public_path(rel))
            elif rel == "index.html":
                url = live_url(base, "/")
            else:
                url = live_url(base, "/" + rel)
            live = fetcher.fetch(url)
            # Bust the cache on the next poll.
            fetcher.cache.pop(("GET", url), None)
            if committed is None:
                if live.status == 404:
                    continue
                last_mismatch.append(f"{rel}: removed file still live ({live.status})")
                continue
            if live.status != 200:
                last_mismatch.append(f"{rel}: live HTTP {live.status or live.error}")
                continue
            if rel.endswith((".html", ".xml", ".txt", ".js", ".css", ".json", ".webmanifest", ".svg")):
                if normalize_text(live.body) != normalize_text(committed):
                    last_mismatch.append(f"{rel}: live body does not match the commit")
            else:
                if live.body != committed:
                    last_mismatch.append(f"{rel}: live bytes do not match the commit")
        if not last_mismatch:
            report.add(
                live_url(base, "/"),
                "wait_deploy",
                "pass",
                "live changed files match the commit",
            )
            return True
        if time.time() >= deadline:
            report.add(
                live_url(base, "/"),
                "wait_deploy",
                "fail",
                "FAIL: timed out waiting for deploy; " + "; ".join(last_mismatch[:8]),
            )
            return False
        time.sleep(5)


def check_share_image(report, fetcher, page_url, parsed, base):
    og = absolute_url(base, parsed.og_image or "", page_url) if parsed.og_image else ""
    tw = absolute_url(base, parsed.twitter_image or "", page_url) if parsed.twitter_image else ""
    if not og:
        report.add(page_url, "share_image", "fail", "og:image is missing")
        return
    urls = [("og:image", og)]
    if tw:
        urls.append(("twitter:image", tw))
    default = share_image_is_default(og) and (not tw or share_image_is_default(tw))
    problems = []
    for label, image_url in urls:
        fetched = fetcher.fetch(image_url)
        if fetched.skipped:
            report.add(
                page_url,
                "share_image",
                "warn",
                f"{label} host skipped as flaky ({urlsplit(image_url).netloc})",
            )
            return
        if fetched.status != 200:
            problems.append(f"{label} returned HTTP {fetched.status or fetched.error}")
        elif not fetched.content_type.startswith("image/"):
            problems.append(f"{label} content-type is {fetched.content_type or 'missing'}")
    if problems:
        report.add(page_url, "share_image", "fail", "; ".join(problems))
        return
    if not tw:
        detail = f"og:image {og} returned 200 {fetcher.fetch(og).content_type}; twitter:image absent, og:image used"
        if default:
            report.add(page_url, "share_image", "info", "default share image (accepted)")
        else:
            report.add(page_url, "share_image", "pass", detail)
        return
    if default:
        report.add(page_url, "share_image", "info", "default share image (accepted)")
        return
    report.add(
        page_url,
        "share_image",
        "pass",
        f"og:image and twitter:image return 200 image/* ({og})",
    )


def check_html_page(
    report,
    fetcher,
    base,
    path,
    sha,
    sitemap,
    changed_html,
    commit_day,
    writing_index,
    printables_index,
    feed_xml,
    torah_index,
    tehillim_index,
    added,
):
    page_url = live_url(base, path)
    fetched = fetcher.fetch(page_url)
    if fetched.skipped:
        report.add(page_url, "http_200", "warn", "flaky host skipped")
        return
    if fetched.status != 200:
        report.add(
            page_url,
            "http_200",
            "fail",
            f"expected HTTP 200, got {fetched.status or fetched.error}",
        )
        return
    report.add(page_url, "http_200", "pass", "HTTP 200")
    live_text = fetched.text()
    rel = rel_for_path(path)
    committed = file_at(sha, rel) if sha else file_at("", rel)
    if committed is None:
        report.add(page_url, "body_match", "fail", f"{rel} is missing from the commit")
    elif normalize_text(live_text) != normalize_text(committed):
        report.add(
            page_url,
            "body_match",
            "fail",
            "live body does not match the commit after whitespace normalisation",
        )
    else:
        report.add(page_url, "body_match", "pass", "live body matches the commit")

    parsed = parse_page(live_text)
    if is_skipped_html(rel, parsed):
        report.add(page_url, "skipped", "info", "noindex, redirect, or unpublished page skipped")
        return

    title = parsed.title
    og_title = html.unescape(parsed.og_title or "").strip()
    if parsed.titles != 1 or not title:
        report.add(page_url, "title_og_match", "fail", "expected exactly one <title>")
    elif og_title != title and not (
        path in HOMEPAGE_OG and og_title in (HOMEPAGE_OG[path], title)
    ):
        report.add(
            page_url,
            "title_og_match",
            "fail",
            f"og:title {og_title!r} does not equal <title> {title!r}",
        )
    else:
        report.add(page_url, "title_og_match", "pass", "<title> equals og:title")

    if path in HOMEPAGE_TITLES:
        if title == HOMEPAGE_TITLES[path]:
            report.add(page_url, "title_pattern", "pass", "homepage title matches the site name rule")
        else:
            report.add(
                page_url,
                "title_pattern",
                "fail",
                f"homepage <title> should be {HOMEPAGE_TITLES[path]!r}",
            )
    else:
        suffix = SUFFIX_HE if path.startswith("/he/") else SUFFIX_EN
        if title.endswith(suffix):
            report.add(
                page_url,
                "title_pattern",
                "pass",
                f'title follows the "Short · Aryeh Leib Thorne Toren" pattern',
            )
        else:
            report.add(
                page_url,
                "title_pattern",
                "fail",
                f"<title> must end with {suffix!r}",
            )

    if len(title) <= TITLE_MAX:
        report.add(
            page_url,
            "title_length",
            "pass",
            f"<title> is {len(title)} characters (limit {TITLE_MAX})",
        )
    else:
        report.add(
            page_url,
            "title_length",
            "fail",
            f"<title> is {len(title)} characters; the limit is {TITLE_MAX}",
        )

    if parsed.description is None or not html.unescape(parsed.description).strip():
        report.add(page_url, "meta_description", "fail", "meta description is missing")
    else:
        desc = html.unescape(parsed.description).strip()
        length = len(desc)
        if length < DESC_MIN or length > DESC_MAX:
            report.add(
                page_url,
                "meta_description",
                "warn",
                f"meta description is present, length {length} (outside {DESC_MIN} to {DESC_MAX})",
            )
        else:
            report.add(
                page_url,
                "meta_description",
                "pass",
                f"meta description is present, length {length}",
            )

    expected_canon = live_url(SITE_DEFAULT, path)
    if len(parsed.canonicals) != 1:
        report.add(
            page_url,
            "canonical",
            "fail",
            f"expected exactly one canonical, found {len(parsed.canonicals)}",
        )
    else:
        href = parsed.canonicals[0]
        if href.rstrip("/") != expected_canon.rstrip("/") or SITE_HOST not in href:
            report.add(
                page_url,
                "canonical",
                "fail",
                f"canonical must be the self URL {expected_canon}",
            )
        else:
            report.add(page_url, "canonical", "pass", f"canonical is self-referential ({expected_canon})")

    if parsed.h1 == 1:
        report.add(page_url, "h1", "pass", "exactly one h1")
    else:
        report.add(page_url, "h1", "fail", f"expected exactly one h1, found {parsed.h1}")

    nodes, ld_errors = collect_jsonld_nodes(parsed.ldjson_chunks)
    listing = is_listing_path(path) and not is_article_path(path)
    if ld_errors:
        report.add(page_url, "jsonld", "fail", "JSON-LD does not parse: " + "; ".join(ld_errors))
    elif not parsed.ldjson_chunks:
        report.add(page_url, "jsonld", "fail", "JSON-LD is missing")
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
        )
        today = today_jerusalem()
        if listing:
            if published or modified:
                report.add(
                    page_url,
                    "jsonld_dates",
                    "fail",
                    "listing pages have none; found datePublished/dateModified",
                )
            else:
                report.add(page_url, "jsonld_dates", "pass", "listing page has no article dates")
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
                report.add(page_url, "jsonld_dates", "fail", "; ".join(problems))
            else:
                report.add(
                    page_url,
                    "jsonld_dates",
                    "pass",
                    f"article dates valid and not in the future ({published[0]}, {modified[0]})",
                )
        else:
            report.add(page_url, "jsonld_dates", "pass", "no article dates on this page")

    twin = twin_path(path)
    has_twin = twin != path and twin_exists_locally(path, sha or "")
    sitemap_entry = sitemap.get(live_url(SITE_DEFAULT, path), {})
    sitemap_alts = sitemap_entry.get("hreflang") or {}
    if has_twin:
        expected = expected_hreflang(path, SITE_DEFAULT)
        missing = [lang for lang in ("en", "he", "x-default") if lang not in parsed.hreflang]
        mismatch = []
        for lang, href in expected.items():
            got = parsed.hreflang.get(lang, "")
            if got.rstrip("/") != href.rstrip("/"):
                mismatch.append(lang)
        twin_url = live_url(base, twin)
        twin_fetch = fetcher.fetch(twin_url)
        reciprocal_ok = False
        if twin_fetch.status == 200:
            twin_parsed = parse_page(twin_fetch.text())
            reciprocal_ok = all(
                twin_parsed.hreflang.get(lang, "").rstrip("/") == expected[lang].rstrip("/")
                for lang in ("en", "he", "x-default")
            )
        sitemap_ok = all(
            sitemap_alts.get(lang, "").rstrip("/") == expected[lang].rstrip("/")
            for lang in ("en", "he", "x-default")
        )
        if missing or mismatch or not reciprocal_ok or not sitemap_ok:
            detail = []
            if missing:
                detail.append("missing " + ",".join(missing))
            if mismatch:
                detail.append("page hreflang mismatch")
            if not reciprocal_ok:
                detail.append("twin is not reciprocal")
            if not sitemap_ok:
                detail.append("sitemap hreflang mismatch")
            report.add(page_url, "hreflang", "fail", "; ".join(detail))
        else:
            report.add(
                page_url,
                "hreflang",
                "pass",
                "hreflang en/he/x-default is reciprocal with the twin and matches the sitemap",
            )
    else:
        if sitemap_alts:
            report.add(
                page_url,
                "hreflang",
                "fail",
                "sitemap lists hreflang but this page has no twin",
            )
        elif parsed.hreflang:
            report.add(
                page_url,
                "hreflang",
                "pass",
                "no twin; page hreflang present without a pair requirement",
            )
        else:
            report.add(page_url, "hreflang", "pass", "no English/Hebrew twin")

    if GITHUB_IO.search(live_text):
        report.add(page_url, "no_github_io", "fail", "page contains a github.io link")
    else:
        report.add(page_url, "no_github_io", "pass", "no github.io links")

    check_share_image(report, fetcher, page_url, parsed, base)

    loc = live_url(SITE_DEFAULT, path)
    if loc not in sitemap:
        report.add(page_url, "sitemap_present", "fail", "URL is missing from sitemap.xml")
        report.add(page_url, "sitemap_lastmod", "fail", "no sitemap lastmod because the URL is missing")
    else:
        report.add(page_url, "sitemap_present", "pass", "present in sitemap.xml")
        lastmod = sitemap[loc]["lastmod"]
        parsed_lastmod = parse_w3c_date(lastmod)
        today = today_jerusalem()
        if parsed_lastmod is None:
            report.add(page_url, "sitemap_lastmod", "fail", f"lastmod {lastmod!r} is not a valid W3C date")
        elif parsed_lastmod > today:
            report.add(page_url, "sitemap_lastmod", "fail", "lastmod is in the future (Asia/Jerusalem)")
        elif path in changed_html and commit_day and lastmod[:10] != commit_day:
            report.add(
                page_url,
                "sitemap_lastmod",
                "fail",
                f"changed page lastmod {lastmod[:10]} does not equal the commit date {commit_day}",
            )
        else:
            extra = ""
            if path in changed_html and commit_day:
                extra = f" and equals the commit date {commit_day}"
            report.add(
                page_url,
                "sitemap_lastmod",
                "pass",
                f"lastmod {lastmod[:10]} is a valid W3C date, not in the future{extra}",
            )

    if is_writing_essay(path):
        slug = path[len("/writing/") : -len(".html")]
        newest = newest_feed_slugs(writing_index)
        rel_essay = f"writing/{slug}.html"
        links = feed_links(feed_xml)
        essay_url = live_url(SITE_DEFAULT, path)
        listed = sum(1 for link in links if link.rstrip("/") == essay_url.rstrip("/"))
        if rel_essay in newest:
            if listed == 1:
                report.add(page_url, "feed_listed", "pass", "listed once in feed.xml among the 20 newest English essays")
            else:
                report.add(
                    page_url,
                    "feed_listed",
                    "fail",
                    f"expected once in feed.xml among the 20 newest essays, found {listed}",
                )
        else:
            if listed:
                report.add(
                    page_url,
                    "feed_listed",
                    "fail",
                    "essay is not among the 20 newest but still appears in feed.xml",
                )
            else:
                report.add(
                    page_url,
                    "feed_listed",
                    "pass",
                    "not among the 20 newest English essays, and not listed in feed.xml",
                )
        if writing_index_links_essay(writing_index, slug):
            report.add(page_url, "writing_index_link", "pass", "linked from /writing/")
        else:
            report.add(page_url, "writing_index_link", "fail", "not linked from /writing/")
        pdfs = []
        for href in PDF_HREF.findall(live_text):
            pdf_url = absolute_url(base, href, page_url)
            if pdf_url not in pdfs:
                pdfs.append(pdf_url)
        if not pdfs:
            report.add(page_url, "printable_pdf", "info", "essay does not link a printable PDF")
        else:
            pdf_problems = []
            for pdf_url in pdfs:
                pdf_fetch = fetcher.fetch(pdf_url)
                if pdf_fetch.status != 200:
                    pdf_problems.append(f"printable returned HTTP {pdf_fetch.status or pdf_fetch.error}")
                elif pdf_fetch.content_type != "application/pdf":
                    pdf_problems.append(f"printable content-type is {pdf_fetch.content_type or 'missing'}")
                pdf_path = urlsplit(pdf_url).path
                listed_pdf = count_href(printables_index, pdf_path)
                if listed_pdf != 1:
                    pdf_problems.append(f"{pdf_path} is linked {listed_pdf} time(s) from /printables/")
            if pdf_problems:
                report.add(page_url, "printable_pdf", "fail", "; ".join(pdf_problems))
            else:
                report.add(
                    page_url,
                    "printable_pdf",
                    "pass",
                    "printable returns 200 application/pdf and is linked once from /printables/",
                )

    if is_election_path(path):
        hits = []
        for number, line in enumerate(live_text.splitlines(), 1):
            if ELECTION_FIGURE.search(line):
                hits.append(str(number))
        if hits:
            report.add(
                page_url,
                "election_figures",
                "warn",
                "digits-plus-seats/poll pattern for human review on line(s) " + ", ".join(hits),
            )
        else:
            report.add(page_url, "election_figures", "pass", "no digits-plus-seats/poll pattern")

    rel_added = rel_for_path(path)
    if rel_added in added and path.startswith("/torah/") and path.endswith(".html"):
        hubs = []
        if path.startswith("/torah/tehillim/"):
            hubs.append(("/torah/tehillim/", tehillim_index))
        else:
            hubs.append(("/torah/", torah_index))
        missing_hubs = []
        for hub_path, hub_html in hubs:
            if path not in hub_html and path.rstrip("/") not in hub_html:
                missing_hubs.append(hub_path)
        if missing_hubs:
            report.add(
                page_url,
                "torah_hub_link",
                "fail",
                "new /torah/ page is not linked from " + ", ".join(missing_hubs),
            )
        else:
            report.add(page_url, "torah_hub_link", "pass", "new /torah/ page is linked from its hub")


def check_sitewide(report, fetcher, base, sha, changed, added):
    sitemap_url = live_url(base, "/sitemap.xml")
    fetched = fetcher.fetch(sitemap_url)
    if fetched.status != 200:
        report.add(
            sitemap_url,
            "sitemap_status",
            "fail",
            f"sitemap.xml returned HTTP {fetched.status or fetched.error}",
        )
        sitemap = {}
        duplicates = []
        order = []
    else:
        report.add(sitemap_url, "sitemap_status", "pass", "sitemap.xml returns 200")
        try:
            sitemap, order, duplicates = parse_sitemap(fetched.text())
        except ET.ParseError as exc:
            report.add(sitemap_url, "sitemap_status", "fail", f"sitemap.xml is not valid XML: {exc}")
            sitemap, order, duplicates = {}, [], []
    if duplicates:
        report.add(
            sitemap_url,
            "sitemap_duplicates",
            "fail",
            f"{len(duplicates)} duplicate URL(s) in sitemap.xml",
        )
    else:
        report.add(sitemap_url, "sitemap_duplicates", "pass", "sitemap.xml has no duplicate URLs")

    parent = first_parent(sha) if sha else ""
    parent_urls = sitemap_urls_at(parent) if parent else set()
    live_urls = set(sitemap)
    added_urls = sorted(live_urls - parent_urls) if parent else []
    removed_urls = sorted(parent_urls - live_urls) if parent else []
    report.add(
        sitemap_url,
        "sitemap_count",
        "pass" if fetched.status == 200 else "fail",
        f"{len(live_urls)} URLs"
        + (
            f"; versus parent: {len(added_urls)} added, {len(removed_urls)} removed"
            if parent
            else ""
        ),
    )

    today = today_jerusalem()
    bad_lastmods = []
    future_lastmods = []
    for loc, entry in sitemap.items():
        parsed = parse_w3c_date(entry.get("lastmod") or "")
        if parsed is None:
            bad_lastmods.append(loc)
        elif parsed > today:
            future_lastmods.append(loc)
    if bad_lastmods or future_lastmods:
        detail = []
        if bad_lastmods:
            detail.append(f"{len(bad_lastmods)} lastmod value(s) are not valid W3C dates")
        if future_lastmods:
            detail.append(f"{len(future_lastmods)} lastmod value(s) are in the future")
        report.add(sitemap_url, "sitemap_lastmods", "fail", "; ".join(detail))
    else:
        report.add(
            sitemap_url,
            "sitemap_lastmods",
            "pass",
            "all lastmods are valid W3C dates and not in the future (Asia/Jerusalem)",
        )

    llms_url = live_url(base, "/llms.txt")
    llms = fetcher.fetch(llms_url)
    new_writing = [
        rel
        for rel in added
        if rel.startswith("writing/") and rel.endswith(".html") and rel not in NOT_ESSAYS
    ]
    if llms.status != 200:
        report.add(llms_url, "llms_txt", "fail", f"llms.txt returned HTTP {llms.status or llms.error}")
    elif new_writing:
        missing = []
        text = llms.text()
        for rel in new_writing:
            url = live_url(SITE_DEFAULT, public_path(rel))
            if url not in text and public_path(rel) not in text:
                missing.append(public_path(rel))
        if missing:
            report.add(
                llms_url,
                "llms_txt",
                "fail",
                "llms.txt does not list new /writing/ pages: " + ", ".join(missing),
            )
        else:
            report.add(
                llms_url,
                "llms_txt",
                "pass",
                f"llms.txt lists {len(new_writing)} new /writing/ page(s)",
            )
    else:
        report.add(llms_url, "llms_txt", "pass", "no new /writing/ pages to list in llms.txt")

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
        )
    else:
        report.add(sw_url, "sw_version", "fail", f"sw.js returned HTTP {sw_live.status or sw_live.error}")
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
            )
        else:
            report.add(
                sw_url,
                "sw_version_match",
                "fail",
                f"live VERSION {live_version!r} does not equal committed {committed_version!r}",
            )
    return sitemap


def fetch_text(fetcher, url):
    result = fetcher.fetch(url)
    if result.status != 200:
        return ""
    return result.text()


def run_checks(args):
    base = (args.base or SITE_DEFAULT).rstrip("/")
    sha = ""
    changed = []
    added = set()
    paths = []
    changed_html = set()
    commit_day = ""

    if args.pr:
        sha = pr_merge_commit(args.pr)
        if not sha:
            print(f"Could not resolve a merge commit for PR #{args.pr}.", file=sys.stderr)
            return 1
    elif args.commit:
        sha = resolve_commit(args.commit)
        if not sha:
            print(f"Could not resolve commit {args.commit}.", file=sys.stderr)
            return 1

    report = Report(commit=sha)
    fetcher = Fetcher()

    if sha:
        changed = changed_files(sha)
        added = added_files(sha)
        commit_day = commit_date_jerusalem(sha)
        paths, changed_html = expand_targets(changed, added, sha, base)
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
        if not sha:
            sha = resolve_commit("HEAD")
            report.commit = sha
            commit_day = commit_date_jerusalem(sha) if sha else ""

    if args.wait_deploy and sha:
        wait_for_deploy(fetcher, base, sha, changed or [rel_for_path(p) for p in paths], args.wait_deploy, report)

    sitemap = check_sitewide(report, fetcher, base, sha, changed, added)
    writing_index = fetch_text(fetcher, live_url(base, "/writing/"))
    printables_index = fetch_text(fetcher, live_url(base, "/printables/"))
    feed_xml = fetch_text(fetcher, live_url(base, "/feed.xml"))
    torah_index = fetch_text(fetcher, live_url(base, "/torah/"))
    tehillim_index = fetch_text(fetcher, live_url(base, "/torah/tehillim/"))

    for path in paths:
        check_html_page(
            report,
            fetcher,
            base,
            path,
            sha,
            sitemap,
            changed_html,
            commit_day,
            writing_index,
            printables_index,
            feed_xml,
            torah_index,
            tehillim_index,
            added,
        )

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
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print(f"Wrote {args.json}")
    return 1 if fails else 0


def run_self_test():
    failures = []

    def expect(cond, message):
        if not cond:
            failures.append(message)

    expect(public_path("index.html") == "/", "index.html maps to /")
    expect(public_path("writing/index.html") == "/writing/", "writing/index.html maps to /writing/")
    expect(
        public_path("writing/transcending-the-cube-saturn-sabbath.html")
        == "/writing/transcending-the-cube-saturn-sabbath.html",
        ".html paths stay as .html",
    )
    expect(
        twin_path("/writing/the-storm-tossed-banner.html") == "/he/writing/aniyah-soarah/",
        "HE_EN_PAIRS maps the English essay to its Hebrew twin",
    )
    expect(
        twin_path("/he/writing/aniyah-soarah/") == "/writing/the-storm-tossed-banner.html",
        "HE_EN_PAIRS maps the Hebrew essay to its English twin",
    )
    expect(twin_path("/writing/") == "/he/writing/", "path-mirrored writing listings are twins")
    expect("HE_EN_PAIRS" in open(os.path.join(ROOT, "scripts", "build-sitemap.py"), encoding="utf-8").read(), "build-sitemap.py still defines HE_EN_PAIRS")

    sample = """<!DOCTYPE html><html><head>
    <title>Sample Essay · Aryeh Leib Thorne Toren</title>
    <meta property="og:title" content="Sample Essay · Aryeh Leib Thorne Toren" />
    <meta name="description" content="A description that is comfortably between fifty and one hundred and sixty characters long for the self-test." />
    <link rel="canonical" href="https://aryehleibtoren.com/writing/sample-essay.html" />
    <meta property="og:image" content="https://aryehleibtoren.com/images/og/default.png" />
    <meta name="twitter:image" content="https://aryehleibtoren.com/images/og/default.png" />
    <script type="application/ld+json">{"@type":"BlogPosting","datePublished":"2026-12-28","dateModified":"2026-12-28"}</script>
    </head><body><h1>Sample Essay</h1>
    <p>See line with 61 seats for the election scanner.</p>
    </body></html>"""
    parsed = parse_page(sample)
    expect(parsed.title == "Sample Essay · Aryeh Leib Thorne Toren", "parser reads title")
    expect(parsed.og_title == parsed.title, "parser reads og:title")
    expect(parsed.h1 == 1, "parser counts one h1")
    expect(parsed.canonicals == ["https://aryehleibtoren.com/writing/sample-essay.html"], "parser reads canonical")
    nodes, errors = collect_jsonld_nodes(parsed.ldjson_chunks)
    expect(not errors, "JSON-LD parses")
    expect("BlogPosting" in jsonld_types(nodes), "JSON-LD types reported")
    published, modified = jsonld_dates(nodes)
    expect(published == ["2026-12-28"] and modified == ["2026-12-28"], "JSON-LD dates reported")
    expect(share_image_is_default(parsed.og_image), "default share image detected")
    hits = [n for n, line in enumerate(sample.splitlines(), 1) if ELECTION_FIGURE.search(line)]
    expect(hits, "election figure pattern matches digits-plus-seats")
    detail = "digits-plus-seats/poll pattern for human review on line(s) " + ", ".join(str(n) for n in hits)
    expect("61" not in detail, "election warn detail does not print the figure")

    sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
            xmlns:xhtml="http://www.w3.org/1999/xhtml">
      <url><loc>https://aryehleibtoren.com/writing/</loc><lastmod>2026-12-29</lastmod>
        <xhtml:link rel="alternate" hreflang="en" href="https://aryehleibtoren.com/writing/" />
        <xhtml:link rel="alternate" hreflang="he" href="https://aryehleibtoren.com/he/writing/" />
        <xhtml:link rel="alternate" hreflang="x-default" href="https://aryehleibtoren.com/writing/" />
      </url>
      <url><loc>https://aryehleibtoren.com/writing/</loc><lastmod>2026-12-29</lastmod></url>
    </urlset>"""
    entries, order, duplicates = parse_sitemap(sitemap)
    expect(duplicates == ["https://aryehleibtoren.com/writing/"], "duplicate sitemap URLs detected")
    expect(parse_w3c_date("2026-12-29") == date(2026, 12, 29), "W3C date parses")
    expect(parse_w3c_date("not-a-date") is None, "invalid lastmod rejected")
    future = (today_jerusalem() + timedelta(days=2)).isoformat()
    expect(parse_w3c_date(future) > today_jerusalem(), "future lastmod detected")
    expect(normalize_text("a\n  b") == "a b", "whitespace is normalised")
    expect(host_is_flaky("https://www.euronews.com/story"), "euronews is a flaky host")
    expect(host_is_flaky("https://www.washingtonpost.com/story"), "washingtonpost is a flaky host")
    expect(host_is_flaky("https://penelope.uchicago.edu/josephus/"), "josephus is a flaky host")
    expect(not host_is_flaky("https://aryehleibtoren.com/writing/"), "site host is not flaky")

    listing = parse_page(
        """<html><head><title>Writing · Aryeh Leib Thorne Toren</title>
        <script type="application/ld+json">{"@type":"CollectionPage"}</script>
        </head><body><h1>Writing</h1></body></html>"""
    )
    nodes, errors = collect_jsonld_nodes(listing.ldjson_chunks)
    published, modified = jsonld_dates(nodes)
    expect(not published and not modified, "listing JSON-LD has no article dates")

    report = Report(commit="abc")
    report.add("https://aryehleibtoren.com/writing/sample.html", "share_image", "info", "default share image (accepted)")
    payload = report.payload()
    expect(payload["commit"] == "abc", "JSON commit field")
    expect(payload["checked_at"].endswith("+02:00") or payload["checked_at"].endswith("+03:00"), "checked_at uses Asia/Jerusalem offset")
    expect(set(payload["summary"]) == {"pass", "fail", "warn", "info"}, "summary keys")
    expect(payload["results"][0]["status"] == "info", "default share image is info, not fail")
    expect(payload["summary"]["fail"] == 0, "info does not count as fail")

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
        default=0,
        metavar="SECONDS",
        help="Poll until live changed files match the commit, then fail on timeout",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run offline self-tests; never contacts the live site",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    if not args.pr and not args.commit and not args.urls:
        parser.error("pass --pr, --commit, --urls, or --self-test")
    return run_checks(args)


if __name__ == "__main__":
    sys.exit(main())
