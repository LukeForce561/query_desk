# Platform Plugins — Full Design Spec

Status: **Confirmed — ready for handoff** · Owner: QueryDesk
Decisions locked: 2026-07-11

---

## 0. Confirmed Decisions

| # | Question | Answer |
|---|---|---|
| 1 | Tool naming convention | **Verb-style**: `salesforce`, `hubspot`, `zendesk` — one tool per platform |
| 2 | OAuth in Phase 0 | **No** — token-paste only; OAuth round-trip is Phase 2 |
| 3 | Write operations | **Yes** — individual record create / update / delete supported from Phase 0. No bulk writes. |
| 4 | Row limits & pagination | **Pagination yes, client-side LIMIT no** — connectors paginate transparently; server-side limits are the only cap |
| 5 | Sidebar placement | **Sub-section inside Data tab** — keeps the 3-tab promise |

---

## 1. Problem

QueryDesk answers questions against any SQL connection and any arbitrary HTTP endpoint (via `rest_api`), but there's no first-class way to ask:

- *"How many deals closed last quarter?"* (Salesforce)
- *"Which support tickets breached SLA?"* (Zendesk / HelpScout / Intercom)
- *"What's our MRR by plan?"* (Stripe)
- *"Show last week's NPS detractors"* (HubSpot)

Users want **one chat box** that fans out across their operational systems. The plugin system already exists — what's missing is a **shared base for OAuth/token-based platforms** so each new connector is small, secure, and discoverable.

## 2. Goals & Non-Goals

### Goals
- Add Salesforce (and adjacent platforms) as first-class tool calls the LLM can invoke.
- Support **read queries** (SOQL / platform-native search) AND **individual-record writes** (create / update / delete one record at a time).
- Reuse every existing primitive: `last_df`, viz recommender, follow-ups, `python_transform`, `notify`, audit log, PII masking.
- Keep credentials in OS keyring (no new secrets path).
- Each new platform is **≤ 150 LOC** of connector code + **≤ 80 LOC** of plugin wrapper.
- Transparent pagination — the user never sees "result truncated" unless the platform itself refuses.

### Non-Goals (this spec covers Phases 0–3; per-phase non-goals listed in each phase)
- Bulk writes (mass update / mass delete) — explicitly excluded; individual records only.
- Cross-platform federation / SQL JOINs across platforms — Phase 3.
- OAuth callback UI — Phase 2.

---

## 3. Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                          Streamlit UI                             │
│   sidebar → Data tab → "Platforms" sub-section (beside SQL Conns)│
│   sidebar → Tools tab → Audit Log (shows plugin + write actions) │
└────────────────────────────┬────────────────────────────────────┘
                             │ registered platform conns
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│   platforms/store.py    ←  PlatformConnection model + CRUD       │
│       ↓                                                           │
│   platforms/base.py     ←  PlatformConnector ABC                  │
│      Auth · Pagination · PII masking · Write-audit · Error surf   │
│       ↓                                                           │
│   platforms/connectors/                                           │
│      ├── salesforce.py    (SOQL + REST sobject CRUD)              │
│      ├── hubspot.py       (CRM Search + object CRUD)              │
│      ├── zendesk.py       (Search API + ticket CRUD)              │
│      └── (each ~100–130 LOC)                                      │
└────────────────────────────┬────────────────────────────────────┘
                             │
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│   plugins/builtins/salesforce.py   ←  thin LLM tool wrappers      │
│   plugins/builtins/hubspot.py       (~70 LOC each)                │
│   plugins/builtins/zendesk.py                                    │
└────────────────────────────┬────────────────────────────────────┘
                             │
                             ▼  AgentRouter (existing, no changes)
            LLM stream → tool_calls → execute_tool()
                                                  ↓
                                    PluginContext.last_df (existing)
                                                  ↓
                          viz / follow-ups / compare / transform / notify
```

**Two-layer split:**

1. **`platforms/`** — pure Python connectors with no plugin / Streamlit / LLM awareness. Trivially testable. Handles auth, pagination, PII masking, write-audit hooks.
2. **`plugins/builtins/<name>.py`** — thin LLM tool definitions that call into the connector and return results. Registered automatically by the existing `load_builtin_plugins()` discovery.

This mirrors how `tools/sql_executor.py` (engine layer) is separate from `tools/agent_router.py` (LLM layer).

### Critical existing-code finding

The `AgentRouter` at [agent_router.py:222-223](file:///Users/lucasribeiro/projects/query_desk/query_desk/tools/agent_router.py#L222-223) **already adopts** `ctx.last_df` if a plugin changes it:

```python
if ctx.last_df is not None and ctx.last_df is not self._last_df:
    self._last_df = ctx.last_df
