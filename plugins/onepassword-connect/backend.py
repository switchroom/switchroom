"""1Password Connect Login items as a browser-vault login backend.

Registered through Hermes' plugin login-backend seam (``ctx.register_login_backend``), so Hermes
wraps it in its own guard: handles are ``op_connect:<item id>``, the backend is handed one handle at
a time and nothing else, and any exception it raises reaches the agent as fixed text.

A Connect server (``OP_CONNECT_HOST`` + ``OP_CONNECT_TOKEN`` in the profile's secrets) is a headless
identity: there is no master password and no unlock prompt. ``op item list`` refuses to run against
Connect, so the Connect REST API is read directly (``connect_client.py``, GET only).

``vault.op_connect.vaults`` (names or ids) limits the logins to those vaults; empty means every vault
the token can see. A fill or code read is only ever for an item the current, scoped listing of the
same profile returned, and the item must still be a login saved for every website it was listed with.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Optional

from agent.secret_scope import get_secret
from agent.vault_backends.base import LoginBackend
# Not on Hermes' published plugin API, kept on purpose: normalize_origin, normalize_otp_secret and
# totp_now. Hermes compares a page's address with ours as plain text after its own normalize_origin,
# so a private copy that drifts changes which sites match; a drifted code helper gives wrong codes.
from agent.vault_store import VaultItemMeta, normalize_origin, normalize_otp_secret, totp_now
from hermes_constants import hermes_home_key

from .connect_client import ConnectClient

logger = logging.getLogger(__name__)

NAME = "op_connect"
_TIMEOUT = 30.0
_CONNECT_ENV = ("OP_CONNECT_HOST", "OP_CONNECT_TOKEN")
# A website saved without a scheme: a dotted DNS name with an alphabetic TLD, an optional port and
# path. Anything else without "://" (``localhost:8080``, ``mailto:``, ``user@host``) is not bound.
_BARE_WEBSITE = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\.?(?::\d{1,5})?(?:[/?#][^\s@]*)?", re.IGNORECASE)


@dataclass(frozen=True)
class _LoginSummary:
    """One listed login item. Metadata only."""

    item_id: str
    vault_id: str
    title: str
    hrefs: tuple
    username: str
    created_at: str


def _settings() -> dict[str, Any]:
    """This profile's ``vault.op_connect`` section, read at call time (one process may serve several)."""
    from hermes_cli.config import load_config_readonly
    vault = load_config_readonly().get("vault") or {}
    section = vault.get(NAME) if isinstance(vault, dict) else None
    return section if isinstance(section, dict) else {}


def _client() -> ConnectClient:
    """The profile's Connect client. ``ValueError`` names a configuration problem, never the token."""
    return ConnectClient.parse(get_secret("OP_CONNECT_HOST", "") or "", get_secret("OP_CONNECT_TOKEN", "") or "",
                               timeout=_TIMEOUT)


