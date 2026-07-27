"""Secure storage for sensitive credentials.

Uses the OS keyring when available; falls back to the value passed through
if keyring is unavailable or throws. This keeps the app usable in headless
environments while protecting keys by default on normal desktops.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

SERVICE_NAME = "querydesk/models"


def _keyring_available() -> bool:
    try:
        import keyring  # noqa: F401

        return True
    except Exception:
        return False


def set_credential(key: str, value: str | None) -> bool:
    """Store `value` under `key` in the OS keyring. Returns True on success."""
    if not _keyring_available():
        return False
    import keyring

    try:
        if value:
            keyring.set_password(SERVICE_NAME, key, value)
            readback = keyring.get_password(SERVICE_NAME, key)
            if readback != value:
                logger.warning("keyring verification failed for %s", key)
                return False
        else:
            try:
                keyring.delete_password(SERVICE_NAME, key)
            except keyring.errors.PasswordDeleteError:
                pass
        return True
    except Exception as e:
        logger.warning("keyring store failed for %s: %s", key, e)
        return False



def get_credential(key: str) -> str | None:
    """Retrieve a credential from the OS keyring. Returns None on failure."""
    if not _keyring_available():
        return None
    import keyring

    try:
        return keyring.get_password(SERVICE_NAME, key)
    except Exception as e:
        logger.warning("keyring read failed for %s: %s", key, e)
        return None


def delete_credential(key: str) -> bool:
    """Delete a credential from the OS keyring. Returns True on success."""
    if not _keyring_available():
        return False
    import keyring

    try:
        keyring.delete_password(SERVICE_NAME, key)
        return True
    except keyring.errors.PasswordDeleteError:
        return True
    except Exception as e:
        logger.warning("keyring delete failed for %s: %s", key, e)
        return False
