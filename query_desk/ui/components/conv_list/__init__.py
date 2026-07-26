from __future__ import annotations

import os

import streamlit.components.v1 as components

_RELEASE = False  # flip True after `npm run build` in frontend/
_BUILD_DIR = os.path.join(os.path.dirname(__file__), "frontend", "build")

if not _RELEASE or not os.path.isdir(_BUILD_DIR):
    _component_func = None
    __all__: list[str] = []
else:
    _component_func = components.declare_component("conv_list", path=_BUILD_DIR)
    __all__ = ["conv_list_component"]


def conv_list_component(
    items: list[dict],
    *,
    active_id: str | None = None,
    key: str | None = None,
) -> dict | None:
    """Richer conversation-list component with hover menus + drag-reorder.

    items: ConversationSummary dicts (id, title, msg_count, last_snippet,
           last_activity_at ISO string, archived, pinned).

    Returns an event dict like {'type': 'open'|'archive'|'delete'|'reorder',
           'id': str} or None.

    Falls back to None when the React bundle is absent (the pure-Streamlit
    panel in sidebar.py is used instead).
    """
    if _component_func is None:
        return None

    # Convert datetimes to ISO strings for the JS side
    serialized: list[dict] = []
    for item in items:
        row: dict[str, object] = {
            "id": item["id"],
            "title": item["title"],
            "msg_count": item.get("msg_count", 0),
            "last_snippet": item.get("last_snippet") or "",
            "last_activity_at": (
                item["last_activity_at"].isoformat()
                if item.get("last_activity_at") and hasattr(item["last_activity_at"], "isoformat")
                else (item.get("last_activity_at") or "")
            ),
            "archived": item.get("archived", False),
            "pinned": item.get("pinned", False),
        }
        serialized.append(row)

    return _component_func(items=serialized, active_id=active_id, key=key, default=None)
