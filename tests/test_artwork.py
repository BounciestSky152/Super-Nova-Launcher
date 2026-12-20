"""Automatic artwork for games that have none."""
import json

import requests


class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class _Web:
    headers: dict = {}

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        if self.fail:
            raise requests.ConnectionError("offline")
        if "storesearch" in url:
            return _Resp({"items": [{"type": "app", "id": 367520, "name": "Hollow Knight"}]
                          if params["term"].lower().startswith("hollow") else []})
        if url.endswith("/steam/external_releases/367520"):
            return _Resp({"game": {"square_icon": {"url_format": "https://img/icon{formatter}.{ext}"},
                                   "vertical_cover": {"url_format": "https://img/cover{formatter}.{ext}"}}})
        if "catalog.gog.com" in url:
            return _Resp({"products": [{"id": "1207658930", "title": "The Witcher 3: Wild Hunt",
                                        "coverHorizontal": "https://gog/h.jpg"}]})
        return _Resp({}, 404)


def test_finder_prefers_gamesdb_then_steam_and_caches(services):
    from nebula.core.artwork import ArtworkFinder, normalize, same_game

    assert normalize("The Witcher® 3: Wild Hunt – Game of the Year Edition") == "witcher 3 wild hunt"
    assert same_game("HOLLOW KNIGHT", "Hollow Knight") and not same_game("Halo", "Hollow Knight")
    web = _Web()
    finder = ArtworkFinder(services.db, web)
    art = finder.find("Hollow Knight")
    assert art["icon"] == "https://img/icon.jpg" and art["cover"] == "https://img/cover.jpg"
    assert art["hero"].endswith("/367520/library_hero.jpg") and art["source"] == "steam:367520"
    n = len(web.calls)
    assert finder.find("hollow knight")["icon"] and len(web.calls) == n  # cached
    witcher = finder.find("The Witcher 3: Wild Hunt")
    assert witcher["horizontal"] == "https://gog/h.jpg" and witcher["source"] == "gog:1207658930"
    assert finder.find("Nothing Like This Exists") == {}
    n = len(web.calls)
    finder.find("Nothing Like This Exists")
    assert len(web.calls) == n  # a miss is remembered too


def test_network_failure_is_not_cached(services):
    from nebula.core.artwork import ArtworkFinder

    finder = ArtworkFinder(services.db, _Web(fail=True))
    assert finder.find("Hollow Knight") == {}
    finder.http = _Web()
    assert finder.find("Hollow Knight")["icon"]


def test_local_icon_and_fill(services, tmp_path):
    from nebula.core.artwork import ArtworkFinder, local_icon
    from nebula.core.models import Game

    (tmp_path / "readme.txt").write_text("x")
    (tmp_path / "game.ico").write_bytes(b"\0")
    assert local_icon(str(tmp_path)) == str(tmp_path / "game.ico")
    (tmp_path / "icon.png").write_bytes(b"\0")
    assert local_icon(str(tmp_path)) == str(tmp_path / "icon.png")
    g = Game("local", "hk", "Hollow Knight", installed=True, install_path=str(tmp_path), cover="/my/cover.png")
    assert ArtworkFinder(services.db, _Web()).fill(g)
    assert g.cover == "/my/cover.png"  # never replaces art the game already has
    assert g.icon == str(tmp_path / "icon.png") and g.hero.endswith("library_hero.jpg")


def test_library_sync_fills_missing_art(services, qapp, monkeypatch):
    from nebula.core import artwork
    from nebula.core.models import Game

    monkeypatch.setattr(artwork.requests, "Session", _Web)
    services.settings.set("library.fetch_artwork", True)
    integ = services.integrations["local"]
    monkeypatch.setattr(integ, "fetch_library", lambda: [Game("local", "x", "Hollow Knight")])
    done = []
    services.library.refresh(["local"], on_done=done.append)
    for _ in range(200):
        qapp.processEvents()
        g = services.library.games.get("local:x")
        if g and g.icon:
            break
        __import__("time").sleep(0.02)
    assert g.icon == "https://img/icon.jpg" and json.dumps(g.extra).count("steam:367520")