```

This means plugins can update `last_df` by writing directly to `context.last_df = df` — **zero router changes needed**.

---

## 4. New Module Layout

```
query_desk/
├── platforms/                              # NEW
│   ├── __init__.py
│   ├── base.py                             # PlatformConnector ABC + shared helpers
│   ├── store.py                            # PlatformConnection CRUD + resolve()
│   └── connectors/
│       ├── __init__.py
│       ├── salesforce.py                   # Phase 0
│       ├── hubspot.py                      # Phase 1
│       ├── zendesk.py                      # Phase 1
│       ├── stripe.py                       # Phase 1
│       └── ...                             # Phase 1+
├── plugins/builtins/
│   ├── salesforce.py                       # NEW — Phase 0
│   ├── hubspot.py                          # NEW — Phase 1
│   ├── zendesk.py                          # NEW — Phase 1
│   └── ...                                 # (existing: rest_api, notify, etc.)
└── models.py                               # ADD: PlatformConnection model
```

---

## 5. Data Model

### `PlatformConnection` (Pydantic — add to `models.py`)

```python
class PlatformConnection(BaseModel):
    id: str                                     # UUID
    name: str                                   # user-chosen, unique, e.g. "sf-prod"
    platform: str                               # "salesforce" | "hubspot" | "zendesk" | ...
    instance_url: str | None                    # Salesforce instance URL; None for platforms with fixed base URLs
    api_version: str | None                     # "v60.0" — platform-specific default per connector
    auth_kind: Literal["access_token", "api_key", "bearer"]
    extra: dict[str, Any] = Field(default_factory=dict)  # platform-specific (Zendesk subdomain, HubSpot portal ID, etc.)
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
    secret_key: str                             # keyring key — token never persisted in DuckDB
```

### DuckDB Table (`db.py` — add to `_init_schema()`)

```sql
CREATE TABLE IF NOT EXISTS platform_connections (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    platform TEXT NOT NULL,
    instance_url TEXT,
    api_version TEXT,
    auth_kind TEXT DEFAULT 'access_token',
    extra TEXT,                                 -- JSON
    created_at TIMESTAMP DEFAULT now(),
    updated_at TIMESTAMP DEFAULT now(),
    secret_key TEXT NOT NULL
)
```

### Store Methods (add to `ConversationStore`)

Mirror the existing `Connection` CRUD pattern:

```python
def save_platform_connection(self, conn: PlatformConnection) -> None: ...
def get_platform_connection(self, name: str) -> PlatformConnection | None: ...
def list_platform_connections(self) -> list[PlatformConnection]: ...
def delete_platform_connection(self, id: str) -> bool: ...
```

### Secrets

- One keyring entry per connection: `querydesk/platforms/<id>` → token.
- Uses existing [utils/secrets.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/utils/secrets.py) — no new dependency.
- Service name: `"querydesk/platforms"` (separate namespace from `"querydesk/models"` for API keys).

---

## 6. The Connector Contract

### `platforms/base.py`

```python
class PlatformConnector(ABC):
    """Base class for all platform connectors.

    Subclasses implement the platform-specific abstract methods.
    The base class provides: auth header injection, transparent pagination,
    PII masking, write-audit hooks, and error surfacing.
    """

    platform: ClassVar[str] = ""
    default_api_version: ClassVar[str | None] = None
    max_pagination_pages: ClassVar[int] = 100       # safety ceiling

    def __init__(self, conn: PlatformConnection):
        self.conn = conn

    # ── Abstract: each platform implements these ──────────────────

    @abstractmethod
    def whoami(self) -> dict:
        """Health check — return identity / org info. Raises on auth failure."""

    @abstractmethod
    def list_objects(self) -> list[dict]:
        """Return object/table metadata for LLM schema context."""

    @abstractmethod
    def describe(self, object_name: str) -> dict:
        """Return field-level metadata for a single object."""

    @abstractmethod
    def query(self, expr: str, *, max_pages: int = 10) -> pd.DataFrame:
        """Execute a platform-native query (SOQL, CRM Search, etc.).
        Pagination is handled transparently up to max_pages."""

    @abstractmethod
    def create(self, object_name: str, fields: dict) -> dict:
        """Create a single record. Returns the created record (with ID)."""

    @abstractmethod
    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        """Update a single record by ID. Returns the updated record."""

    @abstractmethod
    def delete(self, object_name: str, record_id: str) -> dict:
        """Delete a single record by ID. Returns confirmation."""

    # ── Shared helpers (provided by base class) ───────────────────

    def _token(self) -> str:
        """Retrieve token from OS keyring via conn.secret_key.
        Falls back to conn.extra.get('token') if keyring unavailable.
        Raises ConnectionError with actionable message if no token."""

    def _base_url(self) -> str:
        """Return the API base URL (instance_url for Salesforce, fixed for others)."""

    def _request(
        self, method: str, path: str, *, params: dict | None = None,
        json_body: dict | None = None, timeout: int = 30,
    ) -> requests.Response:
        """Make an authenticated HTTP request.
        - Injects Authorization header from _token()
        - Joins path with _base_url()
        - Raises PlatformError on HTTP >= 400 with parsed body
        - Returns the raw Response for connector-specific handling
        """

    def _paginate(
        self, first_call: Callable[[], requests.Response],
        next_extractor: Callable[[dict], str | None],
        max_pages: int = 10,
    ) -> list[dict]:
        """Transparent cursor-based pagination.
        - Calls first_call() to get the first page
        - Uses next_extractor(response_json) to find the next page URL
        - Continues until next_extractor returns None or max_pages reached
        - Returns combined records list
        """

    def _mask_pii(self, df: pd.DataFrame) -> pd.DataFrame:
        """Mask PII columns (email, phone, SSN, etc.) using has_pii().
        Mirrors notify.py's _mask_pii_columns pattern.
        Returns a copy; original df untouched."""

    def _audit_write(
        self, action: str, object_name: str, record_id: str | None,
        fields: dict, result: dict, success: bool, error: str | None,
    ) -> None:
        """Hook for write-action audit logging. Called by the plugin wrapper,
        not the connector itself. The connector returns enough context for
        the plugin to construct an audit entry."""
