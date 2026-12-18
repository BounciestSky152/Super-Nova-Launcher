"""Xbox / PC Game Pass through Xodus Nexus (https://github.com/domsvoboda/xodus-nexus).

Xodus Nexus keeps the games it has installed or imported in ``launcher-state.json`` inside its profile
folder. Super Nova lists those games and starts them through Nexus (``--launch-game <id>``), which sets up
its own runtime, sign-in and licensing. Installing, updating and removing stay in Nexus.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path

from nebula.core.models import Game
from nebula.core.utils import which, xdg_open
from nebula.integrations import base
from nebula.integrations.base import Integration, NotSupported
from nebula.runners.compat import LaunchSpec

log = logging.getLogger(__name__)

HOME = Path.home()
PLAYABLE = {"ready", "imported"}
APPIMAGE_DIRS = (".local/opt/nexus-launcher", ".nexus-appimage/nexus-launcher", "Applications", "Downloads")


def data_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "")
    return Path(xdg) if os.path.isabs(xdg) else HOME / ".local/share"


class XboxIntegration(Integration):
    id = "xbox"
    name = "Xbox"
    color = "#107c10"
    letter = "X"
    description = "Xbox and PC Game Pass games installed with Xodus Nexus; they launch through Nexus."
    capabilities = frozenset({base.LIBRARY, base.LAUNCH, base.STORE})

    # ------------------------------------------------------------- setup
    def profiles(self) -> list[Path]:
        """Nexus profile folders that have a launcher state (the AppImage layouts, newest first)."""
        root = data_home() / "nexus"
        return [p for p in (root / "profile", root / "rust-profiles/default/service")
                if (p / "launcher-state.json").is_file()]

    def launcher(self) -> str | None:
        exe = which("nexus-launcher", "xodus-nexus", "nexus")
        if exe:
            return exe
        for d in APPIMAGE_DIRS:
            for cand in sorted((HOME / d).glob("Nexus*.AppImage"), reverse=True):
                if os.access(cand, os.X_OK):
                    return str(cand)
        return None

    def available(self) -> bool:
        return bool(self.profiles()) or bool(self.launcher())

    def connected(self) -> bool:
        return bool(self.profiles())

    def status_text(self) -> str:
        if self.profiles():
            return "Showing games from Xodus Nexus"
        if self.launcher():
            return "Xodus Nexus found • install or import a game in Nexus to see it here"
        return "Install Xodus Nexus to play Xbox and Game Pass games"

    def connect(self, **_kw) -> None:
        self.open_platform_client()

    def open_platform_client(self) -> None:
        exe = self.launcher()
        if exe:
            subprocess.Popen([exe], start_new_session=True)
        else:
            xdg_open("https://github.com/domsvoboda/xodus-nexus#readme")

    # ---------------------------------------------------------- library
    def _games(self) -> list[tuple[Path, dict]]:
        out: list[tuple[Path, dict]] = []
        for profile in self.profiles():
            try:
                state = json.loads((profile / "launcher-state.json").read_text())
            except (OSError, ValueError) as exc:
                log.warning("Couldn't read Xodus Nexus state in %s: %s", profile, exc)
                continue
            out += [(profile, g) for g in state.get("games") or [] if isinstance(g, dict) and g.get("id")]
        return out

    def fetch_library(self) -> list[Game]:
        prev = {g.source_id: g for g in self.services.library.games_for_source(self.id)}
        games: dict[str, Game] = {}
        for profile, row in self._games():
            gid = str(row["id"])
            if gid in games:
                continue
            title = row.get("title") or row.get("packageName") or gid
            g = prev.get(gid) or Game(self.id, gid, title, added_at=time.time())
            g.title = title
            g.cover = row.get("posterUrl") or row.get("squareUrl") or g.cover
            g.hero = row.get("heroUrl") or g.hero
            g.horizontal = row.get("heroUrl") or g.horizontal
            g.installed = row.get("installState") in PLAYABLE and bool(row.get("path"))
            g.install_path = row.get("path", "") if g.installed else ""
            g.version = row.get("installedVersion", "") or ""
            g.platform = "windows"
            g.os_support = ["windows"]
            g.extra["profile"] = str(profile)
            g.extra["store_id"] = row.get("storeId", "") or ""
            g.update_available = False  # Nexus updates its own games
            if g.extra["store_id"]:
                g.store_url = f"https://www.xbox.com/games/store/p/{g.extra['store_id']}"
            games[gid] = g
        return list(games.values())

    # ------------------------------------------------------------ launch
    def prepare_launch(self, game: Game, task_id: str = "") -> LaunchSpec:
        profile = Path(game.extra.get("profile") or (self.profiles() or [data_home() / "nexus/profile"])[0])
        wrapper = profile / "shortcuts/launch-game"
        if wrapper.is_file():  # Nexus's own launch script knows where its AppImage lives
            return LaunchSpec(argv=["/bin/sh", str(wrapper), game.source_id], description="Xodus Nexus")
        exe = self.launcher()
        if not exe:
            raise NotSupported("Xodus Nexus wasn't found. Install it, or open it once so it can make its launch script.")
        return LaunchSpec(argv=[exe, "--profile", str(profile), "--launch-game", game.source_id],
                          description="Xodus Nexus")

    def process_hints(self, game: Game) -> dict:
        return {"paths": [game.install_path] if game.install_path else []}

    def store_url(self, game: Game) -> str:
        return game.store_url or "https://www.xbox.com/games/store"
