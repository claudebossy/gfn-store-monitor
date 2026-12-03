import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import requests
from lzstring import LZString
from playwright.sync_api import Error as BrowserError, sync_playwright

from gfn_monitor import fetch_all_games, get_game_title, get_store_names, normalize_name
from gfn_xbox_game_pass_catalog import (
    OpenCriticClient,
    get_opencritic_data,
    load_opencritic_cache,
    save_opencritic_cache,
)

OUTPUT_FILE = Path("site") / "data" / "gfn-daily-deals.json"
ITAD_URL = "https://isthereanydeal.com"
REQUEST_TIMEOUT = 60
MAX_PAGES_PER_STOREFRONT = 200
PAGES_BEFORE_SPLIT = 4
WINDOW_HOURS = 24
MIN_DISCOUNT = 50
STORE_ALIASES = {
    "steam": "STEAM",
    "epic": "EPIC",
    "epic games": "EPIC",
    "epic games store": "EPIC",
    "epic game store": "EPIC",
    "gog": "GOG",
    "gog com": "GOG",
    "uplay": "UPLAY",
    "ubisoft connect": "UPLAY",
    "ubisoft store": "UPLAY",
    "ubisoft": "UPLAY",
    "origin": "EA_APP",
    "ea app": "EA_APP",
    "ea store": "EA_APP",
    "ea": "EA_APP",
    "ea play": "EA_APP",
    "xbox": "XBOX",
    "microsoft store": "XBOX",
    "windows store": "XBOX",
    "battle net": "BATTLENET",
    "battlenet": "BATTLENET",
    "blizzard": "BATTLENET",
}


def title_key(title: str) -> str:
    return normalize_name(title.replace("\u2122", "").replace("\u00ae", ""))


