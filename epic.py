"""
epic.py — Interroge l'API publique Epic Games Store.
"""

import requests
from datetime import datetime, timezone
from logger import log

API_URL = (
    "https://store-site-backend-static-ipv4.ak.epicgames.com"
    "/freeGamesPromotions?locale=fr&country=FR&allowCountries=FR"
)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}


def _extract_image(game: dict) -> str | None:
    images = game.get("keyImages", [])
    for wanted in ("Thumbnail", "DieselStoreFrontWide", "OfferImageWide"):
        for img in images:
            if img.get("type") == wanted:
                return img.get("url")
    return images[0].get("url") if images else None


def _extract_price(game: dict) -> str | None:
    try:
        p = game["price"]["totalPrice"]["fmtPrice"]["originalPrice"]
        return p if p not in ("0", "Free", "", "0,00 €") else None
    except (KeyError, TypeError):
        return None


def _free_dates(game: dict, key: str) -> tuple[str, str] | None:
    """Retourne (startDate, endDate) ISO du premier offer 100% gratuit du groupe `key`."""
    try:
        for group in game["promotions"][key]:
            for offer in group.get("promotionalOffers", []):
                if offer["discountSetting"]["discountPercentage"] == 0:
                    return offer["startDate"], offer["endDate"]
    except (KeyError, TypeError):
        pass
    return None


def _is_free_now(game: dict) -> bool:
    now = datetime.now(timezone.utc)
    dates = _free_dates(game, "promotionalOffers")
    if not dates:
        return False
    start = datetime.fromisoformat(dates[0].replace("Z", "+00:00"))
    end   = datetime.fromisoformat(dates[1].replace("Z", "+00:00"))
    return start <= now <= end


def _is_free_next(game: dict) -> bool:
    now = datetime.now(timezone.utc)
    dates = _free_dates(game, "upcomingPromotionalOffers")
    if not dates:
        return False
    start = datetime.fromisoformat(dates[0].replace("Z", "+00:00"))
    return start > now


def _page_slugs(game: dict, source: str) -> list[str]:
    """Les pageSlug de `catalogNs` (tout le jeu) ou `offerMappings` (cette offre)."""
    container = game.get(source) or {}
    mappings  = container.get("mappings") if isinstance(container, dict) else container
    return [m["pageSlug"] for m in mappings or [] if m.get("pageSlug")]


def _is_mobile_slug(slug: str) -> bool:
    """Les pages mobiles ont '-ios-' ou '-android-' avant le hash final."""
    s = slug.lower()
    return any(f"-{p}-" in s or s.endswith(f"-{p}") for p in ("ios", "android"))


def _extract_slug(game: dict) -> str:
    """
    Slug de la page PC de l'offre ("" si inconnu).

    offerMappings d'abord : c'est la page de cette offre précise. catalogNs liste
    toutes les pages du jeu dans le désordre (démo, DLC, versions mobiles) et
    menait par exemple au Supporter Pack de Dungeon Clawler au lieu du jeu.
    """
    slugs = _page_slugs(game, "offerMappings") + _page_slugs(game, "catalogNs")
    if slugs:
        return next((s for s in slugs if not _is_mobile_slug(s)), slugs[0])

    # Un jeu mystère pas encore révélé a pour productSlug la chaîne "[]".
    slug = (game.get("productSlug") or "").split("/")[0]
    return slug if slug != "[]" else ""


def _is_placeholder(game: dict) -> bool:
    """
    Offre « Mystery Game » des soldes de fin d'année : une coquille sans page ni
    prix, avec un id et un namespace à elle. Le vrai jeu est une autre offre, que
    seul productSlug permet de retrouver (voir attach_real_offer).
    """
    return bool(game.get("isCodeRedemptionOnly")) and not (
        _page_slugs(game, "offerMappings") or _page_slugs(game, "catalogNs")
    )


def _discount_end_date(game: dict) -> str | None:
    """
    Fin de la remise pour un jeu à -100% hors promo hebdo.
    Ces offres ont `promotions: null` — la date vit dans
    price.lineOffers[].appliedRules[].endDate.
    """
    try:
        for line in game["price"]["lineOffers"]:
            for rule in line.get("appliedRules") or []:
                if rule.get("endDate"):
                    return rule["endDate"]
    except (KeyError, TypeError):
        pass
    return None


