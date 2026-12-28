#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup


# ==========================================================
# CONFIG
# ==========================================================

INDEX_PATH = Path("index.json")
MANIFEST_PATH = Path("substack_manifest.json")

STATUS_JSON_PATH = Path("substack_status.json")
STATUS_MD_PATH = Path("SUBSTACK_STATUS.md")
README_PATH = Path("README.md")

DEFAULT_SUBSTACK_BASE = "https://netcreat.substack.com"

RECENT_DAYS = 90

REQUEST_TIMEOUT = 30
REQUEST_RETRIES = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/153.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
}


# ==========================================================
# BASIC HELPERS
# ==========================================================

def load_json(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Required file not found: {path}")

    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write(path: Path, content: str) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(path)


def canonical_url(value: str) -> str:
    """
    Normalize a public URL for comparison:
    - remove query string
    - remove fragment
    - remove trailing slash except site root
    """
    value = (value or "").strip()
    if not value:
        return ""

    parts = urlsplit(value)

    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")

    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            path,
            "",
            "",
        )
    )


def md_escape(value) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\n", " ").replace("\r", " ")
    text = text.replace("|", r"\|")
    return text.strip()


def parse_date(value: str | None) -> date | None:
    if not value:
        return None

    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def status_sort_key(item: dict):
    # Newest Naver posts first.
    return (
        item["naver"].get("published_date") or "",
        item["naver"].get("logNo") or "",
    )


# ==========================================================
# HTTP
# ==========================================================

def get_html(url: str) -> str:
    last_error = None

    for attempt in range(REQUEST_RETRIES):
        try:
            response = requests.get(
                url,
                headers=HEADERS,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            return response.text

        except Exception as exc:
            last_error = exc
            if getattr(getattr(exc, "response", None), "status_code", None) in (401, 403, 404):
                break

            if attempt < REQUEST_RETRIES - 1:
                wait = 2 ** attempt
                print(f"Retrying {url} in {wait}s: {exc}")
                time.sleep(wait)

    raise RuntimeError(f"Could not fetch {url}: {last_error}")


def get_json(url: str):
    last_error = None

    headers = dict(HEADERS)
    headers["Accept"] = "application/json,text/plain,*/*"

    for attempt in range(REQUEST_RETRIES):
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            return response.json()

        except Exception as exc:
            last_error = exc
            if getattr(getattr(exc, "response", None), "status_code", None) in (401, 403, 404):
                break

            if attempt < REQUEST_RETRIES - 1:
                wait = 2 ** attempt
                print(f"Retrying JSON {url} in {wait}s: {exc}")
                time.sleep(wait)

    raise RuntimeError(f"Could not fetch JSON {url}: {last_error}")


def get_rss(url: str) -> str:
    """
    Fetch RSS/XML with feed-reader-oriented headers.
    This is intentionally separate from normal HTML requests because
    some CDNs/WAFs classify RSS requests differently.
    """
    last_error = None

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; 4FIRE-Substack-RSS/1.0; +https://github.com/netcreat/4FIRE-blog-archive)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Connection": "close",
    }

    for attempt in range(REQUEST_RETRIES):
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=True,
            )
            response.raise_for_status()
            return response.text

        except Exception as exc:
            last_error = exc
            if getattr(getattr(exc, "response", None), "status_code", None) in (401, 403, 404):
                break

            if attempt < REQUEST_RETRIES - 1:
                wait = 2 ** attempt
                print(f"Retrying RSS {url} in {wait}s: {exc}")
                time.sleep(wait)

    raise RuntimeError(f"Could not fetch RSS {url}: {last_error}")


# ==========================================================
# SUBSTACK PUBLIC DISCOVERY
# ==========================================================

def recent_rss_posts(base_url):
    # Only the public publication feed URL is sent to the RSS reader.
    feed = DEFAULT_SUBSTACK_BASE + "/feed"
    if base_url != DEFAULT_SUBSTACK_BASE:
        raise ValueError("Unrecognized publication")
    data = get_json("https://api.rss2json.com/v1/api.json?rss_url=" + quote(feed, safe=""))
    if data.get("status") != "ok" or data.get("feed", {}).get("url") != feed:
        raise ValueError("RSS publication mismatch")
    posts = {}
    for entry in data.get("items", []):
        url = canonical_url(entry.get("link"))
        if not re.fullmatch(re.escape(base_url) + r"/p/[A-Za-z0-9_-]+", url):
            continue
        day = parse_date((entry.get("pubDate") or "")[:10])
        if not day or not entry.get("title"):
            continue
        body = entry.get("content") or entry.get("description") or ""
        posts[url] = {
            "url": url, "title": entry["title"], "sitemap_year": str(day.year),
            "published_date": day.isoformat(),
            "post_id": substack_post_id({"url": entry.get("guid")}),
            "_rss_fingerprint": article_fingerprint(body, day.isoformat()),
        }
    if not posts:
        raise ValueError("No valid RSS entries")
    return posts


