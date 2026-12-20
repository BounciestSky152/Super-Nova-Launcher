"""Finds artwork for games that have none: covers, banners, logos and square icons.

Titles are looked up on Steam's public store search (no API key), then on GOG's catalog. The images come
from GOG's game database where it knows the game (it has proper square icons), with Steam's own library
images filling any gaps. Installed games can also take an icon file from their own folder. Results,
including misses, are cached so each title is looked up at most once a week.
"""
from __future__ import annotations

import difflib
import logging
import re
import time
import unicodedata
from pathlib import Path

import requests

log = logging.getLogger(__name__)

STEAM_SEARCH = "https://store.steampowered.com/api/storesearch/"
STEAM_CDN = "https://cdn.cloudflare.steamstatic.com/steam/apps"
GOG_CATALOG = "https://catalog.gog.com/v1/catalog"
GAMESDB = "https://gamesdb.gog.com/platforms"
CACHE_KEY = "artwork.lookups"
RETRY_MISS = 7 * 86400
KEEP_HIT = 60 * 86400
ART_FIELDS = ("cover", "hero", "horizontal", "logo", "icon")
ICON_EXT = (".png", ".ico", ".svg", ".jpg")
_NOISE = re.compile(r"\b(the|edition|definitive|goty|game of the year|remastered|enhanced|complete|deluxe|"
                    r"directors cut|director s cut|pc|windows)\b")


def normalize(title: str) -> str:
    t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[™®©]", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", _NOISE.sub(" ", t)).strip()


def same_game(a: str, b: str) -> bool:
    na, nb = normalize(a), normalize(b)
    return bool(na) and (na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= 0.9)


def _image(obj) -> str:
    if isinstance(obj, dict) and obj.get("url_format"):
        return obj["url_format"].replace("{formatter}", "").replace("{ext}", "jpg")
    return ""


def local_icon(install_path: str) -> str:
    """An icon file shipped in the game's folder (``icon.png``, ``game.ico``, ...), if there is one."""
    root = Path(install_path) if install_path else None
    if not root or not root.is_dir():
        return ""
    try:
        files = [p for p in root.iterdir() if p.is_file() and p.suffix.lower() in ICON_EXT]
    except OSError:
        return ""
    named = [p for p in files if "icon" in p.stem.lower()] or [p for p in files if p.suffix.lower() == ".ico"]
    named.sort(key=lambda p: (p.suffix.lower() != ".png", len(p.name)))
    return str(named[0]) if named else ""


class ArtworkFinder:
    def __init__(self, db, session: requests.Session | None = None):
        self.db = db
        self.http = session or requests.Session()
        self.http.headers.setdefault("User-Agent", "SuperNova (Linux)")

    # -------------------------------------------------------------- lookups
    def _get(self, url: str, **params):
        r = self.http.get(url, params=params or None, timeout=15)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    def _gamesdb(self, platform: str, ident: str) -> dict:
        try:
            data = self._get(f"{GAMESDB}/{platform}/external_releases/{ident}") or {}
        except (requests.RequestException, ValueError):
            return {}
        game = data.get("game") or {}
        return {k: v for k, v in {
            "cover": _image(game.get("vertical_cover")), "hero": _image(game.get("background")),
            "horizontal": _image(game.get("background")), "logo": _image(game.get("logo")),
            "icon": _image(game.get("square_icon")),
        }.items() if v}

    def _steam(self, title: str) -> dict:
        data = self._get(STEAM_SEARCH, term=title, l="english", cc="US") or {}
        for item in data.get("items") or []:
            if item.get("type", "app") == "app" and item.get("id") and same_game(title, item.get("name", "")):
                appid = str(item["id"])
                art = {"cover": f"{STEAM_CDN}/{appid}/library_600x900_2x.jpg",
                       "hero": f"{STEAM_CDN}/{appid}/library_hero.jpg",
                       "horizontal": f"{STEAM_CDN}/{appid}/header.jpg",
                       "logo": f"{STEAM_CDN}/{appid}/logo.png"}
                art.update(self._gamesdb("steam", appid))  # GOG's database has square icons and better covers
                art["source"] = f"steam:{appid}"
                return art
        return {}

    def _gog(self, title: str) -> dict:
        data = self._get(GOG_CATALOG, query=f"like:{title}", limit=5, locale="en-US",
                         countryCode="US", currencyCode="USD", productType="in:game,pack") or {}
        for p in data.get("products") or []:
            if p.get("id") and same_game(title, p.get("title", "")):
                art = {k: v for k, v in {"cover": p.get("coverVertical", ""),
                                         "horizontal": p.get("coverHorizontal", "")}.items() if v}
                art.update(self._gamesdb("gog", str(p["id"])))
                art["source"] = f"gog:{p['id']}"
                return art
        return {}

    def find(self, title: str) -> dict:
        """Artwork URLs for ``title`` (cached); empty when nothing matched."""
        key = normalize(title)
        if not key:
            return {}
        cache = self.db.kv_get(CACHE_KEY, {}) or {}
        hit = cache.get(key)
        now = time.time()
        if hit and now - hit.get("at", 0) < (KEEP_HIT if hit.get("art") else RETRY_MISS):
            return dict(hit.get("art") or {})
        art: dict = {}
        for source in (self._steam, self._gog):
            try:
                art = source(title)
            except (requests.RequestException, ValueError) as exc:
                log.info("Artwork lookup for %r failed: %s", title, exc)
                return {}  # a network problem isn't a miss: try again next time
            if art:
                break
        cache = self.db.kv_get(CACHE_KEY, {}) or {}
        cache[key] = {"at": now, "art": art}
        if len(cache) > 3000:  # drop the oldest
            for old in sorted(cache, key=lambda k: cache[k].get("at", 0))[: len(cache) - 3000]:
                cache.pop(old, None)
        self.db.kv_set(CACHE_KEY, cache)
        return dict(art)

    # ---------------------------------------------------------------- apply
    def fill(self, game) -> bool:
        """Fill the game's missing artwork in place; True when something changed."""
        changed = False
        if not game.icon and game.installed:
            icon = local_icon(game.install_path)
            if icon:
                game.icon, changed = icon, True
        if all(getattr(game, f) for f in ART_FIELDS):
            return changed
        art = self.find(game.title)
        for field in ART_FIELDS:
            if not getattr(game, field) and art.get(field):
                setattr(game, field, art[field])
                changed = True
        if changed and art.get("source"):
            game.extra["artwork_source"] = art["source"]
        return changed
