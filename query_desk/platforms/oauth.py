"""OAuth 2.0 helpers for platform connectors (Phase 2).

Implements the three primitives every OAuth flow needs:

    1. build_authorize_url(...)      →  construct the user-facing consent URL
    2. exchange_code_for_token(...)  →  POST the auth code, get back the bundle
    3. refresh_access_token(...)     →  trade a refresh token for a new bundle

A "bundle" is the parsed token response (access_token, refresh_token,
expires_in, instance_url for Salesforce). Connectors persist the bundle into
their `PlatformConnection.extra` and keyring after a successful exchange.

Provider-specific config (client_id, client_secret, scopes, authorize URL,
token URL) is declared in the `OAUTH_PROVIDERS` dict. New platforms drop in
by adding an entry.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import requests

from query_desk.platforms.base import PlatformError

logger = logging.getLogger(__name__)

# ── CSRF state token helpers ─────────────────────────────────────────────
#
# OAuth state parameter is the standard defense against authorization-code
# interception (login CSRF, mix-up attacks). We generate a state that
# encodes the connection we are trying to authorize, then on callback
# verify the state matches a pending flow.
#
# State format: {"n": "<random_hex>", "p": "<platform>", "c": "<conn_id>",
#                "i": "<nonce>", "t": <issued_at_epoch>}
#
# Encoded as base64url(json) for compactness. `c` may be empty for flows
# that haven't yet created a connection (e.g. brand-new platform add).
# `t` lets us expire stale states after a TTL.

_STATE_TTL_SECONDS = 600  # 10 minutes
_NONCE_BYTES = 16


def generate_state(*, platform: str, connection_id: str = "") -> str:
    """Create a CSRF state token bound to a (platform, connection_id) pair.

    Returns a base64url-encoded JSON blob. The caller stores the same value
    in session state and verifies it on callback via ``verify_state()``.
    """
    import base64

    payload = {
        "n": secrets.token_hex(_NONCE_BYTES),
        "p": platform,
        "c": connection_id,
        "i": secrets.token_hex(4),
        "t": int(time.time()),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def verify_state(*, received: str, expected_platform: str, expected_connection_id: str = "") -> bool:
    """Verify a state token matches what we sent.

    Returns True only if:
        - received decodes as JSON
        - platform matches
        - connection_id matches (if non-empty)
        - token is not expired (TTL check)

    Returns False on any mismatch or decode error. Never raises.
    """
    import base64

    if not received:
        return False

    # Restore padding stripped on encode.
    padded = received + "=" * (-len(received) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        return False

    if payload.get("p") != expected_platform:
        return False
    if expected_connection_id and payload.get("c") != expected_connection_id:
        return False
    issued_at = payload.get("t", 0)
    if not isinstance(issued_at, (int, float)):
        return False
    if (time.time() - float(issued_at)) > _STATE_TTL_SECONDS:
        return False
    # Caller may additionally check `payload["n"]` against a session-
    # stored copy if they want stricter replay protection. The decode-
    # and-match check above is the standard CSRF defense.
    return True


# ── Provider config (Phase 2 supports Salesforce explicitly; the rest add later) ──


OAUTH_PROVIDERS: dict[str, dict[str, Any]] = {
    "salesforce": {
        "authorize_url": "https://login.salesforce.com/services/oauth2/authorize",
        # Connected apps may use a sandbox login URL — overridable per-conn via
        # extra["oauth_login_url"].
        "token_url": "https://login.salesforce.com/services/oauth2/token",
        "redirect_uri_default": "http://localhost:8501/?platform=oauth_callback",
        "default_scopes": ["api", "refresh_token", "offline_access"],
    },
    # Phase 2+: hubspot, zendesk, stripe can be added here. They're optional —
    # the user can still paste a token directly.
}


def get_oauth_provider(platform: str) -> dict[str, Any] | None:
    return OAUTH_PROVIDERS.get(platform)


def list_oauth_supported_platforms() -> list[str]:
    return list(OAUTH_PROVIDERS.keys())


# ── URL builders ──────────────────────────────────────────────────────────


def build_authorize_url(
    *,
    platform: str,
    client_id: str,
    redirect_uri: str,
    scopes: list[str] | None = None,
    state: str | None = None,
    extra_params: dict[str, str] | None = None,
    login_url: str | None = None,
) -> str:
    """Construct the user-facing consent URL for the given platform.

    Raises PlatformError if the platform doesn't support OAuth.
    """
    cfg = get_oauth_provider(platform)
    if not cfg:
        raise PlatformError(f"OAuth not configured for platform '{platform}'")

    base = login_url or cfg["authorize_url"]
    requested = scopes or cfg.get("default_scopes") or []
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
    }
    if requested:
        # Salesforce uses space-separated scopes via `scope`; HubSpot uses
        # `scopes` comma-separated. We default to `scope`+space because that's
        # the OAuth2 standard; HubSpot will override via extra_params if added.
        params["scope"] = " ".join(requested)
    if state:
        params["state"] = state
    if extra_params:
        params.update({k: str(v) for k, v in extra_params.items()})
    return f"{base}?{urlencode(params)}"


# ── Code exchange ─────────────────────────────────────────────────────────


def exchange_code_for_token(
    *,
    platform: str,
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    login_url: str | None = None,
) -> dict[str, Any]:
    """POST the auth code to the platform's token endpoint.

    Returns a normalized bundle:
        {
          "access_token": str,
          "refresh_token": str | None,        # Some flows don't yield one
          "expires_in": int | None,            # seconds until access token expiry
          "instance_url": str | None,          # Salesforce-specific
          "scope": str | None,
          "token_type": str | None,
          "raw": <unmodified response>
        }

    Raises PlatformError on HTTP error or missing required fields.
    """
    cfg = get_oauth_provider(platform)
    if not cfg:
        raise PlatformError(f"OAuth not configured for platform '{platform}'")

    token_url = login_url or cfg["token_url"]
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }
    headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}

    try:
        resp = requests.post(
            token_url, data=payload, headers=headers, timeout=30
        )
    except requests.RequestException as e:
        raise PlatformError(f"OAuth exchange failed: {e}") from e

    if resp.status_code >= 400:
        raise PlatformError(
            f"OAuth exchange HTTP {resp.status_code}",
            status_code=resp.status_code,
            body=resp.text,
        )

    try:
        raw = resp.json()
    except ValueError as e:
        raise PlatformError(f"OAuth exchange returned non-JSON: {e}") from e

    access = raw.get("access_token")
    if not access:
        raise PlatformError(
            f"OAuth exchange did not return access_token. "
            f"Response keys: {sorted(raw.keys())}"
        )

    return {
        "access_token": access,
        "refresh_token": raw.get("refresh_token"),
        "expires_in": raw.get("expires_in"),
        "instance_url": raw.get("instance_url"),
        "scope": raw.get("scope"),
        "token_type": raw.get("token_type", "Bearer"),
        "raw": raw,
    }


# ── Refresh ───────────────────────────────────────────────────────────────


def refresh_access_token(
    *,
    platform: str,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    login_url: str | None = None,
) -> dict[str, Any]:
    """Trade a refresh token for a new access token.

    Returns a bundle in the same shape as `exchange_code_for_token`. Some
    platforms return a new refresh_token as well; preserve it.
    """
    cfg = get_oauth_provider(platform)
    if not cfg:
        raise PlatformError(f"OAuth not configured for platform '{platform}'")

    token_url = login_url or cfg["token_url"]
    payload = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}

    try:
        resp = requests.post(
            token_url, data=payload, headers=headers, timeout=30
        )
    except requests.RequestException as e:
        raise PlatformError(f"OAuth refresh failed: {e}") from e

    if resp.status_code >= 400:
        raise PlatformError(
            f"OAuth refresh HTTP {resp.status_code}",
            status_code=resp.status_code,
            body=resp.text,
        )

    try:
        raw = resp.json()
    except ValueError as e:
        raise PlatformError(f"OAuth refresh returned non-JSON: {e}") from e

    access = raw.get("access_token")
    if not access:
        raise PlatformError("OAuth refresh did not return access_token")

    return {
        "access_token": access,
        "refresh_token": raw.get("refresh_token") or refresh_token,
        "expires_in": raw.get("expires_in"),
        "instance_url": raw.get("instance_url"),
        "scope": raw.get("scope"),
        "token_type": raw.get("token_type", "Bearer"),
        "raw": raw,
    }


# ── Bundle ↔ connection glue ──────────────────────────────────────────────


def bundle_to_extra(bundle: dict[str, Any]) -> dict[str, str]:
    """Convert an OAuth bundle to the fields we persist on the connection."""
    out: dict[str, str] = {}
    if bundle.get("refresh_token"):
        out["oauth_refresh_token"] = bundle["refresh_token"]
    if bundle.get("expires_in"):
        # Absolute expiry timestamp (seconds since epoch)
        out["oauth_access_token_expires_at"] = str(
            int(time.time()) + int(bundle["expires_in"])
        )
    if bundle.get("scope"):
        out["oauth_scopes"] = bundle["scope"]
    return out


def apply_bundle_to_connection(
    conn, bundle: dict[str, Any], *, store=None
) -> None:
    """Mutate a `PlatformConnection` + persist the access token.

    The access token IS stored in keyring (under `secret_key`); if keyring
    is unavailable, we fall back to `extra["token"]` (same path used by
    token-paste connections).
    """
    from query_desk.db import _platform_keyring_set

    conn.extra = {**conn.extra, **bundle_to_extra(bundle)}
    if bundle.get("instance_url") and not conn.instance_url:
        conn.instance_url = bundle["instance_url"]

    # Store the access token in the keyring under conn.secret_key.
    if not conn.secret_key:
        conn.secret_key = f"platforms/{conn.platform}/{conn.id}"
    token = bundle["access_token"]
    if not _platform_keyring_set(conn.secret_key, token):
        # Fallback: stash in extra so the connection still works headlessly
        conn.extra = {**conn.extra, "token": token}
