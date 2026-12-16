"""Built-in Epic Games sign-in, so no Legendary or Heroic is needed to see your Epic library.

The account and game metadata are kept in Legendary's file layout (``user.json`` and ``metadata/``), so the
library reader works on it unchanged and a Legendary installed later can use the same sign-in through
``LEGENDARY_CONFIG_PATH``.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

from nebula import paths

log = logging.getLogger(__name__)

# the public client of Epic's launcher, the same one Legendary and Heroic sign in with
CLIENT_ID = "34a02cf8f4414e29b15921876da36f9a"
CLIENT_SECRET = "daafbccc737745039dffe53d94fc76cf"
REDIRECT_URL = f"https://www.epicgames.com/id/api/redirect?clientId={CLIENT_ID}&responseType=code"
LOGIN_URL = "https://www.epicgames.com/id/login?redirectUrl=" + quote(REDIRECT_URL, safe="")
OAUTH = "https://account-public-service-prod03.ol.epicgames.com/account/api/oauth"
ASSETS = "https://launcher-public-service-prod06.ol.epicgames.com/launcher/api/public/assets/Windows"
CATALOG = "https://catalog-public-service-prod06.ol.epicgames.com/catalog/api/shared/namespace"
CODE = re.compile(r'"authorizationCode"\s*:\s*"([0-9a-fA-F]{32})"|\b([0-9a-fA-F]{32})\b')


class EpicAuthError(Exception):
    pass


def parse_code(text: str) -> str:
    """The authorization code from the redirect page's JSON, or a bare 32-character code."""
    m = CODE.search(text or "")
    if not m:
        raise EpicAuthError("No authorization code found. Paste the authorizationCode value from the page.")
    return m.group(1) or m.group(2)


class EpicAccount:
    def __init__(self, root: Path | None = None, session: requests.Session | None = None):
        self.root = root or paths.sub(paths.config_dir(), "epic")
        self.http = session or requests.Session()
        self.http.headers.setdefault("User-Agent", "SuperNova (Linux)")

    @property
    def user_file(self) -> Path:
        return self.root / "user.json"

    def user(self) -> dict:
        try:
            return json.loads(self.user_file.read_text())
        except (OSError, ValueError):
            return {}

    def signed_in(self) -> bool:
        return bool(self.user().get("refresh_token"))

    # -------------------------------------------------------------- tokens
    def _token(self, **data) -> dict:
        try:
            r = self.http.post(f"{OAUTH}/token", data={"token_type": "eg1", **data},
                               auth=(CLIENT_ID, CLIENT_SECRET), timeout=20)
        except requests.RequestException as exc:
            raise EpicAuthError(f"Couldn't reach Epic: {exc}") from exc
        if r.status_code != 200:
            try:
                msg = r.json().get("errorMessage") or r.text
            except ValueError:
                msg = r.text
            raise EpicAuthError(msg[:200] or f"HTTP {r.status_code}")
        user = r.json()
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.user_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(user, indent=2))
        tmp.chmod(0o600)
        tmp.replace(self.user_file)
        return user

    def login(self, text: str) -> dict:
        return self._token(grant_type="authorization_code", code=parse_code(text))

    def access_token(self) -> str:
        user = self.user()
        if not user.get("refresh_token"):
            raise EpicAuthError("Not signed in to Epic")
        if _expires(user.get("expires_at")) - time.time() > 600:
            return user["access_token"]
        return self._token(grant_type="refresh_token", refresh_token=user["refresh_token"])["access_token"]

    def logout(self) -> None:
        user = self.user()
        if user.get("access_token"):
            try:
                self.http.delete(f"{OAUTH}/sessions/kill/{user['access_token']}",
                                 headers={"Authorization": f"bearer {user['access_token']}"}, timeout=10)
            except requests.RequestException:
                pass
        self.user_file.unlink(missing_ok=True)

    # ------------------------------------------------------------- library
    def sync_library(self) -> int:
        """Write a Legendary-style metadata file for every owned game; returns how many were written."""
        token = self.access_token()
        auth = {"Authorization": f"bearer {token}"}
        r = self.http.get(ASSETS, params={"label": "Live"}, headers=auth, timeout=30)
        r.raise_for_status()
        meta_dir = self.root / "metadata"
        meta_dir.mkdir(parents=True, exist_ok=True)
        written = 0
        for asset in r.json():
            app, ns, item = asset.get("appName"), asset.get("namespace"), asset.get("catalogItemId")
            if not app or not ns or not item or ns == "ue":  # "ue" is Unreal Engine marketplace content
                continue
            target = meta_dir / f"{app}.json"
            build = asset.get("buildVersion", "")
            try:
                old = json.loads(target.read_text())
                if old.get("asset_infos", {}).get("Windows", {}).get("build_version") == build:
                    continue  # unchanged since the last sync
            except (OSError, ValueError):
                pass
            try:
                c = self.http.get(f"{CATALOG}/{ns}/bulk/items", headers=auth, timeout=30, params={
                    "id": item, "includeDLCDetails": "true", "includeMainGameDetails": "true",
                    "country": "US", "locale": "en"})
                c.raise_for_status()
                meta = c.json().get(item) or {}
            except (requests.RequestException, ValueError) as exc:
                log.warning("Epic catalog lookup for %s failed: %s", app, exc)
                continue
            target.write_text(json.dumps({
                "app_name": app,
                "app_title": meta.get("title") or app,
                "asset_infos": {"Windows": {
                    "app_name": app, "asset_id": asset.get("assetId", ""), "build_version": build,
                    "catalog_item_id": item, "label_name": asset.get("labelName", ""), "namespace": ns,
                    "metadata": asset.get("metadata") or {}}},
                "base_urls": [],
                "metadata": meta,
            }, indent=2))
            written += 1
        return written


def _expires(value) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