def _parse_game(game: dict, status: str) -> dict:
    slug = _extract_slug(game)
    url = (
        f"https://store.epicgames.com/fr/p/{slug}"
        if slug else "https://store.epicgames.com/fr/free-games"
    )

    # Dates de la promo (current ou upcoming selon le statut)
    if status == "surprise":
        # Pas de bloc `promotions` sur ces offres — cf _discount_end_date
        start_date, end_date = None, _discount_end_date(game)
    else:
        key = "promotionalOffers" if status == "current" else "upcomingPromotionalOffers"
        dates = _free_dates(game, key)
        start_date, end_date = (dates if dates else (None, None))

    return {
        "id"             : game.get("id", ""),
        "title"          : game.get("title", "Jeu inconnu"),
        "description"    : game.get("description", ""),
        "slug"           : slug,
        "url"            : url,
        "image"          : _extract_image(game),
        "original_price" : _extract_price(game),
        "status"         : status,
        "namespace"      : game.get("namespace", ""),
        "placeholder"    : _is_placeholder(game),
        "offer_type"     : game.get("offerType", ""),
        "start_date"     : start_date,
        "end_date"       : end_date,
    }


def get_free_games() -> list[dict]:
    """
    Appelle l'API Epic.
    Retourne une liste de jeux (current + next).
    Lève une exception si l'API est inaccessible.
    """
    try:
        resp = requests.get(API_URL, headers=HEADERS, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as e:
        log.error(f"API Epic inaccessible : {e}")
        raise

    items = resp.json()["data"]["Catalog"]["searchStore"]["elements"]
    result = []
    for game in items:
        if game.get("offerType") not in ("BASE_GAME", "OTHERS", "DLC"):
            continue
        if _is_free_now(game):
            result.append(_parse_game(game, "current"))
        elif _is_free_next(game):
            result.append(_parse_game(game, "next"))

    log.info(f"API Epic : {sum(1 for g in result if g['status']=='current')} jeu(x) gratuit(s) actuellement, "
             f"{sum(1 for g in result if g['status']=='next')} à venir.")
    return result


GRAPHQL_URL = "https://store.epicgames.com/graphql"


# ── Jeux mystère : retrouver la vraie offre ────────────────────

PAGE_OFFER_QUERY = """
query pageOffer($slug: String!, $country: String!, $locale: String!) {
  StorePageMapping {
    mapping(pageSlug: $slug) {
      mappings {
        offer(locale: $locale) {
          id
          namespace
          price(country: $country) {
            totalPrice { fmtPrice(locale: $locale) { originalPrice } }
          }
        }
      }
    }
  }
}
"""


def attach_real_offer(game: dict) -> None:
    """
    Complète un jeu mystère avec l'offre du vrai jeu, trouvée par sa page :
    `real_id` (pour ne pas le réannoncer en surprise), le prix habituel et
    l'offre à mettre au panier. Sans effet sur un jeu normal ou si Epic ne
    répond pas : la notif part quand même, sans prix.
    """
    if not game["placeholder"] or not game["slug"]:
        return
    try:
        resp = requests.post(
            GRAPHQL_URL,
            json={
                "query"    : PAGE_OFFER_QUERY,
                "variables": {"slug": game["slug"], "country": "FR", "locale": "fr"},
            },
            headers=HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        offer = resp.json()["data"]["StorePageMapping"]["mapping"]["mappings"]["offer"]
        real_id, namespace = offer["id"], offer["namespace"]
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        log.warning(f"[MYSTERE] Vraie offre introuvable pour {game['title']} : {e!r}")
        return

    game["real_id"]        = real_id
    game["cart_offers"]    = [{"platform": "pc", "namespace": namespace, "id": real_id}]
    game["original_price"] = game["original_price"] or _extract_price(offer)
    log.info(f"[MYSTERE] {game['title']} : vraie offre {real_id}")


OFFER_PRICE_QUERY = """
query offerPrice($id: String!, $namespace: String!, $country: String!) {
  Catalog {
    catalogOffer(id: $id, namespace: $namespace) {
      price(country: $country) { totalPrice { discountPrice } }
    }
  }
}
"""


def is_free_in_store(namespace: str, offer_id: str) -> bool | None:
    """True si l'offre (PC ou mobile) coûte vraiment 0 € en ce moment, None si
    Epic ne répond pas. Une promo peut être annoncée avant que le prix baisse."""
    try:
        resp = requests.post(
            GRAPHQL_URL,
            json={
                "query"    : OFFER_PRICE_QUERY,
                "variables": {"id": offer_id, "namespace": namespace, "country": "FR"},
            },
            headers=HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()["data"]["Catalog"]["catalogOffer"]["price"]["totalPrice"]["discountPrice"] == 0
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        log.warning(f"[PRIX] Prix illisible pour l'offre {offer_id} : {e!r}")
        return None


def same_game(a: dict, b: dict) -> bool:
    """Même jeu sous deux offres différentes : même page, ou même titre."""
    if a["slug"] and a["slug"] == b["slug"]:
        return True
    return a["title"].strip().casefold() == b["title"].strip().casefold()


# ── Bonus : -100% surprise (hors promo hebdo) ──────────────────

SEARCH_QUERY = """
query searchStoreQuery($category: String, $count: Int, $country: String!, $locale: String,
                       $onSale: Boolean, $sortBy: String, $sortDir: String) {
  Catalog {
    searchStore(category: $category, count: $count, country: $country, locale: $locale,
                onSale: $onSale, sortBy: $sortBy, sortDir: $sortDir) {
      elements {
        id
        title
        description
        namespace
        offerType
        productSlug
        urlSlug
        keyImages { type url }
        catalogNs { mappings { pageSlug } }
        offerMappings { pageSlug }
        price(country: $country) {
          totalPrice {
            discountPrice
            originalPrice
            fmtPrice(locale: $locale) { originalPrice discountPrice }
          }
          lineOffers { appliedRules { endDate discountSetting { discountPercentage } } }
        }
      }
    }
  }
}
"""


def get_surprise_free_games(exclude_ids: set[str] | None = None) -> list[dict]:
    """
    Cherche les jeux du catalogue actuellement à 0€ (hors promo hebdo).
    Filtre les démos et les jeux déjà couverts par get_free_games().
    Retourne une liste vide en cas d'erreur (non bloquant).

    NB : ne PAS utiliser `priceRange: "[0,0]"` ici — ce filtre porte sur le prix
    de base, donc il ne remonte que du free-to-play (originalPrice == 0), que le
    filtre `original == 0` plus bas rejette ensuite intégralement. On trie par
    prix courant croissant sur les offres en promo : les 0€ arrivent en tête.
    """
    exclude_ids = exclude_ids or set()
    try:
        resp = requests.post(
            GRAPHQL_URL,
            json={
                "query": SEARCH_QUERY,
                "variables": {
                    "category": "games/edition/base",
                    "count"   : 40,   # Epic plafonne la réponse à 40 quand sortBy est présent
                    "country" : "FR",
                    "locale"  : "fr",
                    "onSale"  : True,
                    "sortBy"  : "currentPrice",
                    "sortDir" : "ASC",
                },
            },
            headers={**HEADERS, "Content-Type": "application/json"},
            timeout=15,
        )
        resp.raise_for_status()
        elements = resp.json()["data"]["Catalog"]["searchStore"]["elements"]
    except (requests.RequestException, KeyError, TypeError) as e:
        log.warning(f"[SURPRISE] API searchStore inaccessible : {e}")
        return []

    result = []
    for game in elements:
        # Skip démos, bundles, addons
        if game.get("offerType") not in ("BASE_GAME", "OTHERS"):
            continue
        # Skip si déjà notifié via la promo hebdo
        if game.get("id") in exclude_ids:
            continue
        # Vérif réelle du prix actuel
        try:
            current_price = game["price"]["totalPrice"]["discountPrice"]
            original      = game["price"]["totalPrice"]["originalPrice"]
        except (KeyError, TypeError):
            continue
        # On veut un jeu normalement payant, actuellement à 0
        if current_price != 0 or original == 0:
            continue

        parsed = _parse_game(game, "surprise")
        # Le catalogue garde parfois le prix à 0 un moment après la fin de la promo
        end = parsed["end_date"]
        if end and datetime.fromisoformat(end.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
            continue
        result.append(parsed)

    log.info(f"[SURPRISE] {len(result)} jeu(x) à -100% hors promo hebdo.")
    return result
