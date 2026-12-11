"""FreeDrop backend: checks Epic Games Store + Steam, writes docs/games.json for the app,
and sends ntfy notifications (optional)."""
import json
import os
import re
import sys
from html import unescape as html_unescape
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
COUNTRY = os.environ.get("COUNTRY", "EG")
STATE_FILE = Path("seen.json")
GAMES_FILE = Path("docs/games.json")
TZ = ZoneInfo("Africa/Cairo")

EPIC_URL = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    f"?locale=en-US&country={COUNTRY}&allowCountries={COUNTRY}"
)
STEAM_URL = f"https://store.steampowered.com/api/featuredcategories?cc={COUNTRY.lower()}&l=english"
STEAM_SEARCH_URL = (
    "https://store.steampowered.com/search/results/?query&start=0&count=100"
    f"&specials=1&maxprice=free&infinite=1&cc={COUNTRY.lower()}&l=english"
)
# Cheapest discounted games first: 100%-off games land at the top.
STEAM_SEARCH_CHEAP_URL = (
    "https://store.steampowered.com/search/results/?query&start=0&count=100"
    f"&specials=1&sort_by=Price_ASC&infinite=1&cc={COUNTRY.lower()}&l=english"
)

IMAGE_PREFERENCE = ["OfferImageWide", "DieselStoreFrontWide", "Thumbnail", "OfferImageTall"]


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 freedrop"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fmt_date(iso):
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)
    return dt.strftime("%a %d %b, %H:%M")


def epic_page_link(el):
    slug = el.get("productSlug") or el.get("urlSlug")
    if slug and slug != "[]":
        slug = slug.split("/home")[0]
        return f"https://store.epicgames.com/en-US/p/{slug}"
    return "https://store.epicgames.com/en-US/free-games"


def epic_image(el):
    images = {i.get("type"): i.get("url") for i in el.get("keyImages") or []}
    for kind in IMAGE_PREFERENCE:
        if images.get(kind):
            return images[kind]
    return next(iter(images.values()), None)


def is_free_offer(offer):
    ds = offer.get("discountSetting", {})
    return ds.get("discountPercentage") == 0


def parse_epic(data):
    """Return (live, upcoming) lists of dicts."""
    live, upcoming = [], []
    elements = data["data"]["Catalog"]["searchStore"]["elements"]
    for el in elements:
        promos = el.get("promotions") or {}
        for block in promos.get("promotionalOffers") or []:
            for o in block.get("promotionalOffers", []):
                if is_free_offer(o):
                    live.append(
                        {
                            "key": f"epic-live:{el['id']}:{o['endDate']}",
                            "store": "epic",
                            "status": "live",
                            "title": el["title"],
                            "image": epic_image(el),
                            "start": o["startDate"],
                            "end": o["endDate"],
                            "url": epic_page_link(el),
                        }
                    )
        for block in promos.get("upcomingPromotionalOffers") or []:
            for o in block.get("promotionalOffers", []):
                if is_free_offer(o):
                    upcoming.append(
                        {
                            "key": f"epic-up:{el['title']}:{o['startDate']}",
                            "store": "epic",
                            "status": "upcoming",
                            "title": el["title"],
                            "image": epic_image(el),
                            "start": o["startDate"],
                            "end": o["endDate"],
                            "url": epic_page_link(el),
                        }
                    )
    return live, upcoming


def parse_steam(data):
    """Games currently at 100% off on Steam."""
    found = []
    for item in (data.get("specials") or {}).get("items", []):
        if item.get("discount_percent") == 100 and item.get("final_price", 1) == 0:
            app_id = item["id"]
            exp = item.get("discount_expiration")
            found.append(
                {
                    "key": f"steam:{app_id}:{exp}",
                    "store": "steam",
                    "status": "live",
                    "title": item["name"],
                    "image": item.get("header_image")
                    or f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg",
                    "start": None,
                    "end": datetime.fromtimestamp(exp, tz=timezone.utc).isoformat() if exp else None,
                    "url": f"https://store.steampowered.com/app/{app_id}",
                }
            )
    return found


