"""onepassword-connect: 1Password Connect as a headless browser-vault login source.

The backend is driven against a loopback stand-in for the Connect REST API:

1. It lists only LOGIN items of the configured vaults; a vault selector that names nothing, or more
   than one vault, fails closed.
2. A fill or code read is only for an item that the profile's scoped listing returned and that is
   still saved for the websites it was listed with, and reads the login's own password field;
   refused handles cause no item request at all.
3. The bearer token never goes through a proxy or to a redirect target and never appears in an error.

Without a Hermes checkout the Hermes modules the backend imports are small stand-ins. Set
``HERMES_AGENT_SOURCE`` to a Hermes checkout to run the same tests against the real ones.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import importlib
import importlib.util
import json
import os
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "onepassword-connect"
CONTRACT = ROOT / "contracts" / "plugins.json"

TOKEN = "connect-token-for-tests-only"
OWN = "ownvaultid00000000000000aa"
ADMIN = "adminvaultid0000000000000b"
LOGIN = "loginitemid000000000000001"
SECOND = "loginitemid000000000000002"
ADMIN_LOGIN = "adminlogin0000000000000001"
NOTE = "secureitemnote000000000001"
PASSWORD = "synthetic-connect-password"
SEED = "JBSWY3DPEHPK3PXP"
WEBSITES = [{"href": "https://example.com/login", "primary": True}, {"href": "www.example.com/sso"}]
_PROXY_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NO_PROXY", "no_proxy")
_CONFIG: dict = {}

# (website saved on the login, address of the open page, may it be filled there). Hermes fills only when
# the page's normalized origin is one of the login's ``allowed_origins``, compared as plain text.
ADDRESSES = (
    ("https://example.com/login", "https://example.com/other?next=/#top", True),
    ("https://example.com", "https://example.com:443/", True),
    ("https://EXAMPLE.com", "https://example.com/", True),
    ("example.com/login", "https://example.com/", True),
    ("example.com:8443", "https://example.com:8443/", True),
    ("http://127.0.0.1:8080/x", "http://127.0.0.1:8080/", True),
    # look-alikes and neighbours
    ("https://example.com", "https://examp1e.com/", False),
    ("https://example.com", "https://ex\u0430mple.com/", False),  # Cyrillic a
    ("https://example.com", "https://xn--exmple-4nf.com/", False),
    ("https://example.com", "https://example.com.evil.test/", False),
    ("https://example.com", "https://evil.test/https://example.com/", False),
    ("https://example.com", "https://evil.test/?u=https://example.com", False),
    ("https://example.com", "https://example.com@evil.test/", False),
    ("https://example.com", "https://notexample.com/", False),
    ("https://example.com", "https://login.example.com/", False),
    ("https://login.example.com", "https://example.com/", False),
    ("https://example.com", "https://example.co/", False),
    ("https://example.com", "https://example.com./", False),
    ("https://example.com", "http://example.com/", False),
    ("http://example.com", "https://example.com/", False),
    ("https://example.com", "https://example.com:8443/", False),
    ("example.com", "http://example.com/", False),
    # saved values that are not a website bind nothing
    ("localhost:8080", "http://localhost:8080/", False),
    ("mailto:jane@example.com", "https://example.com/", False),
    ("jane@example.com", "https://example.com/", False),
    ("*.example.com", "https://login.example.com/", False),
    ("https://", "https://example.com/", False),
    ("https://example.com:port", "https://example.com/", False),
    ("androidapp://com.example", "https://com.example/", False),
)
# Hermes names outside its published plugin API that the plugin may import, and nothing more.
UNPUBLISHED = {"normalize_origin", "normalize_otp_secret", "totp_now"}


# ── Hermes stand-ins (used only without HERMES_AGENT_SOURCE) ─────────────────────────────────────

class _VaultError(ValueError):
    pass


@dataclass(frozen=True)
class _VaultItemMeta:
    id: str
    kind: str
    label: str
    created_at: str
    origin: str | None = None
    identifier: str | None = None
    identifier_type: str | None = None
    allowed_origins: tuple = ()
    has_otp: bool = False


def _normalize_origin(url: str) -> str:
    parts = urlsplit(url)
    if not parts.scheme or not parts.hostname:
        raise _VaultError("not a URL")
    port = parts.port
    default = {"http": 80, "https": 443}.get(parts.scheme)
    return f"{parts.scheme}://{parts.hostname}" + (f":{port}" if port and port != default else "")


def _normalize_otp_secret(value: str) -> str:
    if value.startswith("otpauth://"):
        value = (parse_qs(urlsplit(value).query).get("secret") or [""])[0]
    value = value.replace(" ", "").upper()
    try:
        base64.b32decode(value + "=" * (-len(value) % 8))
    except (ValueError, TypeError):
        raise _VaultError("not a TOTP seed") from None
    return value


def _totp_now(seed: str) -> str:
    key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


class _LoginBackend:
    needs_unlock = False

    def fill_context(self):
        from contextlib import nullcontext
        return nullcontext()


def _stub_modules() -> dict[str, types.ModuleType]:
    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    return {
        "agent": module("agent", __path__=[]),
        "agent.secret_scope": module("agent.secret_scope", get_secret=lambda name, default=None: os.environ.get(name, default)),
        "agent.vault_backends": module("agent.vault_backends", __path__=[]),
        "agent.vault_backends.base": module("agent.vault_backends.base", LoginBackend=_LoginBackend),
        "agent.vault_store": module("agent.vault_store", VaultError=_VaultError, VaultItemMeta=_VaultItemMeta,
                                    normalize_origin=_normalize_origin, normalize_otp_secret=_normalize_otp_secret,
                                    totp_now=_totp_now),
        "hermes_constants": module("hermes_constants", hermes_home_key=lambda: os.environ.get("HERMES_HOME", "")),
        "hermes_cli": module("hermes_cli", __path__=[]),
        "hermes_cli.config": module("hermes_cli.config", load_config_readonly=lambda: _CONFIG),
    }


def _real_core() -> str:
    return os.environ.get("HERMES_AGENT_SOURCE", "")


def _load_plugin():
    name = "onepassword_connect_under_test"
    for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
        del sys.modules[key]
    spec = importlib.util.spec_from_file_location(name, PLUGIN / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _connect_state():
    """A Connect deployment with an own vault and an admin vault that both hold logins."""
    return {
        "vaults": [{"id": OWN, "name": "agent-own"}, {"id": ADMIN, "name": "agent-admin"}],
        "summaries": {
            OWN: [
                {"id": LOGIN, "title": "Example", "category": "LOGIN", "vault": {"id": OWN},
                 "additionalInformation": "jane", "createdAt": "2026-11-18T00:00:00Z", "urls": WEBSITES},
                {"id": SECOND, "title": "No website", "category": "LOGIN", "vault": {"id": OWN}},
                {"id": NOTE, "title": "Note", "category": "SECURE_NOTE", "vault": {"id": OWN},
                 "urls": [{"href": "https://example.com"}]},
            ],
            ADMIN: [{"id": ADMIN_LOGIN, "title": "Admin console", "category": "LOGIN", "vault": {"id": ADMIN},
                     "urls": [{"href": "https://admin.example.com"}]}],
        },
        "items": {
            (OWN, LOGIN): {"id": LOGIN, "category": "LOGIN", "vault": {"id": OWN}, "urls": WEBSITES, "fields": [
                {"id": "notesPlain", "purpose": "NOTES", "type": "STRING", "value": "not the password"},
                {"id": "custom", "label": "password", "type": "CONCEALED", "value": "decoy-custom-field"},
                {"id": "password", "purpose": "PASSWORD", "type": "CONCEALED", "value": PASSWORD},
                {"id": "otp-broken", "type": "OTP", "value": "not base32!"},
                {"id": "otp", "type": "OTP", "value": f"otpauth://totp/Example:jane?secret={SEED}&issuer=Example"},
            ]},
            (ADMIN, ADMIN_LOGIN): {"id": ADMIN_LOGIN, "category": "LOGIN", "vault": {"id": ADMIN},
                                   "urls": [{"href": "https://admin.example.com"}], "fields": [
                {"id": "password", "purpose": "PASSWORD", "type": "CONCEALED", "value": "admin-secret"}]},
        },
        "log": [],       # (path, sent the right bearer token)
        "override": {},  # path -> (status, headers, body)
    }


def _serve(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state["log"].append((self.path, self.headers.get("Authorization") == f"Bearer {TOKEN}"))
            if self.path in state["override"]:
                status, headers, body = state["override"][self.path]
                return self._send(status, body, headers)
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                return self._send(401, {"status": 401, "message": "Invalid token signature"})
            parts = self.path.strip("/").split("/")
            if parts == ["v1", "vaults"]:
                return self._send(200, state["vaults"])
            if len(parts) == 4 and parts[:2] == ["v1", "vaults"] and parts[3] == "items":
                return self._send(200, state["summaries"].get(parts[2], []))
            if len(parts) == 5 and parts[:2] == ["v1", "vaults"] and parts[3] == "items":
                item = state["items"].get((parts[2], parts[4]))
                return self._send(200, item) if item else self._send(404, {"status": 404, "message": "item not found"})
            return self._send(404, {"status": 404, "message": "not found"})

        def _send(self, status, body, headers=None):
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            try:
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _url(server):
    return f"http://127.0.0.1:{server.server_address[1]}"


class OnePasswordConnectPluginTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        env = {name: "" for name in _PROXY_ENV}
        env["HERMES_MANAGED_DIR"] = self.home.name  # never this machine's own managed settings
        if _real_core():
            if _real_core() not in sys.path:
                sys.path.insert(0, _real_core())
            self._write_config({})
        else:
            patcher = mock.patch.dict(sys.modules, _stub_modules())
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = _connect_state()
        self.server = _serve(self.state)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        env.update(HERMES_HOME=self.home.name, OP_CONNECT_HOST=_url(self.server), OP_CONNECT_TOKEN=TOKEN)
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in _PROXY_ENV:
            os.environ.pop(name, None)
        self.plugin = _load_plugin()

    def _write_config(self, section):
        _CONFIG.clear()
        _CONFIG["vault"] = {"op_connect": dict(section)}
        if _real_core():
            Path(self.home.name, "config.yaml").write_text(json.dumps(_CONFIG), encoding="utf-8")

    def backend(self, **section):
        self._write_config(section)
        from onepassword_connect_under_test.backend import OnePasswordConnectBackend
        return OnePasswordConnectBackend()

    def item_reads(self):
        return [path for path, _ in self.state["log"] if path.count("/") == 5]

    def test_registers_one_headless_backend_in_its_own_namespace(self):
        registered = []
        self.plugin.register(types.SimpleNamespace(register_login_backend=registered.append))
        (backend,) = registered
        self.assertEqual((backend.name, backend.prefix, backend.needs_unlock), ("op_connect", "op_connect:", False))
        self.assertTrue(backend.is_unlocked() if hasattr(backend, "is_unlocked") else True)

    def test_lists_only_scoped_login_items_with_their_websites(self):
        metas = {m.id: m for m in self.backend(vaults=["agent-own"]).list_items()}
        self.assertEqual(set(metas), {f"op_connect:{LOGIN}"})  # no admin login, no note, no websiteless login
        meta = metas[f"op_connect:{LOGIN}"]
        self.assertEqual((meta.identifier, meta.identifier_type), ("jane", "username"))
        self.assertEqual(list(meta.allowed_origins), ["https://example.com", "https://www.example.com"])
        self.assertNotIn(f"/v1/vaults/{ADMIN}/items", [path for path, _ in self.state["log"]])
        self.assertEqual(self.item_reads(), [])  # listing reads summaries only, never a secret
        self.assertEqual({m.id for m in self.backend(vaults=[OWN]).list_items()}, {f"op_connect:{LOGIN}"})
        self.assertEqual({m.id for m in self.backend().list_items()},
                         {f"op_connect:{LOGIN}", f"op_connect:{ADMIN_LOGIN}"})

    def test_vault_selector_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "not visible to this Connect token"):
            self.backend(vaults=["agent-own", "agent-typo"]).list_items()
        with self.assertRaisesRegex(RuntimeError, "list of vault names"):
            self.backend(vaults="agent-own").list_items()
        self.state["vaults"].append({"id": "thirdvaultid000000000000cc", "name": "agent-own"})
        with self.assertRaisesRegex(RuntimeError, "names more than one vault"):
            self.backend(vaults=["agent-own"]).list_items()
        self.assertEqual([path for path, _ in self.state["log"]], ["/v1/vaults"] * 2)

    def test_summary_from_another_vault_is_not_adopted(self):
        self.state["summaries"][OWN].append(dict(self.state["summaries"][ADMIN][0]))
        self.assertEqual({m.id for m in self.backend(vaults=["agent-own"]).list_items()}, {f"op_connect:{LOGIN}"})

    def test_fill_reads_the_login_password_field_of_a_listed_item_only(self):
        backend = self.backend(vaults=["agent-own"])
        self.assertEqual(backend.resolve_password(f"op_connect:{LOGIN}"), PASSWORD)
        stamp = sys.modules["agent.vault_store"]
        self.assertEqual(backend.resolve_otp(f"op_connect:{LOGIN}"), stamp.totp_now(stamp.normalize_otp_secret(SEED)))
        self.state["log"].clear()
        for handle in (f"op_connect:{ADMIN_LOGIN}", f"op_connect:{NOTE}", f"op_connect:{SECOND}",
                       "op_connect:../../v1/vaults", "op_connect:ghost", f"op:{LOGIN}"):
            with self.assertRaisesRegex(RuntimeError, "not found"):
                self.backend(vaults=["agent-own"]).resolve_password(handle)
            self.assertIsNone(self.backend(vaults=["agent-own"]).resolve_otp(handle))
        self.assertEqual(self.item_reads(), [])  # every refusal happened before an item request

    def test_a_login_is_bound_to_its_own_site_and_to_no_look_alike(self):
        normalize_origin = importlib.import_module("agent.vault_store").normalize_origin
        summary = self.state["summaries"][OWN][0]
        for saved, page, fillable in ADDRESSES:
            with self.subTest(saved=saved, page=page):
                summary["urls"] = [{"href": saved}]
                bound = [o for m in self.backend(vaults=["agent-own"]).list_items() for o in m.allowed_origins]
                self.assertEqual(normalize_origin(page) in bound, fillable)

    def test_an_unreadable_code_field_never_hides_a_later_one(self):
        vault_store = importlib.import_module("agent.vault_store")
        item = self.state["items"][(OWN, LOGIN)]

        def code(*fields):
            item["fields"] = list(fields)
            return self.backend(vaults=["agent-own"]).resolve_otp(f"op_connect:{LOGIN}")

        # The last one makes the URL parser raise a plain ValueError, not Hermes' vault error type.
        for value in ("not base32!", "otpauth://hotp/x?secret=1", "otpauth://[broken"):
            with self.subTest(value=value):
                broken = {"id": "broken", "type": "OTP", "value": value}
                before = vault_store.totp_now(SEED)
                got = code(broken, {"id": "otp", "type": "OTP", "value": SEED})
                self.assertIn(got, (before, vault_store.totp_now(SEED)))
                self.assertEqual(code({**broken, "totp": "123456"}), "123456")
                self.assertIsNone(code(broken))

    def test_only_the_three_security_helpers_come_from_outside_the_plugin_api(self):
        nodes = [n for path in PLUGIN.glob("*.py") for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))]
        names = {alias.name for n in nodes if isinstance(n, ast.ImportFrom) and n.module == "agent.vault_store"
                 for alias in n.names}
        self.assertEqual(names, UNPUBLISHED | {"VaultItemMeta"})

    def test_item_changed_since_listing_is_refused(self):
        backend = self.backend(vaults=["agent-own"])
        backend.list_items()
        item = self.state["items"][(OWN, LOGIN)]
        item["urls"] = [{"href": "https://elsewhere.example.net"}]
        with self.assertRaisesRegex(RuntimeError, "changed since it was listed"):
            backend.resolve_password(f"op_connect:{LOGIN}")
        item["urls"], item["category"] = WEBSITES, "PASSWORD"
        with self.assertRaisesRegex(RuntimeError, "no longer a login"):
            backend.resolve_password(f"op_connect:{LOGIN}")
        self.assertIsNone(backend.resolve_otp(f"op_connect:{LOGIN}"))

    def test_listing_is_kept_per_profile_home(self):
        backend = self.backend(vaults=["agent-own"])
        backend.list_items()
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        with mock.patch.dict(os.environ, {"HERMES_HOME": other.name, "OP_CONNECT_HOST": "", "OP_CONNECT_TOKEN": ""}):
            if _real_core():
                Path(other.name, "config.yaml").write_text(json.dumps(_CONFIG), encoding="utf-8")
            self.state["log"].clear()
            with self.assertRaises((RuntimeError, ValueError)):
                backend.resolve_password(f"op_connect:{LOGIN}")  # another home never inherits this listing
            self.assertEqual(self.item_reads(), [])

    def test_missing_or_bad_connect_settings_fail_without_the_token(self):
        backend = self.backend()
        for host, token, message in (("", TOKEN, "needs both"), (_url(self.server), "", "needs both"),
                                     ("ftp://connect", TOKEN, "http\\(s\\) URL"),
                                     (f"http://user:pw@127.0.0.1:{self.server.server_address[1]}", TOKEN, "credentials")):
            with mock.patch.dict(os.environ, {"OP_CONNECT_HOST": host, "OP_CONNECT_TOKEN": token}):
                with self.assertRaisesRegex(ValueError, message) as caught:
                    backend.list_items()
                self.assertNotIn(TOKEN, str(caught.exception))

    def test_token_never_follows_a_redirect_or_a_proxy_and_never_reaches_an_error(self):
        bystander = _connect_state()
        other = _serve(bystander)
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        self.state["override"]["/v1/vaults"] = (302, {"Location": _url(other) + "/v1/vaults"}, {})
        with mock.patch.dict(os.environ, {"HTTP_PROXY": _url(other), "http_proxy": _url(other)}):
            with self.assertRaisesRegex(RuntimeError, "redirect") as caught:
                self.backend().list_items()
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertEqual(bystander["log"], [])
        self.state["override"]["/v1/vaults"] = (401, {}, {"status": 401, "message": TOKEN})
        with self.assertRaisesRegex(RuntimeError, "rejected the token") as caught:
            self.backend().list_items()
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_public_contract_lists_the_plugin_off_by_default(self):
        components = {c["id"]: c for c in json.loads(CONTRACT.read_text(encoding="utf-8"))["components"]}
        self.assertFalse(components["onepassword-connect"]["default_enabled"])
        manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: onepassword-connect", manifest)


if __name__ == "__main__":
    unittest.main()