def discover_substack_posts(base_url: str) -> tuple[dict, dict]:
    """
    Discover PUBLIC Substack posts.

    Preferred source:
      /sitemap and /sitemap/YYYY

    Fallbacks:
      direct current/previous-year sitemap pages
      /feed for recent posts

    A partial discovery is still useful for finding newly published posts.
    Drafts and scheduled/unpublished posts are intentionally invisible.
    """

    import xml.etree.ElementTree as ET

    # canonical_url() preserves "/" for a site root.
    # Strip it here so endpoint construction never produces
    # "https://host//sitemap" or "https://host//feed".
    base_url = canonical_url(base_url).rstrip("/")

    fetch_info = {
        "ok": False,
        "root_url": f"{base_url}/sitemap",
        "year_pages": [],
        "sources_used": [],
        "errors": [],
        "error": None,
    }

    public_posts = {}
    year_pages = []

    # ------------------------------------------------------
    # 0. Try the machine-readable XML sitemap first.
    #
    # This is the canonical source when a Substack publication
    # exposes one. Some publications do not expose sitemap.xml,
    # so failure here is non-fatal and we fall back below.
    # ------------------------------------------------------

    try:
        xml_url = f"{base_url}/sitemap.xml"
        xml_text = get_html(xml_url)

        root = ET.fromstring(xml_text)

        # Handle either:
        #   <urlset><url><loc>...</loc></url>...</urlset>
        # or:
        #   <sitemapindex><sitemap><loc>...</loc></sitemap>...</sitemapindex>
        root_name = root.tag.rsplit("}", 1)[-1].lower()

        xml_pages = []

        if root_name == "sitemapindex":
            for node in root.iter():
                if node.tag.rsplit("}", 1)[-1].lower() == "loc" and node.text:
                    child = canonical_url(node.text.strip())
                    if child:
                        xml_pages.append(child)

        elif root_name == "urlset":
            xml_pages = [xml_url]

        def parse_urlset(xml_body: str):
            parsed = ET.fromstring(xml_body)

            for url_node in parsed.iter():
                if url_node.tag.rsplit("}", 1)[-1].lower() != "url":
                    continue

                loc = None
                lastmod = None

                for child in list(url_node):
                    name = child.tag.rsplit("}", 1)[-1].lower()

                    if name == "loc" and child.text:
                        loc = canonical_url(child.text.strip())

                    elif name == "lastmod" and child.text:
                        lastmod = child.text.strip()

                if not loc or not loc.startswith(f"{base_url}/p/"):
                    continue

                public_posts[loc] = {
                    "title": public_posts.get(loc, {}).get("title"),
                    "url": loc,
                    "sitemap_year": (
                        str(lastmod)[:4]
                        if lastmod
                        else None
                    ),
                    "published_date": (
                        str(lastmod)[:10]
                        if lastmod
                        else None
                    ),
                }

        for page_url in xml_pages:
            body = xml_text if page_url == xml_url else get_html(page_url)
            parse_urlset(body)
            fetch_info["sources_used"].append(page_url)

    except Exception as exc:
        fetch_info["errors"].append(
            f"sitemap.xml: {exc}"
        )

    # ------------------------------------------------------
    # 1. Prefer Substack's public JSON posts endpoint.
    #
    # The HTML sitemap/feed can return 403 to GitHub-hosted
    # runners even when they are publicly readable in a
    # normal browser. The publication-scoped JSON listing is
    # a better discovery source for automation.
    # ------------------------------------------------------

    try:
        offset = 0
        limit = 100

        while True:
            api_url = (
                f"{base_url}/api/v1/posts"
                f"?limit={limit}&offset={offset}"
            )

            payload = get_json(api_url)

            if isinstance(payload, list):
                items = payload
            elif isinstance(payload, dict):
                items = (
                    payload.get("posts")
                    or payload.get("items")
                    or []
                )
            else:
                items = []

            if not items:
                break

            for post in items:
                if not isinstance(post, dict):
                    continue

                raw_url = (
                    post.get("canonical_url")
                    or post.get("canonicalUrl")
                    or post.get("url")
                )

                slug = post.get("slug")

                if not raw_url and slug:
                    raw_url = f"{base_url}/p/{slug}"

                href = canonical_url(
                    raw_url or ""
                )

                if not href.startswith(
                    f"{base_url}/p/"
                ):
                    continue

                post_date = (
                    post.get("post_date")
                    or post.get("postDate")
                    or post.get("published_at")
                    or post.get("publishedAt")
                )

                public_posts[href] = {
                    **public_posts.get(href, {}),
                    "post_id": substack_post_id({"post_id": post.get("id")}),
                    "title":
                        post.get("title"),

                    "url":
                        href,

                    "sitemap_year":
                        str(post_date)[:4]
                        if post_date
                        else None,

                    "published_date":
                        str(post_date)[:10]
                        if post_date
                        else None,

                    "slug":
                        slug,
                }

            fetch_info["sources_used"].append(
                api_url
            )

            if len(items) < limit:
                break

            offset += limit

            # Defensive ceiling. This publication is far below
            # this size, and it prevents accidental endless loops
            # if Substack changes pagination semantics.
            if offset >= 5000:
                break

    except Exception as exc:
        fetch_info["errors"].append(
            f"posts API: {exc}"
        )

    # ------------------------------------------------------
    # 2. Try root sitemap
    # ------------------------------------------------------

    try:
        root_html = get_html(
            f"{base_url}/sitemap"
        )

        root_soup = BeautifulSoup(
            root_html,
            "html.parser",
        )

        for anchor in root_soup.find_all(
            "a",
            href=True,
        ):
            href = canonical_url(
                urljoin(
                    f"{base_url}/sitemap",
                    anchor["href"],
                )
            )

            if re.fullmatch(
                re.escape(base_url)
                + r"/sitemap/\d{4}",
                href,
            ):
                year_pages.append(href)

        fetch_info["sources_used"].append(
            f"{base_url}/sitemap"
        )

    except Exception as exc:
        fetch_info["errors"].append(
            f"root sitemap: {exc}"
        )

    # ------------------------------------------------------
    # 3. Direct year-page fallback
    #
    # Even if /sitemap is blocked from a GitHub runner,
    # /sitemap/YYYY may still work.
    # ------------------------------------------------------

    current_year = datetime.now(
        timezone.utc
    ).year

    for year in range(
        current_year,
        current_year - 3,
        -1,
    ):
        candidate = (
            f"{base_url}/sitemap/{year}"
        )

        if candidate not in year_pages:
            year_pages.append(candidate)

    year_pages = list(
        dict.fromkeys(
            year_pages
        )
    )

    successful_year_pages = []

    for year_url in year_pages:
        try:
            html = get_html(year_url)

            soup = BeautifulSoup(
                html,
                "html.parser",
            )

            year_match = re.search(
                r"/sitemap/(\d{4})$",
                year_url,
            )

            sitemap_year = (
                year_match.group(1)
                if year_match
                else None
            )

            found_on_page = 0

            for anchor in soup.find_all(
                "a",
                href=True,
            ):
                href = canonical_url(
                    urljoin(
                        year_url,
                        anchor["href"],
                    )
                )

                if not href.startswith(
                    f"{base_url}/p/"
                ):
                    continue

                title = anchor.get_text(
                    " ",
                    strip=True,
                )

                public_posts[href] = {
                    **public_posts.get(href, {}),
                    "title":
                        title or public_posts.get(href, {}).get("title"),

                    "url":
                        href,

                    "sitemap_year":
                        sitemap_year,
                }

                found_on_page += 1

            if found_on_page:
                successful_year_pages.append(
                    year_url
                )

                fetch_info[
                    "sources_used"
                ].append(
                    year_url
                )

        except Exception as exc:
            fetch_info["errors"].append(
                f"{year_url}: {exc}"
            )

    fetch_info["year_pages"] = (
        successful_year_pages
    )

    # ------------------------------------------------------
    # 4. Public archive / homepage fallback
    #
    # These are browser-facing pages. Some hosts may allow them
    # even when sitemap/API/feed endpoints reject GitHub-hosted
    # runners. We parse any /p/... links we can find.
    # ------------------------------------------------------

    for page_url in (
        f"{base_url}/archive?sort=new",
        base_url,
    ):
        try:
            html = get_html(page_url)
            soup = BeautifulSoup(
                html,
                "html.parser",
            )

            found = 0

            for anchor in soup.find_all(
                "a",
                href=True,
            ):
                href = canonical_url(
                    urljoin(
                        page_url,
                        anchor["href"],
                    )
                )

                if not href.startswith(
                    f"{base_url}/p/"
                ):
                    continue

                title = anchor.get_text(
                    " ",
                    strip=True,
                )

                existing = (
                    public_posts.get(
                        href,
                        {}
                    )
                )

                public_posts[href] = {
                    **existing,
                    "title":
                        title
                        or existing.get(
                            "title"
                        ),

                    "url":
                        href,

                    "sitemap_year":
                        existing.get(
                            "sitemap_year"
                        ),

                    "published_date":
                        existing.get(
                            "published_date"
                        ),
                }

                found += 1

            fetch_info[
                "sources_used"
            ].append(
                page_url
            )

            print(
                f"Public page probe: "
                f"{page_url} -> "
                f"{found} post links"
            )

        except Exception as exc:
            fetch_info["errors"].append(
                f"{page_url}: {exc}"
            )

    # ------------------------------------------------------
    # 5. RSS fallback for recent posts
    #
    # This is especially useful for future automatic matching:
    # even if sitemap pages are temporarily blocked, a freshly
    # published article can still be discovered from /feed.
    # ------------------------------------------------------

    try:
        feed_url = f"{base_url}/feed"
        feed_text = get_rss(feed_url)

        root = ET.fromstring(
            feed_text
        )

        channel = root.find(
            "channel"
        )

        if channel is not None:
            for item in channel.findall(
                "item"
            ):
                link = (
                    item.findtext("link")
                    or ""
                ).strip()

                title = (
                    item.findtext("title")
                    or ""
                ).strip()

                href = canonical_url(
                    link
                )

                if not href.startswith(
                    f"{base_url}/p/"
                ):
                    continue

                existing = (
                    public_posts.get(
                        href,
                        {}
                    )
                )

                body = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description") or ""
                rss_date = existing.get("published_date")
                if not rss_date and item.findtext("pubDate"):
                    from email.utils import parsedate_to_datetime
                    try:
                        rss_date = parsedate_to_datetime(item.findtext("pubDate")).date().isoformat()
                    except (TypeError, ValueError):
                        pass
                public_posts[href] = {
                    **existing,
                    "title": title or existing.get("title"),
                    "url": href,
                    "sitemap_year": existing.get("sitemap_year") or (rss_date or "")[:4] or None,
                    "published_date": rss_date,
                    "post_id": existing.get("post_id") or substack_post_id({"url": item.findtext("guid")}),
                    **({"_rss_fingerprint": article_fingerprint(body, rss_date)} if body else {}),
                }

            fetch_info[
                "sources_used"
            ].append(
                feed_url
            )

    except Exception as exc:
        fetch_info["errors"].append(
            f"feed: {exc}"
        )

    if not public_posts:
        try:
            public_posts = recent_rss_posts(base_url)
            fetch_info["sources_used"].append("rss2json: " + base_url + "/feed")
            fetch_info["partial"] = True
            fetch_info["latest_post"] = max(p["published_date"] for p in public_posts.values())
        except Exception as exc:
            fetch_info["errors"].append(f"RSS reader: {exc}")

    fetch_info["ok"] = bool(
        public_posts
    )

    if not fetch_info["ok"]:
        fetch_info["error"] = "; ".join(
            fetch_info["errors"]
        )

    return public_posts, fetch_info


