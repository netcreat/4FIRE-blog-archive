"""Merge the public 4FIRE YouTube feed into the publishing dashboard."""
import json
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.request import Request, urlopen

CHANNEL = "UCRcGgXpyaSXBEyT-ads5Idw"
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL
MANIFEST = Path("youtube_manifest.json")


def parse(data):
    if len(data) > 2_000_000 or b"<!DOCTYPE" in data.upper():
        raise ValueError("Unexpected XML")
    root = ET.fromstring(data)
    if root.findtext("{*}channelId") != CHANNEL:
        raise ValueError("Unexpected channel")
    videos = {}
    for entry in root.findall("{*}entry"):
        key = entry.findtext("{*}videoId", "")
        title = " ".join(entry.findtext("{*}title", "").split())
        if (entry.findtext("{*}channelId") != CHANNEL
                or not re.fullmatch(r"[\w-]{11}", key, re.ASCII) or not title):
            continue
        description = entry.findtext(".//{*}description", "")
        videos[key] = {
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


def sync(state, rows):
    for attempt in range(3):
        try:
            with urlopen(Request(FEED, headers={"User-Agent": "4FIRE-Archive/1.0"}), timeout=15) as response:
                videos = parse(response.read(2_000_001))
            break
        except (OSError, ValueError, ET.ParseError) as error:
            print(f"::warning::YouTube feed attempt {attempt + 1}: {type(error).__name__}")
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
    else:
        videos = {}
    merge(state, videos, rows)
    state["feed_ok"] = bool(videos)
    tmp = MANIFEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(MANIFEST)
    print(f"YouTube feed: {len(videos)}, pending: {len(state['unmatched'])}")
