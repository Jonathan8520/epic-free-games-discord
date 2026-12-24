"""
test_doublons.py — Un jeu gratuit = une seule notif, quel que soit l'ordre dans
lequel les API d'Epic le montrent, et jamais de jeu payant au panier. Hors ligne : ni Epic ni Discord ne sont appelés.

    py -3 test_doublons.py
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ["DISCORD_WEBHOOK"] = "https://discord.invalid/test"

import epic
import main
import notifier

NOW = datetime.now(timezone.utc)


def iso(delta: timedelta) -> str:
    return (NOW + delta).strftime("%Y-%m-%dT%H:%M:%S.000Z")


START, END = iso(timedelta(hours=-1)), iso(timedelta(hours=23))


def mystery(slug="fortune-seller-218103", title="Fortune Seller", start=START, end=END, key="promotionalOffers"):
    """La coquille « Mystery Game » telle que freeGamesPromotions la renvoie."""
    offers = [{"promotionalOffers": [{"startDate": start, "endDate": end,
                                      "discountSetting": {"discountPercentage": 0}}]}]
    return {
        "id": "coquille", "namespace": "ns-coquille", "title": title, "offerType": "OTHERS",
        "isCodeRedemptionOnly": True, "productSlug": slug, "urlSlug": "holidaysale-mysterygame8-2026",
        "catalogNs": {"mappings": []}, "offerMappings": [], "keyImages": [],
        "price": {"totalPrice": {"fmtPrice": {"originalPrice": "0"}}},
        "promotions": {"promotionalOffers": [], "upcomingPromotionalOffers": [], key: offers},
    }


def catalog(id="vrai", title="Fortune Seller", slug="fortune-seller-218103", end=END):
    """Une offre à -100 % telle que la recherche de surprises la renvoie."""
    return {
        "id": id, "namespace": f"ns-{id}", "title": title, "offerType": "BASE_GAME", "keyImages": [],
        "catalogNs": {"mappings": [{"pageSlug": "un-dlc-1"}, {"pageSlug": slug}, {"pageSlug": "jeu-ios-2"}]},
        "offerMappings": [{"pageSlug": slug}],
        "price": {"totalPrice": {"discountPrice": 0, "originalPrice": 629, "fmtPrice": {"originalPrice": "6,29 €"}},
                  "lineOffers": [{"appliedRules": [{"endDate": end}]}]},
    }


MOBILE = {"id": "m", "key": "jeu-mobile", "offer_ids": ["m"], "title": "Jeu mobile", "platforms": "ios",
          "urls": {"ios": "https://x/ios"}, "cart_offers": [{"platform": "ios", "namespace": "ns-m", "id": "m"}]}


class Bot(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_file = os.path.join(folder.name, "state.json")
        self.write_state({})

    def write_state(self, games):
        with open(self.state_file, "w") as f:
            json.dump({"games": games}, f)

    def run_bot(self, promos=(), surprises=(), mobile=(), lookup=True, prices=None):
        """Un run complet. Retourne les embeds envoyés à Discord.
        prices : {offerId: prix successifs en centimes}, 0 par défaut ; None = illisible."""
        prices = {k: list(v) for k, v in (prices or {}).items()}

        def response(elements):
            return mock.Mock(json=lambda: {"data": {"Catalog": {"searchStore": {"elements": list(elements)}}}})

        def price(offer_id):
            values = prices.get(offer_id, [0])
            value  = values.pop(0) if len(values) > 1 else values[0]
            total  = None if value is None else {"totalPrice": {"discountPrice": value}}
            return mock.Mock(json=lambda: {"data": {"Catalog": {"catalogOffer": {"price": total}}}})

        def post(url, json=None, **_):
            if "catalogOffer" in json["query"]:
                return price(json["variables"]["id"])
            if "StorePageMapping" not in json["query"]:
                return response(surprises)
            if not lookup:
                raise epic.requests.ConnectionError("Epic ne répond pas")
            offer = {k: catalog()[k] for k in ("id", "namespace", "price")}
            return mock.Mock(json=lambda: {"data": {"StorePageMapping": {"mapping": {"mappings": {"offer": offer}}}}})

        sent = []
        clock = iter(range(0, 10**6, 30))  # chaque lecture de l'heure avance de 30 s
        with mock.patch.object(main.cfg, "STATE_FILE", self.state_file, create=True), \
             mock.patch.object(epic.requests, "get", lambda *a, **k: response(promos)), \
             mock.patch.object(epic.requests, "post", post), \
             mock.patch.object(main, "get_epic_mobile_games", lambda fresh=False: list(mobile)), \
             mock.patch.object(main, "scan_scheduled_claims", lambda: []), \
             mock.patch.object(main, "MOBILE_WAIT_MAX", timedelta(0)), \
             mock.patch.object(main.time, "sleep"), \
             mock.patch.object(main.time, "monotonic", lambda: next(clock)), \
             mock.patch.object(notifier, "_post", lambda url, payload, **k: sent.append(payload["embeds"][0]) or True):
            main.main()
        return sent

    def titles(self, *args, **kwargs):
        return [e["title"] for e in self.run_bot(*args, **kwargs)]

    def test_jeu_mystere_annonce_une_fois(self):
        sent = self.run_bot([mystery()], [catalog()])
        self.assertEqual([e["title"] for e in sent], ["🎮 Fortune Seller"])
        self.assertIn("6,29 €", sent[0]["fields"][0]["value"])
        self.assertEqual(self.titles([mystery()], [catalog()]), [])

    def test_catalogue_en_retard(self):
        # 21/12/2026 : la surprise Demonic Mahjong est partie 7 h après l'annonce
        self.assertEqual(self.titles([mystery()], []), ["🎮 Fortune Seller"])
        self.assertEqual(self.titles([mystery()], [catalog()]), [])

    def test_catalogue_en_avance(self):
        self.assertEqual(self.titles([], [catalog()]), ["💎 Fortune Seller"])
        self.assertEqual(self.titles([mystery()], [catalog()]), [])

    def test_vraie_offre_introuvable(self):
        self.assertEqual(self.titles([mystery()], [catalog()], lookup=False), ["🎮 Fortune Seller"])
        self.assertEqual(self.titles([mystery()], [catalog()], lookup=False), [])
        # titre traduit différemment : la page suffit à reconnaître le jeu
        self.write_state({})
        self.assertEqual(self.titles([mystery()], [catalog(title="Autre titre")], lookup=False), ["🎮 Fortune Seller"])

    def test_jeu_deja_offert_une_autre_annee(self):
        self.write_state({"vrai": {"title": "Fortune Seller", "notified_at": iso(timedelta(days=-365))}})
        self.assertEqual(self.titles([mystery()], [catalog()]), ["🎮 Fortune Seller"])

    def test_vraie_surprise_toujours_annoncee(self):
        sent = self.titles([mystery()], [catalog(), catalog("autre", "Bunnyhop", "bunnyhop-a179fb")])
        self.assertEqual(sent, ["🎮 Fortune Seller", "💎 Bunnyhop", "📋 Récapitulatif"])

    def test_surprise_terminee_ignoree(self):
        self.assertEqual(self.titles([], [catalog(end=iso(timedelta(minutes=-1)))]), [])

    def test_surprise_pc_sans_lien_mobile_ni_dlc(self):
        links = self.run_bot([], [catalog()])[0]["fields"][-1]["value"]
        self.assertEqual(links, "💻 [PC](https://store.epicgames.com/fr/p/fortune-seller-218103)")

    def test_jeu_mystere_pas_encore_revele(self):
        soon = mystery("[]", "Mystery Game 9", iso(timedelta(hours=5)), iso(timedelta(hours=29)), "upcomingPromotionalOffers")
        self.assertEqual(self.run_bot([soon])[0]["url"], "https://store.epicgames.com/fr/free-games")

    def test_panier_avec_les_vraies_offres(self):
        cart = str(self.run_bot([mystery()], [], [MOBILE])[-1])
        self.assertIn("offers=1-ns-vrai-vrai", cart)
        self.assertIn("offers=1-ns-m-m", cart)
        self.assertNotIn("coquille", cart)

    def test_panier_sans_la_coquille(self):
        cart = str(self.run_bot([mystery()], [], [MOBILE], lookup=False)[-1])
        self.assertIn("offers=1-ns-m-m", cart)
        self.assertNotIn("coquille", cart)

    def test_attend_le_prix_a_zero(self):
        # 24/12/2026 : Sea of Stars encore à 31,39 € dans le panier à la sortie
        cart = str(self.run_bot([mystery()], [], [MOBILE], prices={"vrai": [3139, 3139, 0]})[-1])
        self.assertIn("offers=1-ns-vrai-vrai", cart)
        self.assertNotIn("Pas encore à 0 €", cart)

    def test_jeu_encore_payant_jamais_au_panier(self):
        for price in (3139, None):
            self.write_state({})
            sent = self.run_bot([mystery()], [], [MOBILE], prices={"vrai": [price]})
            self.assertEqual([e["title"] for e in sent], ["🎮 Fortune Seller", "📱 Jeu mobile", "📋 Récapitulatif"])
            self.assertNotIn("offers=1-ns-vrai-vrai", str(sent[-1]))
            self.assertIn("offers=1-ns-m-m", str(sent[-1]))
            self.assertIn("Pas encore à 0 €", str(sent[-1]))


class AttenteMobile(unittest.TestCase):
    def follow(self, start, now):
        with mock.patch.object(main, "datetime", wraps=datetime) as fake:
            fake.now.return_value = datetime.fromisoformat(now + "+00:00")
            return main._mobile_may_follow([{"start_date": start}])

    def test_jeudi_a_la_sortie_seulement(self):
        thursday, wednesday = "2026-12-24T16:00:00.000Z", "2026-12-23T16:00:00.000Z"
        self.assertTrue(self.follow(thursday, "2026-12-24T16:00:20"))
        self.assertFalse(self.follow(thursday, "2026-12-24T17:36:00"))
        self.assertFalse(self.follow(wednesday, "2026-12-23T16:00:20"))


if __name__ == "__main__":
    unittest.main()
