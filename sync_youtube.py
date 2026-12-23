"""Merge the public 4FIRE YouTube feed into the publishing dashboard."""
from datetime import datetime, timezone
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
        stats = entry.find(".//{*}statistics")
        views = stats.get("views", "") if stats is not None else ""
        videos[key] = {
            "views": int(views) if views.isdecimal() else None,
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


def parse_watch(key, html):
    head = BeautifulSoup(html.partition("</head>")[0], "html.parser")
    page = head.find("meta", property="og:url")
    if not page or page.get("content") != "https://www.youtube.com/watch?v=" + key:
        return {}
    result = {}
    tag = head.find("meta", attrs={"name": "twitter:card"})
    value = tag.get("content", "").strip() if tag else ""
    if value in ("summary_large_image", "player", "summary"):
        result["card"] = value
    # Read only the primary video, never a recommendation's view count.
    match = re.search(r"ytInitialPlayerResponse\s*=\s*", html)
    if match:
        try:
            player, _ = json.JSONDecoder().raw_decode(html, match.end())
            details = player.get("videoDetails") or {}
            if details.get("videoId") == key and details.get("channelId") == CHANNEL:
                views = str(details.get("viewCount", ""))
                if views.isdecimal():
                    result["views"] = int(views)
                embed = (player.get("playabilityStatus") or {}).get("playableInEmbed")
                if isinstance(embed, bool):
                    result["embed"] = embed
        except (ValueError, AttributeError):
            pass
    return result


def read_card(key, agent="Twitterbot/1.0"):
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", key):
        return {}
    try:
        with requests.get("https://www.youtube.com/watch?v=" + key,
                          headers={"User-Agent": agent},
                          stream=True, timeout=12) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) >= 4_000_000:
                    break
        return parse_watch(key, data.decode("utf-8", "replace"))
    except requests.RequestException as exc:
        if getattr(exc.response, "status_code", None) == 429:
            raise
        print(f"Card {key}: {exc}")
        return {}


def record(state, key, now, sample):
    """Append real observations only. Missing fields never imply zero or a change."""
    if not sample:
        return
    item = state["cards"].setdefault(key, {})
    history = item.setdefault("history", [])
    if history and history[-1]["at"] == now:
        return
    event = {"at": now, **sample}
    value = sample.get("card")
    if value:
        previous = item.get("value")
        if previous and previous != value:
            event["previous_card"] = previous
            event["previous_check"] = item.get("checked")
        item.update(value=value, checked=now, attempted=now)
    if "views" in sample:
        item.update(views=sample["views"], views_checked=now)
    history.append(event)


def refresh_cards(state, fresh=None, limit=15):
    fresh = fresh or {}
    cards = state.setdefault("cards", {})
    keys = list(dict.fromkeys([*state["videos"], *state["unmatched"], *cards,
                               *(k for group in state["by_log_no"].values() for k in group)]))
    # Recheck the five newest uploads each run. Rotate the rest, new IDs first.
    latest = sorted(state["videos"], key=lambda k: state["videos"][k]["published"],
                    reverse=True)[:5]
    older = sorted((k for k in keys if k not in latest),
                   key=lambda k: cards.get(k, {}).get("attempted", ""))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    samples = {k: {"views": info["views"], "source": "feed"}
               for k, info in fresh.items() if info.get("views") is not None}
    for key in (latest + older)[:limit]:
        item = cards.setdefault(key, {})
        item["attempted"] = now
        try:
            page = read_card(key)
        except requests.HTTPError:
            print("::warning::YouTube rate limit (429), deferring remaining X Card checks")
            break
        if page:
            sample = samples.setdefault(key, {})
            if "views" in page:
                if "views" in sample:
                    sample["watch_views"] = page.pop("views")
                else:
                    sample["source"] = "watch"
            sample.update(page)
            # Some crawler responses omit playableInEmbed. Do not infer it from iframe tags.
            if key in latest and "embed" not in page:
                try:
                    browser = read_card(key, agent="Mozilla/5.0")
                except requests.HTTPError:
                    print("::warning::YouTube rate limit, deferring remaining checks")
                    break
                if "embed" in browser:
                    sample["embed"] = browser["embed"]
        if not page.get("card"):
            print(f"::warning::No verified X Card for {key}, retaining prior value")
    for key, sample in samples.items():
        record(state, key, now, sample)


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
    refresh_cards(state, videos)
    tmp = MANIFEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(MANIFEST)
    print(f"YouTube feed: {len(videos)}, pending: {len(state['unmatched'])}")