# ==========================================================
# AUTO-MATCH NEW PUBLIC SUBSTACK POSTS
# ==========================================================

IGNORED_FINGERPRINT_HOSTS = (
    "naver.com",
    "pstatic.net",
    "substack.com",
    "substackcdn.com",
    "github.com",
    "githubusercontent.com",
)

IGNORED_URL_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".ico", ".mp4", ".mov", ".webm",
)


def fingerprint_urls(text: str) -> set[str]:
    """
    Extract stable external source URLs from Markdown/HTML-like text.

    These source links survive Korean -> English translation much more
    reliably than titles do, so they are useful as a language-independent
    fingerprint.
    """
    found = set()

    for raw in re.findall(r"https?://[^\s<>\"'\]\)]+", text or ""):
        raw = raw.rstrip(".,;:!?")
        url = canonical_url(raw)

        if not url:
            continue

        parts = urlsplit(url)
        host = parts.netloc.lower()

        if any(
            host == ignored
            or host.endswith("." + ignored)
            for ignored in IGNORED_FINGERPRINT_HOSTS
        ):
            continue

        if parts.path.lower().endswith(IGNORED_URL_SUFFIXES):
            continue

        found.add(url)

    return found


def fingerprint_ids(text: str) -> set[str]:
    """
    Extract distinctive uppercase identifiers such as:
      FAASQ, QZBP, RFP-ACT-SACT-26-81, NVAQC, QED-C

    Very generic tokens are ignored.
    """
    ignored = {
        "THE", "AND", "FOR", "WITH", "FROM",
        "HTTP", "HTTPS", "WWW",
        "USD", "EUR",
    }

    result = set()

    for token in re.findall(
        r"\b[A-Z][A-Z0-9-]{2,}\b",
        text or "",
    ):
        if token in ignored:
            continue

        if re.fullmatch(r"20\d{2}", token):
            continue

        result.add(token)

    return result


def substack_post_id(entry: dict) -> str | None:
    """Use a numeric post ID, or the verified Substack reader-route alias."""
    value = str(entry.get("post_id") or "")
    if re.fullmatch(r"[0-9]+", value):
        return value
    parts = urlsplit(canonical_url(entry.get("url")))
    if parts.netloc in {"substack.com", "www.substack.com"}:
        match = re.fullmatch(r"/home/post/p-([0-9]+)", parts.path)
        if match:
            return match.group(1)
    return None


def post_identity(entry: dict) -> set[str]:
    keys = set()
    url = canonical_url(entry.get("url"))
    post_id = substack_post_id(entry)
    if url:
        keys.add("url:" + url)
    if post_id:
        keys.add("id:" + post_id)
    return keys


def naver_original_id(url: str) -> str | None:
    """Accept only this author's exact Naver post URLs, not arbitrary logNo strings."""
    try:
        parts = urlsplit(url.strip().rstrip(".,;"))
    except ValueError:
        return None
    if parts.scheme not in {"https", "http"} or parts.netloc.lower() not in {"blog.naver.com", "m.blog.naver.com"}:
        return None
    match = re.fullmatch(r"/4-fire/([0-9]{9,14})/?", parts.path)
    if match:
        return match.group(1)
    if parts.path.lower() == "/postview.naver":
        query = parse_qs(parts.query)
        ids = query.get("logNo", [])
        if query.get("blogId") == ["4-fire"] and len(ids) == 1 and re.fullmatch(r"[0-9]{9,14}", ids[0]):
            return ids[0]
    return None


ORIGINAL_LABEL = re.compile(
    r"^(?:original\s+(?:(?:korean|naver)\s+)?(?:version|post|article|source)s?"
    r"|korean\s+originals?|(?:네이버|한글|한국어)\s*원문|원문(?:\s*링크)?)\s*(?:[:：–—-]|$)",
    re.IGNORECASE,
)


