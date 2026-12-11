"""Free games notifier: Epic Games Store + Steam -> ntfy push notifications."""
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
COUNTRY = os.environ.get("COUNTRY", "EG")
STATE_FILE = Path("seen.json")
TZ = ZoneInfo("Africa/Cairo")

EPIC_URL = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    f"?locale=en-US&country={COUNTRY}&allowCountries={COUNTRY}"
)
STEAM_URL = f"https://store.steampowered.com/api/featuredcategories?cc={COUNTRY.lower()}&l=english"


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 free-games-notifier"})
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


def is_free_offer(offer):
    ds = offer.get("discountSetting", {})
    return ds.get("discountPercentage") == 0


def parse_epic(data):
    """Return (live, upcoming) lists of dicts with key/title/start/end/url."""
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
                            "title": el["title"],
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
                            "title": el["title"],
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
                    "title": item["name"],
                    "end": datetime.fromtimestamp(exp, tz=TZ).isoformat() if exp else None,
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


def main():
    seen = load_state()
    first_run = not STATE_FILE.exists()
    new_seen = set(seen)
    alerts = []

    try:
        live, upcoming = parse_epic(fetch_json(EPIC_URL))
        for g in live:
            if g["key"] not in seen:
                alerts.append(
                    (
                        "Epic: FREE now",
                        f"{g['title']}\nFree until {fmt_date(g['end'])}",
                        g["url"],
                        g["key"],
                    )
                )
        for g in upcoming:
            if g["key"] not in seen:
                alerts.append(
                    (
                        "Epic: coming soon",
                        f"{g['title']}\nFree from {fmt_date(g['start'])}",
                        g["url"],
                        g["key"],
                    )
                )
    except Exception as e:  # keep going so Steam still runs
        print("Epic check failed:", e, file=sys.stderr)

    try:
        for g in parse_steam(fetch_json(STEAM_URL)):
            if g["key"] not in seen:
                until = f"\nUntil {fmt_date(g['end'])}" if g["end"] else ""
                alerts.append(("Steam: FREE now", f"{g['title']}{until}", g["url"], g["key"]))
    except Exception as e:
        print("Steam check failed:", e, file=sys.stderr)

    for title, msg, url, key in alerts:
        # On the very first run, record everything but only notify so you see it works.
        notify(title, msg, url)
        new_seen.add(key)

    if first_run and not alerts:
        notify("Free games notifier", "Setup works. You'll get alerts here.", "https://ntfy.sh/")

    STATE_FILE.write_text(json.dumps(sorted(new_seen), indent=1))
    print(f"Done. {len(alerts)} new alert(s).")


if __name__ == "__main__":
    main()
