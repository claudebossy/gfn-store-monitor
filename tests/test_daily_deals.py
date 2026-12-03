import copy
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from gfn_daily_deals import (
    ItadClient,
    build_catalog,
    eligible_deal,
    enrich_games,
    matching_stores,
    partition_filters,
    public_offer,
    rank_games,
    select_games,
)

NOW = datetime(2026, 11, 20, 21, 0, tzinfo=timezone.utc)


def offer(drm="Steam", shop_id=6, amount=10, cut=50):
    return {
        "shop": {"id": shop_id, "name": "Fanatical"},
        "price": {"amount": amount, "amountInt": int(amount * 100), "currency": "CHF"},
        "regular": {"amount": 20, "amountInt": 2000, "currency": "CHF"},
        "cut": cut,
        "drm": [{"id": 61, "name": drm}],
        "timestamp": (NOW - timedelta(hours=1)).isoformat(),
        "expiry": None,
        "voucher": "SAVE",
        "url": f"https://itad.link/offer-{shop_id}/?affiliate=original",
    }


def row(title="A Game", deal=None, game_id="game"):
    return {
        "id": game_id,
        "slug": "a-game",
        "title": title,
        "type": "game",
        "assets": {},
        "deal": deal or offer(),
    }


class DailyDealsTests(unittest.TestCase):
    def setUp(self):
        self.catalog = build_catalog([{
            "title": "A Game",
            "variants": [{"appStore": "STEAM"}],
        }])

    def test_matching_activation_not_retailer_or_cheapest_price(self):
        unsupported = row(deal=offer("Epic Games Store", shop_id=61, amount=5, cut=75))
        supported = row(deal=offer("Steam", shop_id=6))
        games = select_games([unsupported, supported, supported], self.catalog, NOW)
        self.assertEqual(len(games), 1)
        self.assertEqual(len(games[0]["offers"]), 1)
        selected = games[0]["offers"][0]
        self.assertEqual(selected["gfn_stores"], ["STEAM"])
        self.assertEqual(selected["url"], supported["deal"]["url"])
        self.assertEqual(selected["price"], supported["deal"]["price"])
        self.assertEqual(selected["voucher"], "SAVE")

    def test_discount_threshold_uses_actual_prices_not_rounded_cut(self):
        for amount, cut, expected in [(10, 50, True), (10.01, 50, False),
                                      (10, 49, False), (0, 100, True)]:
            with self.subTest(amount=amount, cut=cut):
                self.assertEqual(eligible_deal(offer(amount=amount, cut=cut), NOW), expected)

    def test_only_cheapest_eligible_offer_per_supported_storefront_survives(self):
        catalog = build_catalog([{
            "title": "A Game",
            "variants": [{"appStore": "STEAM"}, {"appStore": "EPIC"}],
        }])
        games = select_games([
            row(deal=offer("Steam", 6, amount=10, cut=50)),
            row(deal=offer("Steam", 19, amount=8, cut=60)),
            row(deal=offer("Epic", 16, amount=9, cut=55)),
        ], catalog, NOW)
        self.assertEqual(
            [(deal["shop"]["id"], deal["gfn_stores"]) for deal in games[0]["offers"]],
            [(19, ["STEAM"]), (16, ["EPIC"])],
        )

    def test_time_window_boundaries_timezones_and_expiry(self):
        for hours, expected in [(24, True), (24.001, False), (0, True), (-1, False)]:
            deal = offer()
            deal["timestamp"] = (NOW - timedelta(hours=hours)).isoformat()
            with self.subTest(hours=hours):
                self.assertEqual(eligible_deal(deal, NOW), expected)
        deal = offer()
        deal["timestamp"] = "2026-11-20T21:00:00+01:00"
        self.assertTrue(eligible_deal(deal, NOW))
        deal["expiry"] = NOW.isoformat()
        self.assertFalse(eligible_deal(deal, NOW))
        deal["expiry"] = (NOW + timedelta(seconds=1)).isoformat()
        self.assertTrue(eligible_deal(deal, NOW))
        deal["timestamp"] = "2026-11-20T20:00:00"
        with self.assertRaises(ValueError):
            eligible_deal(deal, NOW)

    def test_title_matching_preserves_editions_and_excludes_dlc(self):
        candidates = [
            row("A Game Deluxe Edition", game_id="edition"),
            row("A Game 2", game_id="sequel"),
            row("A Game Remastered", game_id="remaster"),
            row("A Game\u2122", game_id="exact"),
            {**row(), "type": "dlc"},
            {**row(), "type": "package"},
        ]
        games = select_games(candidates, self.catalog, NOW)
        self.assertEqual([game["id"] for game in games], ["exact"])

    def test_gog_drm_free_and_other_launcher_aliases(self):
        self.assertEqual(matching_stores(offer("Drm Free", 35), {"GOG"}), ["GOG"])
        self.assertEqual(matching_stores(offer("Drm Free", 6), {"GOG"}), [])
        for drm, store in [("Ubisoft Connect", "UPLAY"), ("Ubisoft Store", "UPLAY"),
                           ("Origin", "EA_APP"), ("EA Store", "EA_APP"),
                           ("Epic Game Store", "EPIC"), ("Battle.net", "BATTLENET")]:
            with self.subTest(drm=drm):
                self.assertEqual(matching_stores(offer(drm), {store}), [store])
        self.assertEqual(matching_stores(offer("Unknown"), {"STEAM"}), [])

    def test_rank_unrated_last_and_reject_unrelated_opencritic_match(self):
        games = [
            {"title": "Unrated", "opencritic": None},
            {"title": "Lower", "opencritic": {"top_critic_score": 70}},
            {"title": "Best", "opencritic": {"top_critic_score": 91}},
        ]
        self.assertEqual([g["title"] for g in rank_games(games)], ["Best", "Lower", "Unrated"])
        selected = select_games([row()], self.catalog, NOW)
        with patch("gfn_daily_deals.get_opencritic_data", return_value={
            "title": "A Game 2", "top_critic_score": 95,
        }):
            enrich_games(selected, {}, NOW)
        self.assertIsNone(selected[0]["opencritic"])

    def test_public_pages_accumulate_until_all_game_and_price_data_arrives(self):
        client = ItadClient("CH")
        client.receive_payload("/deals/api/list/", {"done": False, "data": ["game"]})
        client.receive_payload("/deals/api/games/", [["game", row()]])
        pending = [lambda: client.receive_payload("/deals/api/prices/", [["game", [offer()]]])]

        class Page:
            def wait_for_timeout(self, milliseconds):
                pending.pop()()

        client.wait_for_data(Page())
        client.receive_payload("/deals/api/list/", {"done": True, "data": ["second"]})
        self.assertEqual(client.ids, {"game", "second"})
        self.assertTrue(client.done)
        client.reset_prices()
        self.assertEqual(client.ids, set())
        self.assertEqual(client.prices, {})
        self.assertIn("game", client.games)

    def test_incomplete_or_malformed_public_pages_fail_explicitly(self):
        client = ItadClient("CH")
        with self.assertRaisesRegex(RuntimeError, "invalid shape"):
            client.receive_payload("/deals/api/list/", {"data": [], "done": None})
        with self.assertRaisesRegex(RuntimeError, "invalid shape"):
            client.receive_payload("/deals/api/prices/", [["game", None]])
        with patch("gfn_daily_deals.REQUEST_TIMEOUT", 0):
            with self.assertRaisesRegex(RuntimeError, "no partial snapshot"):
                client.wait_for_data(None)

    def test_public_offer_retains_integer_prices_dates_drm_and_affiliate_links(self):
        raw = {
            "shop": 6,
            "priceNew": [999, "EUR"],
            "priceOld": [1999, "EUR"],
            "cut": 50,
            "voucher": "SAVE",
            "drm": ["Steam"],
            "added": int((NOW - timedelta(hours=1)).timestamp()),
            "expiry": int((NOW + timedelta(hours=1)).timestamp()),
            "url": offer()["url"],
        }
        parsed = public_offer(raw, {"6": ["Fanatical", 1]})
        self.assertEqual(parsed["price"], {"amount": 9.99, "amountInt": 999, "currency": "EUR"})
        self.assertEqual(parsed["url"], raw["url"])
        self.assertEqual(parsed["drm"], [{"name": "Steam"}])
        self.assertEqual(parsed["voucher"], "SAVE")
        self.assertTrue(eligible_deal(parsed, NOW))
        raw["drm"] = []
        direct = public_offer(raw, {"6": ["Steam", 1]})
        self.assertEqual(matching_stores(direct, {"STEAM"}), ["STEAM"])
        reseller = public_offer(raw, {"6": ["Fanatical", 1]})
        self.assertEqual(matching_stores(reseller, {"STEAM"}), [])

    def test_prices_cannot_be_mixed_across_currencies(self):
        deal = copy.deepcopy(offer())
        deal["regular"]["currency"] = "EUR"
        with self.assertRaisesRegex(ValueError, "same currency"):
            eligible_deal(deal, NOW)

    def test_public_search_partitions_cover_all_cent_prices_without_overlap(self):
        filters = {"drm": [61], "price": {"min": 1, "max": 5}}
        parts = partition_filters(filters, [
            {"priceNew": [100, "EUR"]},
            {"priceNew": [249, "EUR"]},
            {"priceNew": [500, "EUR"]},
        ], [6, 61])
        self.assertEqual(parts[0]["price"], {"min": 1, "max": 2.49})
        self.assertEqual(parts[1]["price"], {"min": 2.5, "max": 5})
        for cents in range(100, 501):
            matches = [
                part for part in parts
                if round(part["price"]["min"] * 100) <= cents
                <= round(part["price"]["max"] * 100)
            ]
            self.assertEqual(len(matches), 1)

    def test_same_price_groups_split_by_discount_then_retailer(self):
        offers = [{"priceNew": [99, "EUR"]}]
        parts = partition_filters(
            {"price": {"min": 0.99, "max": 0.99}}, offers, [6, 61],
        )
        self.assertEqual([part["cut"] for part in parts],
                         [{"min": 50, "max": 75}, {"min": 76, "max": 100}])
        filters = {"price": {"min": 0.99, "max": 0.99}, "cut": {"min": 90, "max": 90}}
        parts = partition_filters(filters, offers, [6, 61])
        self.assertEqual([part["shops"] for part in parts], [[6], [61]])

    def test_preferred_offer_outside_candidate_range_cannot_create_invalid_partitions(self):
        parts = partition_filters(
            {"price": {"min": 1, "max": 5}},
            [{"priceNew": [50, "EUR"]}],
            [61],
        )
        self.assertEqual(parts[0]["price"], {"min": 1, "max": 1})
        self.assertEqual(parts[1]["price"], {"min": 1.01, "max": 5})
        parts = partition_filters(
            {"price": {"min": 10, "max": None}},
            [{"priceNew": [50, "EUR"]}],
            [61],
        )
        self.assertEqual(parts[0]["price"], {"min": 10, "max": 20})
        self.assertEqual(parts[1]["price"], {"min": 20.01, "max": None})


if __name__ == "__main__":
    unittest.main()