def extract_original_naver_ids(body: str) -> list[str]:
    """Only explicit original labels or an opening bare source URL can publish.

    Related-post links, later citations, arbitrary JSON metadata and a common
    external source are never proof of a translation relationship.
    """
    if not body:
        return []
    if (original := naver_original_id(body)):
        return [original]
    soup = BeautifulSoup(body, "html.parser")
    for unwanted in soup(["script", "style", "nav", "footer", "aside"]):
        unwanted.decompose()
    blocks = soup.find_all(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"])
    if blocks:
        # Select leaf blocks so nested lists/quotes do not repeat links.
        blocks = [block for block in blocks if not block.find(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"])]
        entries = [(block.get_text(" ", strip=True), [a.get("href", "") for a in block.find_all("a", href=True)],
                    bool(block.find("a", href=True)) and block.get_text(" ", strip=True) == " ".join(a.get_text(" ", strip=True) for a in block.find_all("a", href=True))) for block in blocks]
    else:
        entries = [(line.strip(), [], False) for line in soup.get_text("\n").splitlines()]
        if not entries or (len(entries) == 1 and soup.find("a", href=True)):
            entries = [(soup.get_text(" ", strip=True), [a.get("href", "") for a in soup.find_all("a", href=True)], False)]
    result = set()
    original_section = False
    seen_text = False
    for label, hrefs, pure_link in entries:
        if not label:
            continue
        raw_urls = re.findall(r"https?://[^\s<>\"'\]\)]+", label)
        ids = {found for url in hrefs + raw_urls if (found := naver_original_id(url))}
        is_label = bool(ORIGINAL_LABEL.match(label))
        bare_url = bool(naver_original_id(label))
        original_list_item = bool(ids) and (bare_url or pure_link)
        opening_original = not seen_text and bare_url
        if is_label or (original_section and original_list_item) or opening_original:
            result.update(ids)
        # Consecutive source-only rows in the opening or original section
        # can be intentional combined editions. Do not publish the first alone.
        original_section = is_label or opening_original or (original_section and original_list_item)
        seen_text = True
    return sorted(result)


def article_fingerprint(body: str, published_date: str | None, post_id=None) -> dict:
    return {"urls": fingerprint_urls(body), "ids": fingerprint_ids(body),
            "original_naver_ids": extract_original_naver_ids(body),
            "published_date": published_date, "post_id": substack_post_id({"post_id": post_id})}


def read_naver_fingerprint(post: dict) -> dict:
    archive = post.get("archive")
    text = ""

    if archive:
        path = Path(archive)

        if path.exists():
            try:
                text = path.read_text(
                    encoding="utf-8"
                )
            except Exception:
                text = ""

    # Include metadata/title even if the Markdown file is missing.
    text = (
        str(post.get("title") or "")
        + "\n"
        + str(post.get("source") or "")
        + "\n"
        + text
    )

    return {
        "urls": fingerprint_urls(text),
        "ids": fingerprint_ids(text),
    }


def fetch_substack_fingerprint(url: str) -> dict:
    """
    Build a fingerprint for a public Substack post.

    Prefer the publication-scoped JSON post endpoint because
    GitHub-hosted runners can receive 403 responses for normal
    HTML article pages. Fall back to the HTML page if needed.
    """

    url = canonical_url(url)
    parts = urlsplit(url)

    slug_match = re.match(
        r"^/p/([^/?#]+)",
        parts.path or "",
    )

    slug = (
        slug_match.group(1)
        if slug_match
        else None
    )

    combined = ""
    article_body = ""
    post_id = None
    published_date = None

    if slug:
        api_url = (
            f"{parts.scheme}://{parts.netloc}"
            f"/api/v1/posts/{slug}"
        )

        try:
            payload = get_json(api_url)

            if isinstance(payload, dict):
                post = (
                    payload.get("post")
                    if isinstance(
                        payload.get("post"),
                        dict,
                    )
                    else payload
                )

                article_body = str(post.get("body_html") or "")
                post_id = substack_post_id({"post_id": post.get("id")})
                text_parts = [
                    str(post.get("title") or ""),
                    str(post.get("subtitle") or ""),
                    str(post.get("description") or ""),
                    article_body,
                ]

                combined = "\n".join(
                    text_parts
                )

                post_date = (
                    post.get("post_date")
                    or post.get("postDate")
                    or post.get("published_at")
                    or post.get("publishedAt")
                )

                if post_date:
                    published_date = str(
                        post_date
                    )[:10]

        except Exception as exc:
            print(
                f"  JSON post endpoint failed: {exc}"
            )

    # Fallback to the normal public article page.
    if not article_body:
        html = get_html(url)
        soup = BeautifulSoup(
            html,
            "html.parser",
        )

        body = soup.select_one(".body.markup, .post-content, article")
        article_body = str(body) if body is not None else ""
        links = []

        for anchor in soup.find_all(
            "a",
            href=True,
        ):
            links.append(
                urljoin(
                    url,
                    anchor.get("href"),
                )
            )

        visible_text = soup.get_text(
            " ",
            strip=True,
        )

        combined = (
            html
            + "\n"
            + visible_text
            + "\n"
            + "\n".join(links)
        )

        selectors = [
            ('meta', {'property': 'article:published_time'}),
            ('meta', {'name': 'article:published_time'}),
            ('meta', {'property': 'og:published_time'}),
        ]

        for tag_name, attrs in selectors:
            tag = soup.find(
                tag_name,
                attrs=attrs,
            )

            if tag and tag.get("content"):
                published_date = str(
                    tag.get("content")
                )[:10]
                break

        if not published_date:
            time_tag = soup.find(
                "time",
                attrs={"datetime": True},
            )

            if time_tag:
                published_date = str(
                    time_tag.get("datetime")
                )[:10]

    return {
        "urls": fingerprint_urls(
            combined
        ),
        "ids": fingerprint_ids(
            combined
        ),
        "original_naver_ids": extract_original_naver_ids(article_body),
        "post_id": post_id,
        "published_date":
            published_date,
    }


def auto_match_unmapped_substack(naver_index: dict, manifest: dict, public_posts: dict) -> list[dict]:
    """Publish only an unambiguous explicit original backlink.

    Deduplicate by URL and stable post ID, including reader-route aliases.
    Shared citations/keywords are review evidence only, never Published. If
    a backlink points to an already mapped/unknown original, stop rather than
    falling through to another Naver article. Multiple originals are left for
    deliberate split/combined editorial mapping.
    """
    mappings = get_manifest_mapping(manifest)
    referenced = set()
    for mapping in mappings.values():
        for entry in mapping.get("substack", []):
            referenced.update(post_identity(entry))
    naver_posts = {str(post["logNo"]): post for post in naver_index.get("posts", []) if post.get("logNo")}
    candidates = {key: post for key, post in naver_posts.items() if key not in mappings}
    changes = []
    fingerprints = None
    for url, item in public_posts.items():
        identity = post_identity({**item, "url": url})
        if identity & referenced:
            continue
        try:
            fp = item.get("_rss_fingerprint") or fetch_substack_fingerprint(url)
        except Exception as exc:
            item["match_review"] = {"reason": "article_unavailable"}
            print(f"  Could not inspect Substack article: {exc}")
            continue
        post_id = substack_post_id({"post_id": fp.get("post_id")}) or substack_post_id(item)
        if post_id:
            item["post_id"] = post_id
            identity.add("id:" + post_id)
        if identity & referenced:
            continue
        originals = sorted(set(fp.get("original_naver_ids") or []))
        if len(originals) != 1 or originals[0] not in candidates:
            if originals:
                item["match_review"] = {"reason": "multiple_originals" if len(originals) > 1 else "original_already_mapped_or_unknown", "original_naver_ids": originals}
            else:
                if fingerprints is None:
                    fingerprints = {key: read_naver_fingerprint(post) for key, post in candidates.items()}
                scores = []
                for key, nfp in fingerprints.items():
                    if key not in candidates:
                        continue
                    urls = fp.get("urls", set()) & nfp["urls"]
                    ids = fp.get("ids", set()) & nfp["ids"]
                    if len(urls) >= 2 or (urls and len(ids) >= 2):
                        scores.append({"logNo": key, "score": len(urls)*100+len(ids)*10,
                                       "shared_urls": sorted(urls), "shared_identifiers": sorted(ids)})
                item["match_review"] = {"reason": "no_explicit_original", "candidates": sorted(scores, key=lambda x: x["score"], reverse=True)[:3]}
            continue
        chosen = originals[0]
        entry = {"title": item.get("title"), "url": url, "published_date": fp.get("published_date") or item.get("published_date")}
        if post_id:
            entry["post_id"] = post_id
        mappings[chosen] = {"status": "published", "relationship": "one_to_one", "substack": [entry],
                            "auto_match": {"method": "direct_naver_logNo", "score": 10000,
                                           "matched_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}}
        changes.append({"logNo": chosen, "naver_title": candidates[chosen].get("title"), "substack_title": item.get("title"),
                        "substack_url": url, "method": "direct_naver_logNo", "score": 10000})
        referenced.update(identity)
        candidates.pop(chosen)
        print(f"  AUTO-MATCHED -> {chosen}: {naver_posts[chosen].get('title')}")
    return changes


# ==========================================================
# MANIFEST
# ==========================================================

def get_manifest_mapping(manifest: dict) -> dict:
    """
    Manifest v2:

    {
      "version": 2,
      "mappings": {
        "224430550598": {
          "status": "published",
          "relationship": "one_to_one",
          "substack": [
            {
              "title": "...",
              "url": "...",
              "published_date": "2026-10-04"
            }
          ]
        },

        "224xxxx": {
          "status": "skip",
          "reason": "Naver-only short post"
        }
      }
    }

    IMPORTANT:
    A Naver logNo not present in mappings is automatically MISSING.
    """

    version = manifest.get("version")

    if version != 2:
        raise RuntimeError(
            "substack_manifest.json must use version 2. "
            "Replace it with the supplied v2 manifest."
        )

    mappings = manifest.get("mappings")

    if not isinstance(mappings, dict):
        raise RuntimeError(
            "substack_manifest.json: 'mappings' must be an object."
        )

    return mappings


# ==========================================================
# BUILD STATUS
# ==========================================================

def build_status(
    naver_index: dict,
    manifest: dict,
    public_posts: dict,
    sitemap_ok: bool,
    partial: bool = False,
) -> tuple[list[dict], list[dict]]:

    mappings = get_manifest_mapping(manifest)

    rows = []
    referenced_public_keys = set()
    public_by_id = {pid: item for url, item in public_posts.items() if (pid := substack_post_id({**item, "url": url}))}

    for post in naver_index.get("posts", []):

        log_no = str(post.get("logNo") or "").strip()

        if not log_no:
            continue

        naver = {
            "published_date": post.get("date"),
            "title": post.get("title"),
            "logNo": log_no,
            "url": post.get("source")
                or f"https://blog.naver.com/4-fire/{log_no}",
            "github_archive": post.get("archive"),
        }

        mapping = mappings.get(log_no)

        # --------------------------------------------------
        # No mapping = Missing
        # --------------------------------------------------

        if not mapping:

            rows.append({
                "naver": naver,
                "status": "missing",
                "status_label": "❌ Missing",
                "relationship": None,
                "substack": [],
                "reason": None,
            })

            continue

        mapping_status = str(
            mapping.get("status") or ""
        ).lower().strip()

        # --------------------------------------------------
        # Explicit skip
        # --------------------------------------------------

        if mapping_status == "skip":

            rows.append({
                "naver": naver,
                "status": "skip",
                "status_label": "⏭ Skip",
                "relationship": "skip",
                "substack": [],
                "reason": mapping.get("reason"),
            })

            continue

        # --------------------------------------------------
        # Published mapping
        # --------------------------------------------------

        if mapping_status == "published":

            relationship = (
                mapping.get("relationship")
                or "one_to_one"
            )

            substack_items = []

            for entry in mapping.get(
                "substack",
                [],
            ):

                raw_url = entry.get("url")
                url = canonical_url(raw_url)

                referenced_public_keys.update(post_identity(entry))
                public = public_posts.get(url) or public_by_id.get(substack_post_id(entry))
                if public:
                    referenced_public_keys.update(post_identity(public))

                # If sitemap fetch failed, do not downgrade
                # a known good manifest entry.
                if not sitemap_ok:
                    public_state = "unverified"

                elif not public and partial:
                    public_state = "unverified"
                elif public:
                    public_state = "public"

                else:
                    public_state = "not_in_public_sitemap"

                substack_items.append({
                    "title":
                        entry.get("title")
                        or (
                            public.get("title")
                            if public
                            else None
                        ),

                    "url":
                        public.get("url") if public and substack_post_id(entry) and substack_post_id(public) == substack_post_id(entry) else raw_url,

                    "published_date":
                        entry.get(
                            "published_date"
                        ),

                    "part":
                        entry.get("part"),

                    "public_state":
                        public_state,
                })

            if not substack_items:

                rows.append({
                    "naver": naver,
                    "status": "check",
                    "status_label": "⚠️ Check",
                    "relationship": relationship,
                    "substack": [],
                    "reason": (
                        "Manifest says published "
                        "but has no Substack URL."
                    ),
                })

                continue

            if (
                sitemap_ok
                and any(
                    item["public_state"]
                    == "not_in_public_sitemap"
                    for item in substack_items
                )
            ):

                status = "check"
                status_label = "⚠️ Check"

            elif relationship == "split":

                status = "published"
                status_label = "🔵 Split / Published"

            else:

                status = "published"
                status_label = "✅ Published"

            rows.append({
                "naver": naver,
                "status": status,
                "status_label": status_label,
                "relationship": relationship,
                "substack": substack_items,
                "reason": mapping.get("reason"),
            })

            continue

        # --------------------------------------------------
        # Unknown status in manifest
        # --------------------------------------------------

        rows.append({
            "naver": naver,
            "status": "check",
            "status_label": "⚠️ Check",
            "relationship": mapping.get(
                "relationship"
            ),
            "substack": mapping.get(
                "substack",
                [],
            ),
            "reason": mapping.get("reason") or f"Unknown manifest status: {mapping_status!r}",
            **({"review_candidate": mapping["review_candidate"]} if mapping.get("review_candidate") else {}),
        })

    rows.sort(
        key=status_sort_key,
        reverse=True,
    )

    # ------------------------------------------------------
    # Public Substack posts that are not mapped to any
    # Naver logNo.
    # ------------------------------------------------------

    unmatched_substack = []

    if sitemap_ok:

        for url, item in sorted(
            public_posts.items(),
            key=lambda kv: (
                kv[1].get("sitemap_year") or "",
                kv[1].get("title") or "",
            ),
            reverse=True,
        ):

            if post_identity({**item, "url": url}) & referenced_public_keys:
                continue

            unmatched_substack.append(
                item
            )

    return rows, unmatched_substack


# ==========================================================
# SUMMARY
# ==========================================================

def count_status(rows: list[dict]) -> dict:
    result = {
        "total": len(rows),
        "published": 0,
        "missing": 0,
        "skip": 0,
        "check": 0,
    }

    for row in rows:
        status = row.get("status")

        if status in result:
            result[status] += 1

    return result


def get_recent_rows(
    rows: list[dict],
) -> tuple[list[dict], str | None, str | None]:

    dates = [
        parse_date(
            row["naver"].get(
                "published_date"
            )
        )
        for row in rows
    ]

    dates = [
        value
        for value in dates
        if value is not None
    ]

    if not dates:
        return [], None, None

    latest = max(dates)

    cutoff = (
        latest
        - timedelta(
            days=RECENT_DAYS
        )
    )

    recent = []

    for row in rows:

        value = parse_date(
            row["naver"].get(
                "published_date"
            )
        )

        if value is None:
            continue

        if value >= cutoff:
            recent.append(row)

    return (
        recent,
        cutoff.isoformat(),
        latest.isoformat(),
    )


# ==========================================================
# MARKDOWN TABLE
# ==========================================================

YOUTUBE = json.loads(Path("youtube_manifest.json").read_text(encoding="utf-8"))


def video_title(title: str) -> str:
    return re.sub(r"([\\*\[\]_\x60])", r"\\\1", title.replace("<", "&lt;").replace(">", "&gt;"))


def video_link(video_id: str, label: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError(f"Invalid YouTube ID: {video_id}")
    return f"[{md_escape(label)}](https://www.youtube.com/watch?v={video_id})"


def card_label(key):
    card = YOUTUBE.get("cards", {}).get(key, {})
    label = {"summary_large_image": "🟢 Large", "player": "🟠 Player",
             "summary": "Summary"}.get(card.get("value"), "❔ Unknown")
    if card.get("checked") and card["checked"] != card.get("attempted"):
        label += " (cached)"
    return label


def video_metrics(key):
    item = YOUTUBE["cards"][key]
    history = item.get("history", [])
    source = next((e.get("source") for e in reversed(history) if "views" in e), None)
    counts = [e["views"] for e in history if "views" in e and e.get("source") == source]
    total = f"{counts[-1]:,}" if counts else "—"
    delta = f"{counts[-1] - counts[-2]:+,}" if len(counts) >= 2 else "—"
    return total, delta


def video_history():
    labels = {"player": "Player", "summary_large_image": "Large", "summary": "Summary"}
    lines = ["## YouTube history", "",
             "Times are UTC. Views are public YouTube totals across all sources. "
             "Δ compares the last two counts from the same source. Changes are detected between checks.",
             "", "[Raw history by video ID](youtube_manifest.json) · "
             "snapshot = 2026-12-23 export time · feed = YouTube RSS · watch / watch_views = video page",
             "", "### X Card changes", ""]
    cards = YOUTUBE.get("cards", {})
    events = sorted(((event["at"], key, event) for key, info in cards.items()
                     for event in info.get("history", []) if "previous_card" in event),
                    reverse=True)
    if events:
        lines += ["| Detected | Last prior check | Video | X Card | Views at check |",
                  "|---|---|---|---|---:|"]
        for at, key, event in events:
            change = labels[event["previous_card"]] + " → " + labels[event["card"]]
            lines.append(f"| {at} | {event.get('previous_check') or '—'} | "
                         f"{video_link(key, key)} | {change} | {event.get('views', '—')} |")
    else:
        lines.append("No changes detected yet.")
    lines += ["", "### Latest observations", "",
              "| Video | X Card | Card checked | Embed | Views | Δ | Views checked |",
              "|---|---|---|---|---:|---:|---|"]
    by_id = {key: row for row, group in YOUTUBE["by_log_no"].items() for key in group}
    for key in sorted(cards, key=lambda k: YOUTUBE["videos"].get(k, {}).get("published", ""),
                      reverse=True):
        info = cards[key]
        title = YOUTUBE["videos"].get(key, {}).get("title") or YOUTUBE["unmatched"].get(key)
        link = video_link(key, video_title(title) if title else key)
        if not title and key in by_id:
            link += " · " + by_id[key]
        total, delta = video_metrics(key)
        last = next((e for e in reversed(info.get("history", [])) if "card" in e), {})
        embed = {True: "Yes", False: "No"}.get(last.get("embed"), "—")
        lines.append(f"| {link} | {card_label(key)} | {info.get('checked', '—')} | "
                     f"{embed} | {total} | {delta} | {info.get('views_checked', '—')} |")
    return lines + [""]


def card_cell(row):
    videos = YOUTUBE["by_log_no"].get(str(row["naver"]["logNo"]), {})
    return "<br>".join(card_label(key) for key in videos) or "—"


def publication_cell(row: dict) -> str:
    log_no = str(row["naver"]["logNo"])
    videos = YOUTUBE["by_log_no"].get(log_no, {})
    links = [substack_cell(row)] if row.get("substack") else []
    links.extend(video_link(key, label) for key, label in videos.items())
    return "<br>".join(links) or "—"


def substack_cell(row: dict) -> str:
    items = row.get("substack") or []

    if not items:
        return "—"

    links = []

    for item in items:
        title = (
            item.get("title")
            or item.get("url")
            or "Substack"
        )

        url = item.get("url")

        part = item.get("part")

        if part is not None:
            title = f"Part {part}: {title}"

        if url:
            links.append(
                f"[{md_escape(title)}]"
                f"({url})"
            )
        else:
            links.append(
                md_escape(title)
            )

    return "<br>".join(links)


def naver_cell(row: dict) -> str:
    naver = row["naver"]

    title = md_escape(
        naver.get("title")
        or "(untitled)"
    )

    archive = naver.get(
        "github_archive"
    )

    if archive:
        return (
            f"[{title}]"
            f"({archive})"
        )

    url = naver.get("url")

    if url:
        return (
            f"[{title}]"
            f"({url})"
        )

    return title


def table_for_rows(rows: list[dict]) -> str:
    lines = [
        "| Naver date | Naver post | Status | Substack/YouTube | X Card | logNo |",
        "|---|---|---|---|---|---|",
    ]

    for row in rows:

        lines.append(
            "| "
            + md_escape(
                row["naver"].get(
                    "published_date"
                )
            )
            + " | "
            + naver_cell(row)
            + " | "
            + md_escape(
                row.get(
                    "status_label"
                )
            )
            + " | "
            + publication_cell(row)
            + " | "
            + card_cell(row)
            + " | `"
            + md_escape(
                row["naver"].get(
                    "logNo"
                )
            )
            + "` |"
        )

    return "\n".join(lines)


# ==========================================================
# OUTPUT
# ==========================================================

def build_markdown(
    rows: list[dict],
    unmatched_substack: list[dict],
    sitemap_info: dict,
) -> str:

    summary = count_status(
        rows
    )

    (
        recent_rows,
        recent_start,
        recent_end,
    ) = get_recent_rows(
        rows
    )

    recent_summary = count_status(
        recent_rows
    )

    now = datetime.now(
        timezone.utc
    ).replace(
        microsecond=0
    ).isoformat()

    lines = []

    lines.append(
        "# Naver ↔ Substack/YouTube Publishing Status"
    )

    lines.append("")
    lines.append(
        f"_Automatically generated: {now}_"
    )

    lines.append("")
    lines.append(
        "Naver `index.json` is the source of truth. "
        "If a Naver `logNo` has no confirmed mapping in "
        "`substack_manifest.json`, it is shown as **❌ Missing**."
    )

    lines.append("Status and summary counts refer to Substack only. YouTube links come from `youtube_manifest.json`.")

    if YOUTUBE.get("feed_ok") is False:
        lines.extend(["", "> ⚠️ YouTube feed unavailable. Previously saved links retained."])

    if sitemap_info.get("partial"):
        lines.extend(["", "> ℹ️ Substack RSS via rss2json · recent posts only · latest in feed: "
                      + sitemap_info["latest_post"] + ". Older mappings retained."])

    if not sitemap_info.get("ok"):

        lines.append("")
        lines.append(
            "> ⚠️ Substack public sitemap could not be fetched "
            "during this run. Existing manifest mappings were "
            "kept, but live public-link validation was skipped."
        )

    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(
        "| Scope | Naver posts | Published | Missing | Skip | Check |"
    )
    lines.append(
        "|---|---:|---:|---:|---:|---:|"
    )
    lines.append(
        f"| All | {summary['total']} | "
        f"{summary['published']} | "
        f"{summary['missing']} | "
        f"{summary['skip']} | "
        f"{summary['check']} |"
    )

    if recent_start and recent_end:

        lines.append(
            f"| Recent {RECENT_DAYS} days "
            f"({recent_start} → {recent_end}) | "
            f"{recent_summary['total']} | "
            f"{recent_summary['published']} | "
            f"{recent_summary['missing']} | "
            f"{recent_summary['skip']} | "
            f"{recent_summary['check']} |"
        )

    # ------------------------------------------------------
    # Recent rows: quickest human dashboard
    # ------------------------------------------------------

    lines.append("")
    lines.append(
        f"## Recent {RECENT_DAYS} days"
    )
    lines.append("")

    if recent_rows:
        lines.append(
            table_for_rows(
                recent_rows
            )
        )
    else:
        lines.append(
            "_No recent Naver posts found._"
        )

    # ------------------------------------------------------
    # Missing only
    # ------------------------------------------------------

    missing_rows = [
        row
        for row in rows
        if row["status"] == "missing"
    ]

    lines.append("")
    lines.append(
        "## Missing from Substack"
    )
    lines.append("")

    if missing_rows:

        lines.append(
            f"Total missing: **{len(missing_rows)}**"
        )

        lines.append("")

        lines.append(
            table_for_rows(
                missing_rows
            )
        )

    else:

        lines.append(
            "✅ No missing Naver posts."
        )

    # ------------------------------------------------------
    # Unmatched Substack URLs
    # ------------------------------------------------------

    lines.append("")
    lines.append(
        "## Unmatched public Substack posts"
    )
    lines.append("")

    if not sitemap_info.get("ok"):

        lines.append(
            "_Not calculated because the public sitemap fetch failed._"
        )

    elif unmatched_substack:

        lines.append(
            "These are public Substack posts found in this run "
            "but are not referenced by any Naver `logNo` in the manifest."
        )

        lines.append("")
        lines.append(
            "| Substack post | Public sitemap year | Match review |"
        )
        lines.append(
            "|---|---|---|"
        )

        for item in unmatched_substack:

            title = md_escape(
                item.get("title")
                or item.get("url")
            )

            url = item.get("url")

            review = item.get("match_review") or {}
            reason = review.get("reason", "unverified")
            suggestions = review.get("original_naver_ids") or [c["logNo"] for c in review.get("candidates", [])]
            review_text = reason + (": " + ", ".join(suggestions) if suggestions else "")
            lines.append(f"| [{title}]({url}) | {md_escape(item.get('sitemap_year'))} | {md_escape(review_text)} |")

    else:

        lines.append(
            "✅ All discovered Substack posts are mapped."
        )

    # ------------------------------------------------------
    # Keep videos without a confirmed Naver post separate from status counts.
    if YOUTUBE["unmatched"]:
        lines.extend(["", "## YouTube videos without a confirmed Naver post", ""])
        for key, title in YOUTUBE["unmatched"].items():
            lines.append(f"- {video_link(key, video_title(title))} · {card_label(key)}")

    lines.extend(["", *video_history()])

    # Full table in collapsible section
    # ------------------------------------------------------

    lines.append("")
    lines.append(
        "## Full Naver archive"
    )
    lines.append("")
    lines.append("<details>")
    lines.append(
        f"<summary>Show all {len(rows)} Naver posts</summary>"
    )
    lines.append("")
    lines.append(
        table_for_rows(
            rows
        )
    )
    lines.append("")
    lines.append("</details>")
    lines.append("")

    return "\n".join(lines)



# ==========================================================
# REPOSITORY HOMEPAGE
# ==========================================================

def build_homepage(markdown: str) -> str:
    """Display a compact, always-current dashboard on the GitHub homepage."""
    summary = (
        markdown.partition("## Summary\n")[2]
        .partition("## Recent 90 days\n")[0]
        .strip()
    )
    recent = (
        markdown.partition("## Recent 90 days\n")[2]
        .partition("## Missing from Substack\n")[0]
        .strip()
    )

    if not summary or not recent:
        raise ValueError("Could not locate status sections for README")

    table_lines = [
        line for line in recent.splitlines() if line.startswith("|")
    ][:32]  # Header + separator + latest 30 articles

    if len(table_lines) < 2:
        raise ValueError("No status table found for README")

    updated = next(
        (
            line for line in markdown.splitlines()
            if line.startswith("_Automatically generated:")
        ),
        "",
    )
    lines = [
        "# 4FIRE Blog Archive",
        "",
        "## Naver ↔ Substack/YouTube Publishing Status",
        "",
        updated,
        "",
        "Status and summary counts refer to Substack only. YouTube links are listed alongside Substack posts. "
        "**The table below is updated automatically** "
        "by the repository's existing sync workflow.",
        "",
        "[YouTube history](SUBSTACK_STATUS.md#youtube-history) · "
        "[View the full status report](SUBSTACK_STATUS.md) · "
        "[Substack publication](https://netcreat.substack.com/) · "
        "[Naver blog](https://blog.naver.com/4-fire)",
        "",
    ]

    if YOUTUBE.get("feed_ok") is False:
        lines.extend(["> ⚠️ YouTube feed unavailable. Previously saved links retained.", ""])

    latest = sorted(YOUTUBE.get("videos", {}).items(),
                    key=lambda pair: pair[1]["published"], reverse=True)[:5]
    if latest:
        lines.extend(["## Latest YouTube videos", ""])
        for key, info in latest:
            label = video_title(info["title"])
            suffix = " · 연결 대기" if key in YOUTUBE["unmatched"] else ""
            total, delta = video_metrics(key)
            lines.append(f"- {video_link(key, label)} · {card_label(key)} · {total} views (Δ {delta}){suffix}")
        lines.append("")

    for line in markdown.splitlines():
        if line.startswith("> ℹ️ Substack RSS"):
            lines.extend([line, ""])

    if "Substack public sitemap could not be fetched" in markdown:
        lines.extend([
            "> ⚠️ Live public Substack link discovery was unavailable "
            "in the latest run; confirmed manual mappings remain included.",
            "",
        ])

    lines.extend([
        "## Summary",
        "",
        summary,
        "",
        "## Latest 30 Naver posts",
        "",
        "\n".join(table_lines),
        "",
        "Only the 30 latest entries are shown here. "
        "For the complete **Recent 90 days**, **Missing from Substack**, "
        "and **Full Naver archive** tables, "
        "[open SUBSTACK_STATUS.md](SUBSTACK_STATUS.md).",
        "",
    ])

    return "\n".join(lines)

# ==========================================================
# MAIN
# ==========================================================

def main() -> int:

    print(
        "Loading Naver index..."
    )

    naver_index = load_json(
        INDEX_PATH
    )

    print(
        "Loading Substack manifest..."
    )

    manifest = load_json(
        MANIFEST_PATH
    )

    base_url = (
        manifest.get(
            "substack_base_url"
        )
        or DEFAULT_SUBSTACK_BASE
    )

    print(
        f"Reading public Substack sitemap: "
        f"{base_url}"
    )

    public_posts, sitemap_info = (
        discover_substack_posts(
            base_url
        )
    )

    if sitemap_info.get("ok"):

        print(
            f"Public Substack posts found: "
            f"{len(public_posts)}"
        )

    else:

        print(
            "WARNING: Substack sitemap fetch failed:"
        )

        print(
            sitemap_info.get(
                "error"
            )
        )

    auto_matches = []

    if sitemap_info.get("ok"):
        auto_matches = (
            auto_match_unmapped_substack(
                naver_index,
                manifest,
                public_posts,
            )
        )

        if auto_matches:
            atomic_write(
                MANIFEST_PATH,
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    indent=2,
                ),
            )

            print(
                f"Manifest auto-matched: "
                f"{len(auto_matches)}"
            )

    for item in public_posts.values():
        item.pop("_rss_fingerprint", None)

    rows, unmatched_substack = (
        build_status(
            naver_index,
            manifest,
            public_posts,
            sitemap_info.get(
                "ok",
                False,
            ),
            partial=sitemap_info.get("partial", False),
        )
    )

    summary = count_status(
        rows
    )

    recent_rows, recent_start, recent_end = (
        get_recent_rows(
            rows
        )
    )

    recent_summary = count_status(
        recent_rows
    )

    from sync_youtube import sync
    sync(YOUTUBE, rows)

    output_json = {
        "generated_at":
            datetime.now(
                timezone.utc
            ).replace(
                microsecond=0
            ).isoformat(),

        "sources": {
            "naver_index":
                str(INDEX_PATH),

            "substack_manifest":
                str(MANIFEST_PATH),

            "substack_base_url":
                base_url,

            "substack_sitemap":
                sitemap_info,
        },

        "summary":
            summary,

        "recent_summary": {
            "days":
                RECENT_DAYS,

            "start":
                recent_start,

            "end":
                recent_end,

            **recent_summary,
        },

        "auto_matches":
            auto_matches,

        "unmatched_substack_posts":
            unmatched_substack,

        "posts":
            rows,
    }

    atomic_write(
        STATUS_JSON_PATH,
        json.dumps(
            output_json,
            ensure_ascii=False,
            indent=2,
        ),
    )

    markdown = build_markdown(
        rows,
        unmatched_substack,
        sitemap_info,
    )

    atomic_write(
        STATUS_MD_PATH,
        markdown,
    )

    atomic_write(
        README_PATH,
        build_homepage(markdown),
    )

    print()
    print(
        "=" * 60
    )

    print(
        "SUBSTACK STATUS UPDATED"
    )

    print(
        "=" * 60
    )

    print(
        f"Naver total : "
        f"{summary['total']}"
    )

    print(
        f"Published   : "
        f"{summary['published']}"
    )

    print(
        f"Missing     : "
        f"{summary['missing']}"
    )

    print(
        f"Skip        : "
        f"{summary['skip']}"
    )

    print(
        f"Check       : "
        f"{summary['check']}"
    )

    if auto_matches:

        print(
            f"Auto-matched : "
            f"{len(auto_matches)}"
        )

    if sitemap_info.get("ok"):

        print(
            f"Public Substack: "
            f"{len(public_posts)}"
        )

        print(
            f"Unmatched Substack: "
            f"{len(unmatched_substack)}"
        )

    print(
        "=" * 60
    )

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())

    except Exception as exc:

        print(
            f"ERROR: {exc}",
            file=sys.stderr,
        )

        raise
