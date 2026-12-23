"""Merge the public 4FIRE YouTube feed into the publishing dashboard."""
from datetime import datetime, timedelta, timezone
import json
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
import requests
from bs4 import BeautifulSoup

CHANNEL = "UCRcGgXpyaSXBEyT-ads5Idw"
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL
MANIFEST = Path("youtube_manifest.json")


def parse(data):
    if len(data) > 2_000_000 or b"<!DOCTYPE" in data.upper():
        raise ValueError("Unexpected XML")
    root = ET.fromstring(data)
    # Atom feed headers sometimes omit UC. Entries still require the full ID.
    if root.findtext("{*}channelId") not in (CHANNEL, CHANNEL[2:]):
        raise ValueError("Unexpected channel")
    videos = {}
    for entry in root.findall("{*}entry"):
        key = entry.findtext("{*}videoId", "")
        title = " ".join(entry.findtext("{*}title", "").split())
        if (entry.findtext("{*}channelId") != CHANNEL
                or not re.fullmatch(r"[\w-]{11}", key, re.ASCII) or not title):
            continue
        description = entry.findtext(".//{*}description", "")
        # A standalone opening source link takes priority over related episodes below.
        primary = re.fullmatch(r"https?://(?:m\.)?blog\.naver\.com/4-fire/(\d{9,14})/?",
                               description.strip().partition("\n")[0].strip())
        videos[key] = {
            "primary": primary[1] if primary else None,
            "title": title,
            "published": entry.findtext("{*}published", ""),
            "naver": sorted(set(re.findall(
                r"https?://(?:m\.)?blog\.naver\.com/(?:4-fire/|PostView\.naver\?blogId=4-fire&logNo=)(\d{9,14})\b",
                description, re.I))),
            "substack": sorted(set(re.findall(
                r"https?://netcreat\.substack\.com/p/([a-zA-Z0-9_-]+)", description))),
        }
    if not videos:
        raise ValueError("No valid videos")
    return videos


def normalize(title):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", title or "").casefold())


def merge(state, videos, rows):
    mapped = state["by_log_no"]
    pending = state["unmatched"]
    known = {key for group in mapped.values() for key in group}
    cache = state.setdefault("videos", {})
    cache.update(videos)
    titles, slugs, valid = {}, {}, set()
    for row in rows:
        no = str(row["naver"]["logNo"])
        valid.add(no)
        items = row.get("substack") or []
        for item in [row["naver"], *items]:
            title = normalize(item.get("title"))
            if len(title) >= 10:
                titles.setdefault(title, set()).add(no)
            slug = re.match(r"https?://netcreat\.substack\.com/p/([\w-]+)", item.get("url") or "")
            if slug:
                slugs.setdefault(slug[1], set()).add(no)

    for key, info in cache.items():
        if key in known:
            pending.pop(key, None)
            continue
        if info.get("primary") in valid:
            mapped.setdefault(info["primary"], {})[key] = "YouTube"
            pending.pop(key, None)
            continue
        candidates = set(info["naver"])
        unresolved = False
        for slug in info["substack"]:
            candidates.update(slugs.get(slug, set()))
            unresolved |= slug not in slugs
        candidates.update(titles.get(normalize(info["title"]), set()))
        if len(candidates) == 1 and not unresolved and candidates <= valid:
            no = next(iter(candidates))
            mapped.setdefault(no, {})[key] = "YouTube"
            pending.pop(key, None)
        else:
            pending[key] = info["title"]


def read_card(key):
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", key):
        return None
    try:
        with requests.get("https://www.youtube.com/watch?v=" + key,
                          headers={"User-Agent": "Twitterbot/1.0"},
                          stream=True, timeout=12) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if b"</head>" in data[-65544:] or len(data) >= 3000000:
                    break
        head = BeautifulSoup(bytes(data).decode("utf-8", "replace"), "html.parser")
        page = head.find("meta", property="og:url")
        tag = head.find("meta", attrs={"name": "twitter:card"})
        if page and page.get("content") == "https://www.youtube.com/watch?v=" + key and tag:
            value = tag.get("content", "").strip()
            if value in ("summary_large_image", "player", "summary"):
                return value
    except requests.RequestException as exc:
        if getattr(exc.response, "status_code", None) == 429:
            raise
        print(f"Card {key}: {exc}")
    return None


def refresh_cards(state, limit=10):
    cards = state.setdefault("cards", {})
    keys = list(dict.fromkeys([*state["videos"], *state["unmatched"],
                               *(k for group in state["by_log_no"].values() for k in group)]))
    # New IDs first, then rotate through older cards without retry starvation.
    keys.sort(key=lambda k: cards.get(k, {}).get("attempted", ""))
    timestamp = datetime.now(timezone.utc)
    now = timestamp.isoformat(timespec="seconds")
    cutoff = (timestamp - timedelta(days=3)).isoformat(timespec="seconds")
    batch = [k for k in keys if cards.get(k, {}).get("checked", "") < cutoff][:limit]
    for key in batch:
        item = cards.setdefault(key, {})
        item["attempted"] = now
        try:
            value = read_card(key)
        except requests.HTTPError:
            print("::warning::YouTube rate limit (429), deferring remaining X Card checks")
            break
        if value:
            item.update(value=value, checked=now)
        else:
            print(f"::warning::No verified X Card for {key}, retaining prior value")


def sync(state, rows):
    for attempt in range(3):
        try:
            response = requests.get(FEED, headers={"User-Agent": "4FIRE-Archive/1.0"}, timeout=15)
            response.raise_for_status()
            videos = parse(response.content)
            break
        except (requests.RequestException, ValueError, ET.ParseError) as error:
            print(f"::warning::YouTube feed attempt {attempt + 1}: {error}")
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
    else:
        videos = {}
    merge(state, videos, rows)
    state["feed_ok"] = bool(videos)
    refresh_cards(state)
    tmp = MANIFEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(MANIFEST)
    print(f"YouTube feed: {len(videos)}, pending: {len(state['unmatched'])}")