```

### `platforms/connectors/salesforce.py` — concrete shape

```python
class SalesforceConnector(PlatformConnector):
    platform = "salesforce"
    default_api_version = "v60.0"
    max_pagination_pages = 50       # Salesforce queryAll can return large sets

    def whoami(self) -> dict:
        resp = self._request("GET", f"/services/data/{self._api_version}/chatter/users/me")
        return resp.json()

    def list_objects(self) -> list[dict]:
        resp = self._request("GET", f"/services/data/{self._api_version}/sobjects")
        data = resp.json()
        return [
            {"name": o["name"], "label": o["label"], "queryable": o["queryable"],
             "key_prefix": o.get("keyPrefix")}
            for o in data["sobjects"] if o.get("queryable", False)
        ]

    def describe(self, object_name: str) -> dict:
        resp = self._request("GET", f"/services/data/{self._api_version}/sobjects/{object_name}/describe")
        data = resp.json()
        return {
            "object": object_name,
            "label": data.get("label"),
            "fields": [
                {"name": f["name"], "label": f["label"], "type": f["type"],
                 "createable": f["createable"], "updateable": f["updateable"],
                 "nillable": f["nillable"]}
                for f in data["fields"]
            ],
        }

    def query(self, soql: str, *, max_pages: int = 10) -> pd.DataFrame:
        """Execute SOQL with transparent pagination via nextRecordsUrl."""
        first = lambda: self._request("GET", f"/services/data/{self._api_version}/query",
                                       params={"q": soql})
        records = self._paginate(
            first_call=first,
            next_extractor=lambda d: d.get("nextRecordsUrl"),
            max_pages=max_pages,
        )
        if not records:
            return pd.DataFrame()
        df = pd.DataFrame(records)
        # Drop Salesforce metadata column
        if "attributes" in df.columns:
            df = df.drop(columns=["attributes"])
        return self._flatten_relationships(df)

    def create(self, object_name: str, fields: dict) -> dict:
        resp = self._request("POST", f"/services/data/{self._api_version}/sobjects/{object_name}",
                              json_body=fields)
        data = resp.json()
        return {"success": True, "id": data.get("id"), "object": object_name}

    def update(self, object_name: str, record_id: str, fields: dict) -> dict:
        self._request("PATCH", f"/services/data/{self._api_version}/sobjects/{object_name}/{record_id}",
                       json_body=fields)
        return {"success": True, "id": record_id, "object": object_name, "updated_fields": list(fields.keys())}

    def delete(self, object_name: str, record_id: str) -> dict:
        self._request("DELETE", f"/services/data/{self._api_version}/sobjects/{object_name}/{record_id}")
        return {"success": True, "id": record_id, "object": object_name, "deleted": True}

    def _flatten_relationships(self, df: pd.DataFrame) -> pd.DataFrame:
        """Flatten Salesforce nested relationship fields.
        e.g. {'Owner': {'Name': 'Alice', 'Id': '005...'}} → 'Owner.Name' = 'Alice'
        """
        # Implementation: for each dict-valued column, extract nested keys
        # as parent.child columns. Drop the original dict column.
        ...

    @property
    def _api_version(self) -> str:
        return self.conn.api_version or self.default_api_version
```

---

## 7. The LLM-Facing Plugins

Each plugin is a thin wrapper conforming to the existing module-style `Plugin` contract. The connector does all the work; the plugin maps params to connector methods and shapes the return dict.

### `plugins/builtins/salesforce.py`

```python
NAME = "salesforce"
DESCRIPTION = (
    "Interact with Salesforce. Supports:\n"
    "- query: run a SOQL query (e.g. SELECT Id, Name FROM Account WHERE ...)\n"
    "- list_objects: list all queryable SObjects\n"
    "- describe: get field metadata for a specific SObject\n"
    "- whoami: verify the connection\n"
    "- create: create a single record (fields = column-value dict)\n"
    "- update: update a single record by ID\n"
    "- delete: delete a single record by ID\n"
    "Use for Accounts, Opportunities, Contacts, Leads, Cases — anything in Salesforce."
)
PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "conn_name": {"type": "string", "description": "Name of the registered Salesforce connection."},
        "action": {
            "enum": ["query", "list_objects", "describe", "whoami", "create", "update", "delete"],
            "description": "Action to perform.",
        },
        "soql":   {"type": "string", "description": "SOQL query (action=query)."},
        "object": {"type": "string", "description": "SObject name (action=describe, create, update, delete)."},
        "record_id": {"type": "string", "description": "18-char Salesforce ID (action=update, delete)."},
        "fields": {"type": "object", "description": "Record fields as JSON (action=create, update)."},
        "max_pages": {"type": "integer", "description": "Max pagination pages for query (default 10)."},
    },
    "required": ["conn_name", "action"],
}

def execute(params: dict, context: PluginContext) -> dict:
    from query_desk.platforms.connectors.salesforce import SalesforceConnector
    from query_desk.platforms.store import resolve_connection

    try:
        conn = resolve_connection(params["conn_name"], platform="salesforce")
    except Exception as e:
        return {"success": False, "error": str(e)}

    sf = SalesforceConnector(conn)
    action = params["action"]

    try:
        if action == "whoami":
            return {"success": True, "data": sf.whoami()}

        if action == "list_objects":
            return {"success": True, "objects": sf.list_objects()}

        if action == "describe":
            return {"success": True, "metadata": sf.describe(params["object"])}

        if action == "query":
            df = sf.query(params["soql"], max_pages=int(params.get("max_pages") or 10))
            context.last_df = df   # ← router already adopts this (agent_router.py:222)
            return {
                "success": True,
                "row_count": len(df),
                "columns": list(df.columns),
                "preview": df.head(20).to_dict(orient="records"),
            }

        if action == "create":
            result = sf.create(params["object"], params.get("fields", {}))
            return result

        if action == "update":
            result = sf.update(params["object"], params["record_id"], params.get("fields", {}))
            return result

        if action == "delete":
            result = sf.delete(params["object"], params["record_id"])
            return result

        return {"success": False, "error": f"Unknown action: {action}"}

    except Exception as e:
        return {"success": False, "error": str(e)}
