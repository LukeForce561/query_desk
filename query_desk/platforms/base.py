"""Abstract base class for platform connectors + shared HTTP / pagination / PII helpers."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, ClassVar

import pandas as pd
import requests

from query_desk.db import _platform_keyring_get
from query_desk.models import PlatformConnection

logger = logging.getLogger(__name__)


class PlatformError(RuntimeError):
    """Raised when a platform API call fails (HTTP >= 400, network error, etc.)."""

    def __init__(self, message: str, *, status_code: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = (body or "")[:500]


class PlatformConnector(ABC):
    """Base class for all platform connectors.

    Subclasses implement the platform-specific abstract methods.
    The base class provides: token retrieval, authenticated HTTP, transparent
    pagination, PII masking, and error surfacing.
    """

    platform: ClassVar[str] = ""
    default_api_version: ClassVar[str | None] = None
    # Safety ceiling to prevent runaway pagination. Each subclass may override.
    max_pagination_pages: ClassVar[int] = 100

    def __init__(self, conn: PlatformConnection):
        if not conn.platform:
            conn.platform = self.platform
        self.conn = conn

    # ── Abstract: each platform implements these ──────────────────

    @abstractmethod
    def whoami(self) -> dict:
        """Health check — return identity / org info."""

    @abstractmethod
    def list_objects(self) -> list[dict]:
        """Return object/table metadata for LLM schema context."""

    @abstractmethod
    def describe(self, object_name: str) -> dict:
        """Return field-level metadata for a single object."""

    @abstractmethod
    def query(self, expr: str, *, max_pages: int = 10) -> pd.DataFrame:
        """Execute a platform-native query with transparent pagination."""

    @abstractmethod
    def create(self, object_name: str, fields: dict) -> dict:
        """Create a single record. Returns the created record (with ID)."""

    @abstractmethod
    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        """Update a single record by ID."""

    @abstractmethod
    def delete(self, object_name: str, record_id: str) -> dict:
        """Delete a single record by ID."""

    # ── Shared helpers (provided by base class) ───────────────────

    def _token(self) -> str:
        """Resolve the access token. Order:
        1. OS keyring via self.conn.secret_key
        2. self.conn.extra.get('token') (fallback when keyring unavailable)
        """
        token = _platform_keyring_get(self.conn.secret_key) if self.conn.secret_key else None
        if token:
            return token
        extra_token = (self.conn.extra or {}).get("token")
        if extra_token:
            return extra_token
        raise PlatformError(
            f"No token stored for connection '{self.conn.name}'. "
            "Re-paste the token in the Platforms panel."
        )

    def _authorization_header(self) -> dict[str, str]:
        """Return headers with the Authorization set. Supports two modes:

        - Bearer / access_token (default): header = `Bearer <token>`
        - basic: header = `Basic base64(user:token)`. The connector class
          must implement `_basic_auth_user()` and `_basic_auth_password()`
          to provide the username and password pieces.

        Subclasses can override the entire method for fully custom auth.
        """
        kind = self.conn.auth_kind or "access_token"
        token = self._token()
        if kind == "api_key":
            return {}
        if kind == "basic":
            import base64

            user = self._basic_auth_user() or ""
            pwd = self._basic_auth_password() or ""
            encoded = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
            return {"Authorization": f"Basic {encoded}"}
        # Default: Bearer
        return {"Authorization": f"Bearer {token}"}

    def _basic_auth_user(self) -> str | None:
        """Hook for Basic auth subclasses. Returns the username component."""
        return None

    def _basic_auth_password(self) -> str | None:
        """Hook for Basic auth subclasses. Returns the password component."""
        return None

    # ── OAuth token refresh (Phase 2) ───────────────────────────────

    def _access_token_expired(self) -> bool:
        """Return True if the access token's expiry timestamp has passed.

        Reads `extra["oauth_access_token_expires_at"]` (set during bundle
        application). If absent (token-paste or no expiry persisted), assume
        the token is still good.
        """
        expires_at = (self.conn.extra or {}).get("oauth_access_token_expires_at")
        if not expires_at:
            return False
        try:
            return int(time.time()) >= int(expires_at)
        except (ValueError, TypeError):
            return False

    def _refresh_token_if_needed(self) -> None:
        """Refresh the access token in-place if expired.

        OAuth-capable connectors override this to perform a real refresh.
        The default implementation is a no-op (token-paste connections
        don't auto-refresh).

        Must update `self.conn` to point at the post-refresh connection
        (token refreshed, refresh_token optionally rotated, expiry advanced).
        """
        return None

    def _request(  # type: ignore[no-redef]
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        headers: dict | None = None,
        timeout: int = 30,
    ) -> requests.Response:
        """Authenticated request with one-shot auto-refresh on auth failures.

        For OAuth2 connections, a 401 triggers `_refresh_token_if_needed()`
        followed by one retry. Other connectors see no behavior change.
        """
        # Pre-flight refresh if the token is past expiry
        if self.conn.auth_kind == "oauth2" and self._access_token_expired():
            try:
                self._refresh_token_if_needed()
            except PlatformError as e:
                logger.warning("Pre-flight refresh failed: %s", e)

        for attempt in (1, 2):
            try:
                resp = self._http_request(
                    method=method,
                    path_or_url=path_or_url,
                    params=params,
                    json_body=json_body,
                    headers=headers,
                    timeout=timeout,
                )
            except PlatformError as e:
                # On 401 (and OAuth), refresh + retry once
                if e.status_code == 401 and attempt == 1 and self.conn.auth_kind == "oauth2":
                    try:
                        self._refresh_token_if_needed()
                        continue
                    except PlatformError as refresh_err:
                        logger.warning("Refresh after 401 failed: %s", refresh_err)
                        raise
                raise
            return resp
        return resp  # unreachable; for type checkers

    def _http_request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict | None,
        json_body: dict | None,
        headers: dict | None,
        timeout: int,
    ) -> requests.Response:
        """Single non-retrying HTTP call. Raises `PlatformError` on any non-2xx.

        `_request()` inspects the exception's `status_code` for retry logic.
        """
        url = path_or_url if path_or_url.startswith("http") else f"{self._base_url()}{path_or_url}"
        merged = {**self._authorization_header(), **(headers or {})}
        try:
            resp = requests.request(
                method=method.upper(),
                url=url,
                params=params,
                json=json_body,
                headers=merged,
                timeout=timeout,
            )
        except requests.RequestException as e:
            raise PlatformError(f"Request failed: {e}") from e
        if resp.status_code >= 400:
            raise PlatformError(
                f"HTTP {resp.status_code} from {self.platform}",
                status_code=resp.status_code,
                body=resp.text,
            )
        return resp

    def _base_url(self) -> str:
        """Return the API base URL.

        Resolution order:
        1. self.conn.instance_url (Salesforce)
        2. self.conn.extra.get("base_url") (HubSpot, Stripe, etc.)
        3. class-level `default_base_url`
        """
        if self.conn.instance_url:
            return self.conn.instance_url.rstrip("/")
        extra_url = (self.conn.extra or {}).get("base_url")
        if extra_url:
            return extra_url.rstrip("/")
        default = getattr(self.__class__, "default_base_url", None)
        if default:
            return default.rstrip("/")
        raise PlatformError(
            f"Connection '{self.conn.name}' has no base URL configured "
            "(set instance_url or extra['base_url'])"
        )

    def _paginate(
        self,
        first_call: Callable[[], requests.Response],
        next_extractor: Callable[[dict], Any],
        max_pages: int = 10,
        records_extractor: Callable[[dict], list[dict]] | None = None,
        page_caller: Callable[[dict], Callable[[], requests.Response]] | None = None,
    ) -> list[dict]:
        """Transparent cursor-based pagination.

        Two styles supported:

        1. URL-style (default; Salesforce, Zendesk Search): `next_extractor`
           returns either a full URL or a path that `_request` will join
           with the connection's base URL. Falsy value stops pagination.

        2. Call-style (HubSpot `after` cursor, Stripe `starting_after`): pass
           `page_caller`, a callable that takes the previous page's parsed
           JSON and returns a new zero-arg callable producing the next
           Response. Use this when the next page is built from query/body
           parameters rather than a URL.

        `records_extractor` defaults to treating the response JSON as a list
        if it's a list, or pulling a `records` / `data` / `results` /
        `items` key.
        """
        ceiling = min(max_pages, self.max_pagination_pages)
        records: list[dict] = []
        next_callable: Callable[[], requests.Response] | None = first_call
        next_string: str | None = None
        page_count = 0

        while True:
            if page_count >= ceiling:
                logger.info(
                    "%s connector hit pagination ceiling (%s pages)", self.platform, ceiling
                )
                break
            page_count += 1

            if next_callable is not None:
                resp = next_callable()
            else:
                resp = self._request("GET", next_string or "")
            try:
                data = resp.json()
            except ValueError as e:
                raise PlatformError(f"Invalid JSON from {self.platform}: {e}") from e

            if records_extractor is None:
                if isinstance(data, list):
                    records.extend(data)
                elif isinstance(data, dict):
                    for key in ("records", "data", "results", "items"):
                        if key in data and isinstance(data[key], list):
                            records.extend(data[key])
                            break
                    else:
                        # Last resort: append the dict itself
                        records.append(data)
            else:
                records.extend(records_extractor(data))

            nxt = next_extractor(data) if isinstance(data, dict) else None

            if page_caller is not None:
                # Call-style: build the next callable from the previous page JSON.
                try:
                    next_callable = page_caller(data)
                    next_string = None
                    if next_callable is None:
                        break
                except Exception:
                    break
                continue

            # URL-style: nxt is a URL or path.
            if not nxt:
                break
            next_callable = None
            next_string = nxt if isinstance(nxt, str) else None
            if next_string is None:
                break

        return records

    def _mask_pii(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a copy of df with PII columns replaced by '***'.

        Mirrors the pattern in `plugins/builtins/notify.py::_mask_pii_columns`.
        No-op on empty DataFrames.
        """
        if df is None or df.empty:
            return df
        try:
            from query_desk.data.suggestions import has_pii
        except Exception:
            return df
        pii_cols = set(has_pii([{"name": c} for c in df.columns]))
        if not pii_cols:
            return df
        masked = df.copy()
        for col in pii_cols:
            if col in masked.columns:
                masked[col] = "***"
        return masked

    def _flatten_relationship_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Flatten dict-valued columns into `parent.child` columns.

        Salesforce-style APIs return nested dicts for relationship fields
        (e.g. `{'Owner': {'Name': 'Alice', 'Id': '005...'}}`). This helper
        extracts those into flat columns and drops the original dict column.
        """
        if df is None or df.empty:
            return df
        cols_to_drop: list[str] = []
        new_data: dict[str, Any] = {}
        for col in df.columns:
            non_null = df[col].dropna()
            if non_null.empty:
                continue
            sample = non_null.iloc[0]
            if not isinstance(sample, dict):
                continue
            cols_to_drop.append(col)
            for row_idx, val in df[col].items():
                if not isinstance(val, dict):
                    continue
                for k, v in val.items():
                    if k == "attributes":
                        continue
                    new_col = f"{col}.{k}"
                    new_data.setdefault(new_col, [None] * len(df))
                    new_data[new_col][row_idx] = v
        if not cols_to_drop:
            return df
        flat = df.drop(columns=cols_to_drop)
        for nc, vals in new_data.items():
            flat[nc] = vals
        return flat

    def _audit_write(
        self,
        *,
        action: str,
        object_name: str,
        record_id: str | None,
        field_names: list[str],
        success: bool,
        error: str | None,
    ) -> dict:
        """Return a dict describing a write action — the plugin wrapper uses
        this to construct an `query_audit` row.

        Field *names* are logged, never field *values*, to avoid PII in audit.
        """
        return {
            "action": action,
            "object": object_name,
            "record_id": record_id,
            "field_names": field_names,
            "success": success,
            "error": error,
            "platform": self.platform,
            "connection": self.conn.name,
        }