def parse_steam_search(data, require_discount=True):
    """Games on sale at 100% off, from Steam's search endpoint (results_html).

    With require_discount=False every row is accepted: use it for the search that
    is already filtered to "on sale" + "free price" (Steam's free-to-keep promos
    don't always print a -100% label)."""
    html = data.get("results_html") or ""
    found = []
    for row in re.split(r"(?=<a [^>]*data-ds-appid=)", html):
        m_id = re.search(r'data-ds-appid="(\d+)"', row)
        if not m_id:
            continue
        if require_discount:
            m_pct = re.search(r'discount_pct">\s*-?(\d+)%', row)
            if not m_pct or int(m_pct.group(1)) != 100:
                continue
        m_name = re.search(r'<span class="title">(.*?)</span>', row, re.S)
        if not m_name:
            continue
        app_id = m_id.group(1)
        found.append(
            {
                "key": f"steam:{app_id}",
                "store": "steam",
                "status": "live",
                "title": html_unescape(m_name.group(1).strip()),
                "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg",
                "start": None,
                "end": None,
                "url": f"https://store.steampowered.com/app/{app_id}",
            }
        )
    return found


def notify(title, message, url, tags="video_game"):
    if not NTFY_TOPIC:
        print(f"[dry-run] {title} | {message} | {url}")
        return
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={"Title": title, "Click": url, "Tags": tags},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=30).read()


def load_state():
    if STATE_FILE.exists():
        return set(json.loads(STATE_FILE.read_text()))
    return set()


def load_previous_games():
    if GAMES_FILE.exists():
        try:
            return json.loads(GAMES_FILE.read_text()).get("games", [])
        except Exception:
            return []
    return []


def save_games(games):
    GAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
    clean = [{k: v for k, v in g.items() if k != "key"} for g in games]
    order = {"live": 0, "upcoming": 1}
    clean.sort(key=lambda g: (order.get(g["status"], 2), g.get("start") or g.get("end") or ""))
    payload = {"updated": datetime.now(timezone.utc).isoformat(), "games": clean}
    GAMES_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1))


def main():
    seen = load_state()
    first_run = not STATE_FILE.exists()
    new_seen = set(seen)
    alerts = []
    previous = load_previous_games()
    by_store = {
        "epic": [g for g in previous if g.get("store") == "epic"],
        "steam": [g for g in previous if g.get("store") == "steam"],
    }

    try:
        live, upcoming = parse_epic(fetch_json(EPIC_URL))
        print(f"Epic: {len(live)} live, {len(upcoming)} upcoming")
        by_store["epic"] = live + upcoming
        for g in live:
            if g["key"] not in seen:
                alerts.append(("Epic: FREE now", f"{g['title']}\nFree until {fmt_date(g['end'])}", g["url"], g["key"]))
        for g in upcoming:
            if g["key"] not in seen:
                alerts.append(("Epic: coming soon", f"{g['title']}\nFree from {fmt_date(g['start'])}", g["url"], g["key"]))
    except Exception as e:  # keep going so Steam still runs; keep old Epic data
        print("Epic check failed:", e, file=sys.stderr)

    steam, steam_ok = {}, False
    for name, url, parser in (
        ("search", STEAM_SEARCH_URL, lambda d: parse_steam_search(d, require_discount=False)),
        ("search-cheap", STEAM_SEARCH_CHEAP_URL, parse_steam_search),
        ("featured", STEAM_URL, parse_steam),
    ):
        try:
            raw = fetch_json(url)
            if "results_html" in raw:
                html = raw.get("results_html") or ""
                pcts = re.findall(r'discount_pct">\s*(-?\d+)%', html)
                print(
                    f"  [debug {name}] total_count={raw.get('total_count')} "
                    f"html_len={len(html)} rows={html.count('data-ds-appid=')} "
                    f"first_discounts={pcts[:6]}"
                )
            found = parser(raw)
            print(f"Steam {name}: {len(found)} free game(s) {[g['title'] for g in found][:10]}")
            steam_ok = True
            for g in found:
                app_id = g["url"].rstrip("/").split("/")[-1]
                steam.setdefault(app_id, g)  # search result wins over featured
        except Exception as e:
            print(f"Steam {name} check failed:", e, file=sys.stderr)
    if steam_ok:
        by_store["steam"] = list(steam.values())
        for g in by_store["steam"]:
            if g["key"] not in seen:
                until = f"\nUntil {fmt_date(g['end'])}" if g["end"] else ""
                alerts.append(("Steam: FREE now", f"{g['title']}{until}", g["url"], g["key"]))

    for title, msg, url, key in alerts:
        notify(title, msg, url)
        new_seen.add(key)

    if first_run and not alerts:
        notify("FreeDrop", "Setup works. You'll get alerts here.", "https://ntfy.sh/")

    save_games(by_store["epic"] + by_store["steam"])
    STATE_FILE.write_text(json.dumps(sorted(new_seen), indent=1))
    print(f"Done. {len(alerts)} new alert(s).")


if __name__ == "__main__":
    main()