```

### `hubspot.py` and `zendesk.py` (Phase 1)

Same structure — different connector class, different `DESCRIPTION` tuned for LLM routing:

- **HubSpot**: "Interact with HubSpot CRM. Supports deals, contacts, companies, tickets..."
- **Zendesk**: "Interact with Zendesk. Supports tickets, users, organizations, searches..."

All three plugins:
- Auto-register via `load_builtin_plugins()` — no registry changes.
- Show in the existing audit log under `source="plugin"`.
- Write actions (create/update/delete) appear in the audit log with the full action context.

---

## 8. Pagination Strategy (confirmed: pagination yes, client LIMIT no)

### Design

- **No client-side LIMIT injection.** The connector executes whatever SOQL / search the LLM provides. If the LLM writes `LIMIT 5`, the server applies it. If the LLM omits `LIMIT`, the server applies its own ceiling.
- **Transparent pagination.** The connector follows `nextRecordsUrl` (Salesforce), `after` cursors (HubSpot), or `next_page` (Zendesk) automatically up to `max_pages` (default 10, configurable per-call via `max_pages` param).
- **Safety ceiling.** `max_pagination_pages` class var caps the absolute maximum (Salesforce: 50 pages × ~2000 rows = ~100k rows max). This prevents runaway queries from hammering the API.
- **The user sees the full result.** If a query returns 5,000 rows across 3 pages, the user gets a 5,000-row DataFrame — no truncation, no "showing first 100" banner.

### Per-platform pagination specifics

| Platform | Pagination mechanism | Default page size | Max pages |
|---|---|---|---|
| Salesforce | `nextRecordsUrl` (REST query) or `done: false` + `nextRecordsUrl` | ~2000 (server-determined) | 50 |
| HubSpot | `after` cursor in `/crm/v3/objects/{type}/search` | 100 (client-settable) | 50 |
| Zendesk | `next_page` URL in search results | 100 (client-settable) | 50 |
| Stripe | `has_more: true` + `starting_after` | 100 (client-settable) | 50 |

### Why no client-side LIMIT

The LLM already has judgment about query scope. Adding a client-side `LIMIT 1000` would silently truncate results, producing wrong analytics (e.g., "total revenue" off by 40%). The server's own limits plus the `max_pages` ceiling are sufficient guards.

---

## 9. Write Operations (confirmed: individual records only)

### Scope

| Operation | Supported | Bulk? |
|---|---|---|
| Create one record | **Yes** (Phase 0) | No |
| Update one record by ID | **Yes** (Phase 0) | No |
| Delete one record by ID | **Yes** (Phase 0) | No |
| Upsert | Phase 2 | No |
| Bulk create/update/delete | **Never in this spec** | Excluded |

### Safety measures for writes

1. **Audit logging.** Every write action appears in `query_audit` with `source="plugin"`, the tool name, action, object, record ID, and field names (values not logged for PII safety). The existing `_audit_plugin` method in [agent_router.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/tools/agent_router.py#L263) already captures this.

2. **LLM confirmation pattern.** The system prompt instructs the LLM to describe the write before executing:
   > "I'll create a new Case with Subject='X' Priority='High'. Should I proceed?"
   
   The user confirms via normal chat. This is a prompt-engineering constraint, not a code gate — it matches how the ReAct loop already works.

3. **PII masking in audit.** The audit log stores field **names** but not field **values** for write operations. This prevents sensitive data (SSN, phone, email) from landing in `query_audit`.

4. **No bulk writes by construction.** The connector's `create` / `update` / `delete` methods accept a single record ID and single fields dict. There's no batch endpoint exposed. Bulk writes are architecturally impossible without adding new methods.

5. **Platform-level permission scoping.** Users should create a Salesforce / HubSpot / Zendesk API token with scoped permissions (e.g., read + limited write). The spec recommends this in the connection-setup UI text, but doesn't enforce it (we can't inspect token scopes generically).

### Write example walkthrough

> **User:** Create a high-priority case for Acme Corp about their billing issue.
>
> **Model:** calls `salesforce(action="query", conn_name="sf-prod", soql="SELECT Id FROM Account WHERE Name = 'Acce Corp' LIMIT 1")` → gets `AccountId` →
> "I'll create a Case with Subject='Billing Issue', Priority='High', AccountId='001...'. Should I proceed?"
>
> **User:** Yes
>
> **Model:** calls `salesforce(action="create", conn_name="sf-prod", object="Case", fields={"Subject": "Billing Issue", "Priority": "High", "AccountId": "001...", "Description": "..."})`
>
> **Result:** `{"success": true, "id": "500...", "object": "Case"}` → audit logged.

---

## 10. Safety & Limits (comprehensive)

| Concern | Mechanism | New or existing? |
|---|---|---|
| PII in results | `_mask_pii_columns` from `notify.py`, adapted to `platforms/base.py::_mask_pii` | Existing pattern, new location |
| PII in write audit | Audit stores field names only, not values | **New** (minor — extends `_audit_plugin`) |
| Audit logging | `AgentRouter._audit_plugin` already records `source="plugin"` | Existing |
| Rate limiting | `tools/limits.RateLimitRegistry` — extend with per-platform limits | Existing (extend) |
| Pagination ceiling | `max_pagination_pages` class var per connector | **New** (base class) |
| Read-only fallback | If a user's token is read-only, write actions return platform error → surfaced clearly | Existing (error surfacing) |
| Destructive confirms | 2-click confirm in UI for delete actions (mirrors table-drop pattern) | **New** (Phase 0 sidebar) |

---

## 11. UI Surface

### Data tab — new sub-section: **Platforms**

Lives inside the existing `📊 Data` tab, as a sibling to the "Connections" (SQL) section. Rendered in [ui/sidebar.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/ui/sidebar.py).

```
📊 Data Tab
├── Connections (SQL databases — existing)
│   [list of SQL connections...]
│
├── Platforms (NEW)
│   [list of platform connections...]
│   ┌──────────────────────────────┐
│   │ ● sf-prod (Salesforce)        │
│   │   ✏️ Edit  🔗 Test  🗑️ Delete  │
│   ├──────────────────────────────┤
│   │ ● hubspot-main (HubSpot)      │
│   │   ✏️ Edit  🔗 Test  🗑️ Delete  │
│   └──────────────────────────────┘
│   [➕ Add Platform Connection]
│
├── Quick Upload (existing)
└── Recent Files (existing)
```

**Add Platform flow:**
1. User clicks ➕ Add Platform
2. Select platform from dropdown: Salesforce / HubSpot / Zendesk / ...
3. Enter connection name (unique)
4. Paste access token (stored in keyring immediately, never displayed again)
5. Platform-specific fields (Salesforce: instance URL + API version; Zendesk: subdomain; HubSpot: nothing extra)
6. Click **Test** → calls `connector.whoami()` → shows success/failure
7. Click **Save** → persists to `platform_connections` table + keyring

**Per-row actions** (using [ui/buttons.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/ui/buttons.py) taxonomy):
- ✏️ Edit → inline form (name, instance_url, api_version; token field shown empty with "enter new token to replace" placeholder)
- 🔗 Test → calls `whoami()` → toast notification
- 🗑️ Delete → **2-click confirm** (danger button → confirmation), then removes from DuckDB + keyring

### No new chat UI

The plugin's `DataFrame` result rides the existing `last_df` path → automatic Plotly chart, follow-up chips, Python transform button, notify button. **Zero new UI code for chat.**

---

## 12. LLM Tool Routing

Each platform gets **one tool** with a discriminated `action` parameter. Confirmed design.

| Tool name | Actions | When the LLM picks it |
|---|---|---|
| `salesforce` | query, list_objects, describe, whoami, create, update, delete | User says "Salesforce", "opportunities", "accounts", "leads", "cases" |
| `hubspot` | query, list_objects, describe, whoami, create, update, delete | User says "HubSpot", "deals", "contacts", "companies", "tickets" |
| `zendesk` | query, list_objects, describe, whoami, create, update, delete | User says "Zendesk", "tickets", "agents", "SLA" |

Tool descriptions are tuned for natural-language routing — they name the platform verbs the user would use so the model picks the right tool without ambiguity.

---

## 13. Phases — Detailed

### Phase 0: Foundation + Salesforce (READY FOR HANDOFF)

**Scope:** Build the `platforms/` package, the Salesforce connector, and the Salesforce LLM plugin. Validate the pattern end-to-end with one real Salesforce org.

**Deliverables:**
1. `platforms/__init__.py`, `platforms/base.py`, `platforms/store.py`
2. `platforms/connectors/__init__.py`, `platforms/connectors/salesforce.py`
3. `plugins/builtins/salesforce.py`
4. `models.py`: `PlatformConnection` model
5. `db.py`: `platform_connections` table + CRUD methods
6. `ui/sidebar.py`: Platforms sub-section inside Data tab
7. `tests/test_platforms_base.py`: base class tests (pagination, masking, error surfacing)
8. `tests/test_salesforce_connector.py`: connector tests with `responses` mock library
9. `tests/test_salesforce_plugin.py`: plugin contract test
10. `tests/test_platform_store.py`: CRUD tests for `platform_connections` table

**Acceptance criteria:**
- User can add a Salesforce connection via the sidebar (paste token, test, save)
- LLM can call `salesforce(action="query")` and results flow through viz + follow-ups
- LLM can call `salesforce(action="create")` to create a single record
- Pagination works: a SOQL query returning 5,000 rows returns all 5,000
- PII columns (email, phone) are masked in returned DataFrames
- Every action appears in the audit log
- All tests pass; coverage of new code ≥ 70%
- Existing 195 tests still pass (no regressions)

**Estimated effort:** ~790 LOC new code + ~300 LOC tests

**Risks & mitigations:**

| Risk | Mitigation |
|---|---|
| Salesforce API version changes | `default_api_version` class var; user can override per-connection |
| Token expiry mid-session | `whoami()` test button catches this; clear error message guides re-paste |
| Large result sets blocking UI | `max_pages` ceiling + Streamlit's native lazy rendering of DataFrames |
| Relationship field nesting | `_flatten_relationships` helper in connector; tested with real Account.Owner.Name cases |
| Write to wrong org | Connection name in tool call params; LLM system prompt requires confirmation before writes |

**Non-goals for Phase 0:**
- HubSpot, Zendesk, Stripe connectors (Phase 1)
- OAuth round-trip (Phase 2)
- Bulk API (Phase 2)
- Cross-platform federation (Phase 3)

---

### Phase 1: Adjacent Platforms (HubSpot, Zendesk, Stripe)

**Scope:** Add 3 more connectors reusing the Phase 0 base. Each is a thin platform-specific implementation.

**Deliverables per platform:**
1. `platforms/connectors/<name>.py` (~100–130 LOC)
2. `plugins/builtins/<name>.py` (~70 LOC)
3. `tests/test_<name>_connector.py` (~150 LOC)
4. Add platform to the sidebar dropdown + connection-setup form

**Platform-specific notes:**

| Platform | Query language | Auth | Pagination | Write endpoint |
|---|---|---|---|---|
| HubSpot | CRM Search API (filter DSL) | Private app token (Bearer) | `after` cursor | `POST /crm/v3/objects/{type}`, `PATCH .../{id}`, `DELETE .../{id}` |
| Zendesk | Search API (`query=type:ticket ...`) | Email + API token (Basic auth) | `next_page` URL | `POST /api/v2/tickets.json`, `PUT /api/v2/tickets/{id}.json`, `DELETE ...` |
| Stripe | `GET /v1/charges?...` (structured params) | Restricted key (Bearer) | `has_more` + `starting_after` | Stripe writes via dedicated endpoints (e.g., `POST /v1/refunds`) — map to create/update |

**Acceptance criteria:**
- All three platforms follow the same UI flow as Salesforce (paste token → test → save)
- LLM can query each platform and results flow through viz + follow-ups
- Individual-record create/update/delete works for each
- All Phase 0 + Phase 1 tests pass
- No regressions in existing tests

**Non-goals for Phase 1:**
- OAuth (Phase 2)
- Bulk API (Phase 2)
- Federation (Phase 3)
- Additional platforms beyond these 3 (Phase 1+)

---

### Phase 2: OAuth + Bulk API + Production Hardening

**Scope:** Replace token-paste with full OAuth round-trip. Add Bulk API for high-volume read queries. Add token refresh logic.

**Deliverables:**
1. **OAuth callback handler.** Streamlit `st.query_params` + local HTTP listener (or `st.experimental_get_query_params`) to capture the authorization code. Token stored in keyring. Auto-refresh using refresh token.
2. **OAuth provider configs.** Per-platform OAuth config (client_id, client_secret, authorize URL, token URL, scopes). Stored in `platform_connections.extra`.
3. **Salesforce Bulk API 2.0.** `connectors/salesforce.py` gains a `bulk_query()` method using `/services/data/v60.0/jobs/query`. Triggered automatically when `max_pages` is exceeded or when the user / LLM explicitly opts in.
4. **HubSpot / Zendesk rate limit handling.** Parse `Retry-After` headers; surface rate limit status in the UI.
5. **Token refresh.** Base class gains a `_refresh_token_if_needed()` hook. OAuth2 connectors implement it; token-paste connectors no-op.
6. **Scheduled platform queries.** Extend `scheduler/job_manager.py` to support `job_type="platform_query"` — runs a platform query on a schedule and stores results in DuckDB.

**Acceptance criteria:**
- User can connect via OAuth (no manual token paste) for Salesforce + HubSpot + Zendesk
- Tokens auto-refresh transparently
- Bulk API handles queries returning >100k rows without timeout
- Rate limit errors surface as actionable messages in the UI
- Scheduled platform queries run and persist results

**Non-goals for Phase 2:**
- Cross-platform federation (Phase 3)
- Bulk writes (still excluded)

---

### Phase 3: Cross-Platform Federation

**Scope:** Let users JOIN data across platforms via DuckDB. Register platform query results as DuckDB views so `run_sql` can join Salesforce Accounts with Stripe Charges.

**Deliverables:**
1. **Platform-to-DuckDB bridge.** After a platform query returns a DataFrame, optionally register it as a DuckDB view: `CREATE TEMP VIEW salesforce_accounts AS SELECT * FROM df`. The `run_sql` tool can then reference it.
2. **Federation-aware system prompt.** The LLM system prompt includes registered platform views alongside SQL table schemas. The LLM can compose: "SELECT a.Name, SUM(c.Amount) FROM salesforce_accounts a JOIN stripe_charges c ON a.Name = c.customer_name GROUP BY a.Name".
3. **Cross-platform join examples.** Documentation and follow-up chips that suggest cross-platform questions.
4. **Materialization options.** User can "pin" a platform query result to DuckDB (persisted, not temp view) for repeated cross-platform analysis.

**Acceptance criteria:**
- LLM can write SQL that JOINs a Salesforce result with a Stripe result
- Pinned platform views survive conversation switches
- Follow-up chips suggest cross-platform questions when relevant

**Non-goals for Phase 3:**
- Real-time federation (results are snapshot-based, not live-joined)
- Write-back federation (writes go to one platform, not coordinated across)

---

## 14. Dependencies

| Dependency | Phase | Why | License | Mandatory? |
|---|---|---|---|---|
| `requests` (existing) | 0 | HTTP calls — same as `rest_api` plugin | Apache-2.0 | Already present |
| `responses` (dev) | 0 | HTTP mock for connector tests | Apache-2.0 | Already in dev deps |
| `simple-salesforce` | — | **Not used.** Raw `requests` keeps dep footprint at zero. | — | Not added |
| `oauthlib` | 2 | OAuth round-trip handler | BSD-3 | Phase 2 only |
| `httpx` | 2 | Async HTTP for Bulk API polling (optional) | BSD-3 | Phase 2 only, may defer |

**No new mandatory dependencies in Phase 0 or 1.**

---

## 15. Testing Strategy

### Unit tests (no network)

| Test file | Covers | Mock strategy |
|---|---|---|
| `tests/test_platforms_base.py` | `PlatformConnector` ABC, `_paginate`, `_mask_pii`, `_token`, `_request` error surfacing | `responses` library mocks HTTP |
| `tests/test_salesforce_connector.py` | `SalesforceConnector` all methods, relationship flattening, pagination via `nextRecordsUrl` | `responses` with Salesforce-shaped JSON |
| `tests/test_salesforce_plugin.py` | Plugin `execute()` — all 7 actions, error handling, `last_df` population | Mock connector class |
| `tests/test_platform_store.py` | `platform_connections` CRUD, keyring integration | In-memory DuckDB + mock keyring |

### Integration tests (optional, requires real token)

| Test | How |
|---|---|
| Real Salesforce whoami | Set `SF_TEST_TOKEN` env var → connector calls live API |
| Real SOQL query | Query `Account` with `LIMIT 1` → assert 1 row returned |
| Real create + delete | Create a test Case → verify → delete → verify gone |

Integration tests are `@pytest.mark.skipif` guarded — they only run when `SF_TEST_TOKEN` is set.

### Existing test suite

All 195 existing tests must continue to pass. The `platforms/` package is additive — it doesn't modify any existing module's behavior. The only existing-file changes are:
- `models.py` — add class (additive)
- `db.py` — add table + methods (additive, new table doesn't affect existing)
- `ui/sidebar.py` — add sub-section (additive, inside existing tab)

---

## 16. Handoff Guide

### For the implementer

**Read these files first (in order):**
1. [plugins/__init__.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/plugins/__init__.py) — the Plugin contract and discovery mechanism
2. [plugins/builtins/rest_api.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/rest_api.py) — the simplest existing HTTP-based plugin (pattern to follow)
3. [plugins/builtins/notify.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/plugins/builtins/notify.py) — PII masking pattern (`_mask_pii_columns`)
4. [tools/agent_router.py:210-235](file:///Users/lucasribeiro/projects/query_desk/query_desk/tools/agent_router.py#L210-235) — how plugins are dispatched + `last_df` adoption
5. [models.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/models.py) — existing Pydantic model patterns (especially `Connection` and `LLMModel`)
6. [db.py:79-115](file:///Users/lucasribeiro/projects/query_desk/query_desk/db.py#L79-115) — schema initialization pattern
7. [utils/secrets.py](file:///Users/lucasribeiro/projects/query_desk/query_desk/utils/secrets.py) — keyring wrapper

**Build order (recommended):**
1. `models.py` — `PlatformConnection` model
2. `db.py` — table + CRUD (test with `test_platform_store.py`)
3. `platforms/base.py` — ABC + helpers (test with `test_platforms_base.py`)
4. `platforms/store.py` — `resolve_connection()` + helpers
5. `platforms/connectors/salesforce.py` — full connector (test with `test_salesforce_connector.py`)
6. `plugins/builtins/salesforce.py` — plugin wrapper (test with `test_salesforce_plugin.py`)
7. `ui/sidebar.py` — Platforms sub-section (manual test)
8. End-to-end manual test with a real Salesforce org

**Key gotchas:**
- Salesforce nested relationship fields: `SELECT Account.Name FROM Contact` returns `{"Account": {"attributes": {...}, "Name": "Acme"}}`. The `_flatten_relationships` helper must extract `Account.Name` and drop the `attributes` sub-dict.
- `nextRecordsUrl` is a full path (`/services/data/v60.0/query/01g...`), not a relative path from the query endpoint. The `_paginate` helper must join it with `instance_url`.
- Salesforce API returns 200 for successful queries even if 0 rows. Check `resp.json()["totalSize"]` for actual count.
- PATCH and DELETE return 204 No Content (empty body) on success — don't try to `.json()` the response.
- The `PluginContext.last_df` attribute is settable — the router checks `ctx.last_df is not self._last_df` after plugin execution and adopts it. This is the mechanism for platform queries to flow into viz/follow-ups. **No router code changes needed.**

### Definition of done (Phase 0)

- [ ] `PlatformConnection` model in `models.py`
- [ ] `platform_connections` table + CRUD in `db.py`
- [ ] `platforms/base.py` with `PlatformConnector` ABC + `_paginate`, `_mask_pii`, `_token`, `_request`
- [ ] `platforms/store.py` with `resolve_connection()`
- [ ] `platforms/connectors/salesforce.py` with all 7 methods
- [ ] `plugins/builtins/salesforce.py` with all 7 actions
- [ ] `ui/sidebar.py` Platforms sub-section with add/test/edit/delete flow
- [ ] `tests/test_platforms_base.py` ≥ 5 tests
- [ ] `tests/test_salesforce_connector.py` ≥ 8 tests
- [ ] `tests/test_salesforce_plugin.py` ≥ 7 tests
- [ ] `tests/test_platform_store.py` ≥ 4 tests
- [ ] All existing 195 tests pass
- [ ] Manual end-to-end: add Salesforce connection → ask a question → see chart + follow-ups
- [ ] Manual end-to-end: create a record via chat → verify in Salesforce UI
- [ ] No new mandatory dependencies added

---

## Appendix A — File-by-file Change List (Phase 0)

| File | Change | LOC est. |
|---|---|---|
| `query_desk/models.py` | +`PlatformConnection` model | 25 |
| `query_desk/db.py` | +`platform_connections` table + 4 CRUD methods | 90 |
| `query_desk/platforms/__init__.py` | NEW, package marker | 5 |
| `query_desk/platforms/base.py` | NEW, `PlatformConnector` ABC + helpers | 120 |
| `query_desk/platforms/store.py` | NEW, `resolve_connection()` + list/get | 50 |
| `query_desk/platforms/connectors/__init__.py` | NEW | 2 |
| `query_desk/platforms/connectors/salesforce.py` | NEW, full connector | 150 |
| `query_desk/plugins/builtins/salesforce.py` | NEW, plugin wrapper | 80 |
| `query_desk/ui/sidebar.py` | +Platforms sub-section inside Data tab | 130 |
| `tests/test_platforms_base.py` | NEW | 100 |
| `tests/test_salesforce_connector.py` | NEW | 150 |
| `tests/test_salesforce_plugin.py` | NEW | 100 |
| `tests/test_platform_store.py` | NEW | 60 |
| **Total** | | **~1,062 LOC** |

---

## Appendix B — Example Conversation Walkthroughs

### Read query

> **User:** Which opportunities closed in Q2 over $50k, grouped by owner?
>
> **Model:** calls `salesforce(action="list_objects", conn_name="sf-prod")` → sees `Opportunity` is queryable →
> `salesforce(action="describe", conn_name="sf-prod", object="Opportunity")` → sees fields `Amount`, `CloseDate`, `IsClosed`, `Owner.Name` →
> `salesforce(action="query", conn_name="sf-prod", soql="SELECT Owner.Name, SUM(Amount) FROM Opportunity WHERE IsClosed = true AND CloseDate >= 2026-04-01 AND CloseDate < 2026-07-01 AND Amount > 50000 GROUP BY Owner.Name ORDER BY SUM(Amount) DESC")`
>
> **Result:** 12 rows → flows into `last_df` → Plotly bar chart, follow-up chips ("show by stage", "compare to Q1", "send to #sales-ops"), Python transform + Notify buttons.

### Write (create)

> **User:** Create a high-priority case for Acme Corp about their billing issue.
>
> **Model:** `salesforce(action="query", ..., soql="SELECT Id FROM Account WHERE Name = 'Acme Corp' LIMIT 1")` → gets AccountId →
> "I'll create a Case with Subject='Billing Issue', Priority='High', AccountId='001Dn00000...'. Should I proceed?"
>
> **User:** Yes
>
> **Model:** `salesforce(action="create", conn_name="sf-prod", object="Case", fields={"Subject": "Billing Issue", "Priority": "High", "AccountId": "001Dn00000...", "Description": "Customer reported..."})`
>
> **Result:** `{"success": true, "id": "500Dn00000...", "object": "Case"}` → audit logged with field names.

### Write (delete)

> **User:** Delete the duplicate contact "John Doe" that was created by mistake.
>
> **Model:** "I found a Contact 'John Doe' (Id: 003Dn00000...). This will permanently delete the record. Should I proceed?"
>
> **User:** Yes, delete it.
>
> **Model:** `salesforce(action="delete", conn_name="sf-prod", object="Contact", record_id="003Dn00000...")`
>
> **Result:** `{"success": true, "id": "003Dn00000...", "object": "Contact", "deleted": true}` → audit logged.

---

## Appendix C — Platform Connector API Reference (per platform)

### Salesforce

| Action | Method | Endpoint |
|---|---|---|
| whoami | GET | `/services/data/{ver}/chatter/users/me` |
| list_objects | GET | `/services/data/{ver}/sobjects` |
| describe | GET | `/services/data/{ver}/sobjects/{object}/describe` |
| query | GET | `/services/data/{ver}/query?q={soql}` |
| create | POST | `/services/data/{ver}/sobjects/{object}` |
| update | PATCH | `/services/data/{ver}/sobjects/{object}/{id}` |
| delete | DELETE | `/services/data/{ver}/sobjects/{object}/{id}` |

### HubSpot (Phase 1)

| Action | Method | Endpoint |
|---|---|---|
| whoami | GET | `/crm/v3/owners/` (first result) |
| list_objects | GET | `/crm/v3/schemas` (object types) |
| describe | GET | `/crm/v3/schemas/{type}` (properties) |
| query | POST | `/crm/v3/objects/{type}/search` (filter DSL) |
| create | POST | `/crm/v3/objects/{type}` |
| update | PATCH | `/crm/v3/objects/{type}/{id}` |
| delete | DELETE | `/crm/v3/objects/{type}/{id}` |

### Zendesk (Phase 1)

| Action | Method | Endpoint |
|---|---|---|
| whoami | GET | `/api/v2/users/me.json` |
| list_objects | (hardcoded) | Ticket, User, Organization, Group (static list) |
| describe | GET | `/api/v2/ticket_fields.json` (for tickets) |
| query | GET | `/api/v2/search.json?query={query}` |
| create | POST | `/api/v2/tickets.json` |
| update | PUT | `/api/v2/tickets/{id}.json` |
| delete | DELETE | `/api/v2/tickets/{id}.json` |

### Stripe (Phase 1)

| Action | Method | Endpoint |
|---|---|---|
| whoami | GET | `/v1/account` |
| list_objects | (hardcoded) | Charge, Customer, Subscription, Invoice, Refund |
| describe | (static) | Field definitions per object (Stripe has no describe endpoint) |
| query | GET | `/v1/{object}?{params}` (e.g., `/v1/charges?customer=cus_...`) |
| create | POST | `/v1/{action}` (e.g., `/v1/refunds` for refund create) |
| update | POST | `/v1/{object}/{id}` (Stripe uses POST for updates) |
| delete | DELETE | `/v1/{object}/{id}` |
