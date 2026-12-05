"""1Password Connect as a browser-vault login source.

Registers one login backend, ``op_connect``, through Hermes' plugin login-backend seam. It lists the
Login items a 1Password Connect server serves to this profile and fills them headless: Connect needs
no master password, and ``op item list`` refuses to run against Connect, so Hermes' built-in
``onepassword`` backend cannot read it. Turn the built-in one off on a Connect-only profile
(``vault.onepassword.enabled: false``) and this one on (``vault.op_connect.enabled: true``).
"""
from __future__ import annotations

from typing import Any


def register(ctx: Any) -> None:
    from .backend import OnePasswordConnectBackend

    ctx.register_login_backend(OnePasswordConnectBackend())