def parse_timestamp(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("Deal timestamps must include a timezone")
    return timestamp.astimezone(timezone.utc)


class ItadClient:
    def __init__(self, country: str) -> None:
        self.country = country
        self.games = {}
        self.reset_prices()

    def reset_prices(self) -> None:
        self.prices = {}
        self.ids = set()
        self.done = None
        self.errors = []

    def receive_payload(self, path: str, payload: object) -> None:
        if path == "/deals/api/list/":
            if (
                not isinstance(payload, dict)
                or not isinstance(payload.get("done"), bool)
                or not isinstance(payload.get("data"), list)
                or not all(isinstance(item, str) for item in payload["data"])
            ):
                raise RuntimeError("Public ITAD deal list has an invalid shape")
            self.ids.update(payload["data"])
            self.done = payload["done"]
        else:
            if not isinstance(payload, list):
                raise RuntimeError("Public ITAD game or price data must be a list")
            target = self.games if path == "/deals/api/games/" else self.prices
            expected_type = dict if target is self.games else list
            for pair in payload:
                if (
                    not isinstance(pair, list) or len(pair) != 2
                    or not isinstance(pair[0], str)
                    or not isinstance(pair[1], expected_type)
                ):
                    raise RuntimeError("Public ITAD game or price entry has an invalid shape")
                target[pair[0]] = pair[1]

    def receive_response(self, response) -> None:
        path = urlparse(response.url).path
        if path not in {"/deals/api/list/", "/deals/api/games/", "/deals/api/prices/"}:
            return
        # Observe only data loaded by the ordinary public page. Never extract
        # credentials, replay its requests, or persist browser session state.
        try:
            if response.status != 200:
                raise RuntimeError(f"Public ITAD page request failed: HTTP {response.status}")
            self.receive_payload(path, response.json())
        except (BrowserError, RuntimeError, ValueError) as exc:
            self.errors.append(str(exc))

    def wait_for_data(self, page) -> None:
        deadline = time.monotonic() + REQUEST_TIMEOUT
        while time.monotonic() < deadline:
            if self.errors:
                raise RuntimeError("; ".join(self.errors))
            if self.done is not None and self.ids <= self.games.keys() & self.prices.keys():
                return
            page.wait_for_timeout(100)
        raise RuntimeError(
            "Public ITAD deals did not finish loading. The site may be unavailable, "
            "have changed, or require human verification; no partial snapshot was saved."
        )

    def storefront_url(self, filters: dict) -> str:
        filters = {
            "cut": {"min": MIN_DISCOUNT, "max": None},
            "added": WINDOW_HOURS,
            "type": [1],
            **filters,
        }
        encoded = LZString().compressToBase64(json.dumps(filters, separators=(",", ":")))
        return f"{ITAD_URL}/deals/#filter:{encoded};options:mature"

    def fetch_deals(self) -> list[dict]:
        rows = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(locale="en-US")
                page.set_default_timeout(REQUEST_TIMEOUT * 1000)
                page.route("**/*", lambda route: (
                    route.abort()
                    if route.request.resource_type in {"image", "font", "media"}
                    else route.continue_()
                ))
                page.on("response", self.receive_response)
                page.goto(f"{ITAD_URL}/deals/#page:region", wait_until="domcontentloaded")
                self.wait_for_data(page)
                page.locator("button.country").filter(
                    has=page.locator(f".fi-{self.country.lower()}"),
                ).click()
                page.locator("button.item").filter(
                    has=page.locator("span.code").filter(has_text=re.compile(r"^EUR$")),
                ).click()
                page.get_by_role("button", name="Confirm", exact=True).click()
                page.wait_for_function(
                    "(country) => g.country === country && g.currency === 'EUR'",
                    arg=self.country,
                )
                shop_names = page.evaluate("g.shops")
                shop_ids = page.evaluate("window.page[1].shops")
                if (
                    not isinstance(shop_names, dict) or not shop_names
                    or not isinstance(shop_ids, list) or not shop_ids
                ):
                    raise RuntimeError("Public ITAD page did not expose its regional shops")
                # Compare the best offer for each activation system, not the
                # global cheapest offer, which may use an unsupported DRM.
                storefronts = [
                    ("Steam", {"drm": [61]}),
                    ("Epic", {"drm": [16]}),
                    ("Ubisoft", {"drm": [62]}),
                    ("EA", {"drm": [52]}),
                    ("Xbox", {"drm": [48]}),
                    ("Battle.net", {"drm": [4]}),
                    ("GOG keys", {"drm": [35]}),
                    ("GOG direct", {"shops": [35]}),
                ]
                for name, filters in storefronts:
                    print(f"Browsing public {name} deals", flush=True)
                    pending = [filters]
                    seen = set()
                    while pending:
                        query = pending.pop()
                        self.reset_prices()
                        page.goto(self.storefront_url(query), wait_until="domcontentloaded")
                        self.wait_for_data(page)
                        divided = False
                        for page_number in range(1, MAX_PAGES_PER_STOREFRONT + 1):
                            if self.done:
                                break
                            if page_number >= PAGES_BEFORE_SPLIT:
                                parts = partition_filters(
                                    query,
                                    [
                                        price for game_id in self.ids
                                        for price in self.prices[game_id]
                                    ],
                                    shop_ids,
                                )
                                if parts:
                                    pending.extend(reversed(parts))
                                    divided = True
                                    break
                            before = len(self.ids)
                            self.done = None
                            page.wait_for_timeout(500)
                            page.get_by_role("button", name="Load more Deals", exact=True).click()
                            self.wait_for_data(page)
                            if not self.done and len(self.ids) <= before:
                                raise RuntimeError(f"Public ITAD pagination stalled for {name}")
                        else:
                            raise RuntimeError(f"Public ITAD pagination limit reached for {name}")
                        if divided:
                            continue
                        seen.update(self.ids)
                        for game_id in sorted(self.ids):
                            game = self.games[game_id]
                            for price in self.prices[game_id]:
                                rows.append({
                                    **game,
                                    "type": "game" if game["type"] == 1 else "other",
                                    "deal": public_offer(price, shop_names),
                                })
                        print(f"Read public {name} batch: {len(self.ids)} games", flush=True)
                        page.wait_for_timeout(500)
                    print(
                        f"Read {len(seen)} public {name} deals",
                        flush=True,
                    )
            finally:
                browser.close()
        return rows


def partition_filters(filters: dict, offers: list[dict], shop_ids: list[int]) -> list[dict] | None:
    price_range = filters.get("price", {"min": 0, "max": None})
    lower = int(Decimal(str(price_range["min"] or 0)) * 100)
    upper = (
        int(Decimal(str(price_range["max"])) * 100)
        if price_range["max"] is not None else None
    )
    values = sorted(offer["priceNew"][0] for offer in offers)
    if not values or any(offer["priceNew"][1] != "EUR" for offer in offers):
        raise RuntimeError("Cannot partition public deals without EUR prices")
    outside = values[0] < lower or (upper is not None and values[-1] > upper)
    if outside:
        print(
            "WARNING: ITAD returned preferred offers outside the candidate search "
            "price range; preserving those prices and partitioning the search bounds.",
            flush=True,
        )
    # Adjacent cent boundaries cover the whole range without gaps or overlap.
    if upper is None or lower < upper:
        middle = values[len(values) // 2]
        if upper is not None:
            middle = max(lower, min(middle, upper - 1))
        elif middle < lower:
            middle = lower + 1000
        return [
            {**filters, "price": {"min": lower / 100, "max": middle / 100}},
            {**filters, "price": {
                "min": (middle + 1) / 100,
                "max": upper / 100 if upper is not None else None,
            }},
        ]
    cut_range = filters.get("cut", {"min": MIN_DISCOUNT, "max": 100})
    if cut_range["min"] < cut_range["max"]:
        middle = (cut_range["min"] + cut_range["max"]) // 2
        return [
            {**filters, "cut": {"min": cut_range["min"], "max": middle}},
            {**filters, "cut": {"min": middle + 1, "max": cut_range["max"]}},
        ]
    shops = filters.get("shops", shop_ids)
    if len(shops) > 1:
        middle = len(shops) // 2
        return [{**filters, "shops": shops[:middle]}, {**filters, "shops": shops[middle:]}]
    return None


def public_offer(price: dict, shops: dict) -> dict:
    def money(value: list) -> dict:
        if (
            not isinstance(value, list) or len(value) != 2
            or not isinstance(value[0], int) or not isinstance(value[1], str)
        ):
            raise RuntimeError("Public ITAD price must have an integer amount and currency")
        return {"amount": value[0] / 100, "amountInt": value[0], "currency": value[1]}

    shop_name = shops[str(price["shop"])][0]
    drm = price["drm"]
    # Direct storefront offers omit redundant DRM labels; resellers do not
    # imply any activation system when their DRM is missing.
    direct_stores = {
        "Steam": "Steam",
        "GOG": "GOG",
        "Epic Game Store": "Epic",
        "Ubisoft Store": "Ubisoft Connect",
        "Microsoft Store": "Microsoft Store",
        "Origin": "EA App",
        "EA Store": "EA App",
        "Blizzard": "Battle.net",
    }
    if not drm and shop_name in direct_stores:
        drm = [direct_stores[shop_name]]
    return {
        "shop": {"id": price["shop"], "name": shop_name},
        "price": money(price["priceNew"]),
        "regular": money(price["priceOld"]),
        "cut": price["cut"],
        "voucher": price["voucher"],
        "drm": [{"name": name} for name in drm],
        "timestamp": datetime.fromtimestamp(price["added"], timezone.utc).isoformat(),
        "expiry": (
            datetime.fromtimestamp(price["expiry"], timezone.utc).isoformat()
            if price["expiry"] is not None else None
        ),
        "url": price["url"],
    }


def build_catalog(games: list[dict]) -> dict[str, dict]:
    catalog = {}
    for game in games:
        title = get_game_title(game)
        if not title:
            continue
        key = title_key(title)
        entry = catalog.setdefault(key, {"title": title, "stores": set()})
        entry["stores"].update(get_store_names(game))
    return catalog


def matching_stores(deal: dict, supported: set[str]) -> list[str]:
    stores = set()
    for drm in deal["drm"]:
        key = normalize_name(drm["name"])
        store = STORE_ALIASES.get(key)
        # DRM-free keys from other sellers do not prove GOG ownership.
        if key == "drm free" and deal["shop"]["id"] == 35:
            store = "GOG"
        if store in supported:
            stores.add(store)
    return sorted(stores)


def eligible_deal(deal: dict, now: datetime) -> bool:
    timestamp = parse_timestamp(deal["timestamp"])
    if not now - timedelta(hours=WINDOW_HOURS) <= timestamp <= now:
        return False
    if deal.get("expiry") and parse_timestamp(deal["expiry"]) <= now:
        return False
    price = deal["price"]
    regular = deal["regular"]
    if price["currency"] != regular["currency"]:
        raise ValueError("Deal price and regular price must use the same currency")
    amount = Decimal(str(price["amount"]))
    full_amount = Decimal(str(regular["amount"]))
    if not amount.is_finite() or not full_amount.is_finite():
        raise ValueError("Deal prices must be finite")
    return (
        deal["cut"] >= MIN_DISCOUNT
        and amount >= 0
        and full_amount > 0
        and amount * 2 <= full_amount
    )


def select_games(rows: list[dict], catalog: dict[str, dict], now: datetime) -> list[dict]:
    games = {}
    seen_offers = set()
    for row in rows:
        # Never strip edition names or use substring matches for ownership.
        if row["type"] != "game":
            continue
        key = title_key(row["title"])
        gfn_game = catalog.get(key)
        if gfn_game is None:
            continue
        deal = row["deal"]
        if not eligible_deal(deal, now):
            continue
        stores = matching_stores(deal, gfn_game["stores"])
        if not stores:
            continue
        identity = (row["id"], deal["shop"]["id"], deal["url"])
        if identity in seen_offers:
            continue
        seen_offers.add(identity)
        assets = row.get("assets") or {}
        game = games.setdefault(row["id"], {
            "id": row["id"],
            "title": row["title"],
            "gfn_title": gfn_game["title"],
            "normalized_title": key,
            "image_url": assets.get("banner400") or assets.get("banner300"),
            "itad_url": f"https://isthereanydeal.com/game/{row['slug']}/info/",
            "gfn_stores": sorted(gfn_game["stores"]),
            "offers": [],
        })
        game["offers"].append({**deal, "gfn_stores": stores})
    for game in games.values():
        game["offers"].sort(key=lambda offer: (
            offer["price"]["currency"],
            Decimal(str(offer["price"]["amount"])),
            -offer["cut"],
            offer["shop"]["name"],
        ))
        best = {}
        for offer in game["offers"]:
            for store in offer["gfn_stores"]:
                best.setdefault(store, offer)
        game["offers"] = [
            {**offer, "gfn_stores": [
                store for store in offer["gfn_stores"] if best[store] is offer
            ]}
            for offer in game["offers"]
            if any(best[store] is offer for store in offer["gfn_stores"])
        ]
    return list(games.values())


def critic_score(game: dict) -> float | None:
    data = game.get("opencritic")
    score = data.get("top_critic_score") if isinstance(data, dict) else None
    if isinstance(score, (int, float)) and 0 <= score <= 100:
        return score
    return None


def rank_games(games: list[dict]) -> list[dict]:
    return sorted(games, key=lambda game: (
        critic_score(game) is None,
        -(critic_score(game) or 0),
        title_key(game["title"]),
    ))


def enrich_games(games: list[dict], cache: dict, now: datetime) -> None:
    client = OpenCriticClient()
    for game in games:
        data = get_opencritic_data(client, cache, game, now)
        # The shared search also allows partial title matches; don't rank a sequel
        # or an unverified edition using a different game's reviews.
        if data and title_key(data.get("title") or "") != game["normalized_title"]:
            print(f"WARNING: ignoring non-exact OpenCritic match for {game['title']}")
            data = None
        game["opencritic"] = data


def save_output(data: dict) -> None:
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = OUTPUT_FILE.with_suffix(".tmp")
    temporary_file.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    temporary_file.replace(OUTPUT_FILE)


def main() -> None:
    country = os.getenv("GFN_COUNTRY", "CH").strip().upper()
    if len(country) != 2 or not country.isalpha():
        raise ValueError("GFN_COUNTRY must be a two-letter country code")
    client = ItadClient(country)
    catalog = build_catalog(fetch_all_games())
    rows = client.fetch_deals()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    games = select_games(rows, catalog, now)
    cache = load_opencritic_cache()
    enrich_games(games, cache, now)
    save_opencritic_cache(cache)
    save_output({
        "generated_at": now.isoformat(),
        "country": country,
        "window_hours": WINDOW_HOURS,
        "minimum_discount": MIN_DISCOUNT,
        "source_url": "https://isthereanydeal.com/",
        "source_method": "public_browser",
        "scanned_offers": len(rows),
        "games": rank_games(games),
    })
    print(f"Published {len(games)} GFN games from {len(rows)} ITAD offers for {country}.")


if __name__ == "__main__":
    try:
        main()
    except (BrowserError, requests.RequestException, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