class OnePasswordConnectBackend(LoginBackend):
    name = NAME
    display_name = "1Password Connect"  # Hermes shows its own "<name> (plugin)" label instead
    prefix = f"{NAME}:"
    needs_unlock = False  # Connect is a headless identity: there is no session to unlock

    def __init__(self) -> None:
        # Per profile home: item id -> (vault id, web origins the listing bound it to).
        self._listed: dict[str, dict[str, tuple[str, tuple]]] = {}
        self._lock = threading.Lock()

    # ── backend contract ────────────────────────────────────────────────────

    def list_items(self) -> list[VaultItemMeta]:
        try:
            summaries = self._summaries()
        except Exception as exc:  # health: allow BLE001 -- logged for the operator; Hermes shows fixed text
            logger.warning("1Password Connect login listing failed: %s", exc)
            raise
        out: list[VaultItemMeta] = []
        listed: dict[str, tuple[str, tuple]] = {}
        for s in summaries:
            origins = _all_origins(list(s.hrefs))
            if not s.item_id or not origins:
                continue
            bound = _web_origins(origins)
            listed[s.item_id] = (s.vault_id, bound)
            out.append(VaultItemMeta(
                id=f"{self.prefix}{s.item_id}", kind="login", label=s.title or origins[0],
                origin=origins[0], created_at=s.created_at,
                identifier_type="username" if s.username else None, identifier=s.username or None,
                allowed_origins=bound))
        with self._lock:
            self._listed[hermes_home_key()] = listed
        return out

    def get_meta(self, handle: str) -> Optional[VaultItemMeta]:
        return next((m for m in self.list_items() if m.id == handle), None)

    def resolve_password(self, handle: str) -> str:
        """The login's own password: the ``PASSWORD``-purpose field, never another concealed field."""
        for f in self._login(*self._listed_item(handle)).get("fields") or []:
            if isinstance(f, dict) and f.get("purpose") == "PASSWORD" and isinstance(f.get("value"), str) and f["value"]:
                return f["value"]
        raise RuntimeError("1Password login has no saved password")

    def resolve_otp(self, handle: str) -> Optional[str]:
        """Current code from the first usable one-time-password field; None (the user is asked) when
        there is none or anything refused. A field whose seed cannot be read never hides a later
        usable one; Connect's own computed ``totp`` is that field's fallback."""
        try:
            item = self._login(*self._listed_item(handle))
        except (RuntimeError, OSError, ValueError):
            return None
        for f in item.get("fields") or []:
            if not isinstance(f, dict) or f.get("type") != "OTP":
                continue
            try:
                seed = normalize_otp_secret(str(f.get("value") or ""))
            except Exception:  # noqa: BLE001 - an unreadable seed only means "try the next one"
                seed = ""
            if seed:
                return totp_now(seed)
            code = str(f.get("totp") or "")
            if code.isdigit() and 6 <= len(code) <= 8:
                return code
        return None

    # ── internals ───────────────────────────────────────────────────────────

    def _summaries(self) -> list[_LoginSummary]:
        selector = _parse_vault_selector(_settings().get("vaults"))
        if selector is None:
            raise RuntimeError(f"vault.{NAME}.vaults must be a list of vault names or ids")
        client = _client()
        out: list[_LoginSummary] = []
        for vault_id in _selected_vault_ids(client.vaults(), selector):
            for item in client.items(vault_id):
                listed_in = item.get("vault")
                if item.get("category") != "LOGIN" or (isinstance(listed_in, dict) and listed_in.get("id") != vault_id):
                    continue
                out.append(_summary(item, vault_id))
        return out

    def _listed_item(self, handle: str) -> tuple[str, str, tuple]:
        """``(item id, vault id, bound origins)`` for a handle this profile's current scoped listing
        returned. A handle nothing listed is refused before any secret read."""
        if not isinstance(handle, str) or not handle.startswith(self.prefix):
            raise RuntimeError("1Password login not found; list logins again")
        item_id = handle[len(self.prefix):]
        with self._lock:
            known = item_id in self._listed.get(hermes_home_key(), {})
        if not known:
            self.list_items()
        with self._lock:
            vault_id, bound = self._listed.get(hermes_home_key(), {}).get(item_id, ("", ()))
        if not bound:  # never listed, or listed without a website it could be filled on
            raise RuntimeError("1Password login not found; list logins again")
        return item_id, vault_id, bound

    @staticmethod
    def _login(item_id: str, vault_id: str, bound: tuple) -> dict[str, Any]:
        """The full item, still a login, still saved for every website the fill was bound to: an item
        edited between the listing and the fill is refused rather than filled on a stale binding."""
        item = _client().item(vault_id, item_id)
        if item.get("category") != "LOGIN":
            raise RuntimeError("1Password item is no longer a login; list logins again")
        saved = _all_origins([str(u["href"]) for u in item.get("urls") or [] if isinstance(u, dict) and u.get("href")])
        if not bound or not set(bound) <= set(_web_origins(saved) if saved else ()):
            raise RuntimeError("1Password login changed since it was listed; list logins again")
        return item


def _parse_vault_selector(value: Any) -> Optional[tuple]:
    """``vault.op_connect.vaults`` as a tuple of names/ids; ``None`` when it is not a list of strings."""
    if value is None or value == []:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        return None
    return tuple(dict.fromkeys(v.strip() for v in value))


def _selected_vault_ids(vaults: list[dict[str, Any]], selector: tuple) -> list[str]:
    """Ids of the vaults to list. Each configured name/id must name exactly one vault this token can
    see: a typo or an ambiguous name fails closed instead of listing nothing, the wrong vault or, worse,
    everything."""
    visible = [(str(v.get("id") or ""), str(v.get("name") or "")) for v in vaults if v.get("id")]
    if not selector:
        return [vid for vid, _ in visible]
    chosen: list[str] = []
    for wanted in selector:
        match = [vid for vid, name in visible if wanted in (vid, name)]
        if len(match) != 1:
            problem = "is not visible to this Connect token" if not match else "names more than one vault"
            raise RuntimeError(f"1Password vault {wanted!r} (vault.{NAME}.vaults) {problem}")
        if match[0] not in chosen:
            chosen.append(match[0])
    return chosen


def _summary(item: dict[str, Any], vault_id: str) -> _LoginSummary:
    hrefs = tuple(str(u["href"]) for u in item.get("urls") or [] if isinstance(u, dict) and u.get("href"))
    return _LoginSummary(item_id=str(item.get("id") or ""), vault_id=str(vault_id or ""),
                         title=str(item.get("title") or ""), hrefs=hrefs,
                         username=str(item.get("additionalInformation") or "").strip(),
                         created_at=str(item.get("createdAt") or ""))


def _web_origins(origins: list[str]) -> tuple:
    """Fill targets are browser pages, so app URIs (``androidapp://`` etc.) never widen the fill set; an
    item whose only URI is an app URI keeps its single (unfillable-from-a-page) origin."""
    web = tuple(o for o in origins if o.startswith(("http://", "https://")))
    return web or (origins[0],)


def _website_url(value: str) -> str:
    """A saved website as a URL. 1Password keeps a website exactly as typed and opens a schemeless
    ``github.com/login`` as ``https://github.com/login``; only a plain DNS name gets that reading."""
    value = value.strip()
    if "://" in value:
        return value
    return f"https://{value}" if _BARE_WEBSITE.fullmatch(value) else ""


def _all_origins(urls: list[str]) -> list[str]:
    """Every normalized origin saved on the item, deduped, order preserved. Each website on a Login
    item is a place the user said the credential belongs, so all of them are valid fill targets."""
    out: list[str] = []
    for u in urls:
        try:
            origin = normalize_origin(_website_url(u))
        except Exception:  # health: allow BLE001 -- an unparseable website binds nothing
            continue
        if origin not in out:
            out.append(origin)
    return out
