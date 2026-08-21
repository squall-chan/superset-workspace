# Enterprise Workspaces + Access-Management-as-Code for Apache Superset

> Target platform: **Apache Superset 6.1.0** (latest release, 2026-05-13), verified against `apache/superset` `master` (July 2026).
> Goal: bring the Preset-class enterprise capabilities — **workspaces, user access management, and asset management as code** — to the open-source community edition, without forking the core.

---

## 1. Executive Summary

The open-source Superset community edition ships single-tenant permissions (Flask-AppBuilder roles) but has no concept of *workspaces*, no first-class programmatic user-lifecycle API (security CRUD is disabled by default and flagged beta), and no IaC workflow. Preset's commercial offering solves this with a Manager API (`Organization → Teams → Workspaces`) layered on top of the Superset REST API.

This design delivers the equivalent for OSS using the **official Superset 6.x extension system** (`.supx` packages) plus **soft multi-tenancy**:

- **Workspaces** = logical containers (slug-addressable) with their own members, roles, assets, and API-key scopes, enforced by a config-injected custom `SecurityManager` (no fork).
- **User access management as code** = REST API + optional SCIM 2.0 endpoint + a `superset-ws` CLI driven by declarative YAML manifests, with drift detection and CI/CD support.
- **Assets as code** = workspace-scoped import/export of dashboards, charts, datasets, and database connections (reusing Superset's native zip export format), plus ownership mapping.

**Decisions confirmed with stakeholders:**

| # | Decision | Choice |
|---|----------|--------|
| D1 | Isolation model | Soft isolation (logical workspaces, single instance) |
| D2 | Delivery vehicle | Native extension (`.supx`), zero core fork |
| D3 | IaC surface | CLI + YAML manifests |
| D4 | Identity provisioning | API/CLI lifecycle + optional SCIM 2.0 |

---

## 2. Grounding — Verified Superset 6.1.0 Facts

Facts below were verified directly against `apache/superset` on GitHub (master, July 2026; release 6.1.0).

### 2.1 Repo layout (relevant paths)

```
superset/                          # host application (Flask)
  app.py                           # app factory (init_app)
  config.py                        # feature flags, config
  security/manager.py              # SupersetSecurityManager (FAB)
  security/api.py                  # /api/v1/security/* (login, guest tokens, RLS, security groups)
  security/guest_token.py          # GuestToken (embedded SDK auth)
  models/core.py                   # Database, Tag, ..., core SQLAlchemy models
  models/dashboard.py              # Dashboard
  models/slice.py                  # Slice (chart)
  dashboards/api.py                # DashboardRestApi
  charts/api.py                    # ChartRestApi
  datasets/api.py                  # DatasetRestApi
  views/database/views.py          # DatabaseRestApi
  cli/                             # `superset` CLI (import/export dashboards)
  migrations/versions/             # Alembic migrations
superset_core/src/superset_core/   # core packages (extension-facing)
  extensions/                      # extension framework: constants, context, storage (ephemeral/persistent)
  rest_api/api.py                  # base REST API for modules/extensions
  tasks/                           # long-running task framework
  queries/, semantic_layers/, mcp/ # domain packages
superset-frontend/                 # React 18 + antd + @apache-superset/core
superset-extensions-cli/           # scaffolding CLI for extensions
superset-websocket/                # websocket service (async chart data)
superset-embedded-sdk/             # embedded dashboard SDK
```

### 2.2 Extension system (the key enabler)

- Extensions are self-contained **`.supx` packages** (backend Python + frontend TS, Webpack Module Federation). Enabled via `ENABLE_EXTENSIONS` feature flag; registered through `/api/v1/extensions`; metadata stored in the `extensions` table.
- Backend contribution: classes decorated with `@api` imported from the auto-discovered entrypoint → **REST endpoints under the `/extensions/` namespace**.
- Frontend contribution: `views.registerView`, `commands.registerCommand`, menus, editors — executed at module load of `index.tsx`; per-extension isolated context via `extensions.getContext()`.
- Supporting APIs: **Storage API** (`superset_core/extensions/storage` — ephemeral/persistent), **Tasks framework** (`superset_core/tasks`), **MCP integration**.
- The `apache-superset-core` package explicitly exposes **"Security manager customization"** and "API extensions" as extension points → a custom security manager can be shipped *in* the extension and injected via FAB's `CUSTOM_SECURITY_MANAGER` config (documented admin customization point — no fork).
- Extension security stance (upstream docs): extensions run in the same process as the host; no sandboxing yet; treat like any dependency.

### 2.3 Security model (as-is)

- FAB tables: `ab_user`, `ab_role`, `ab_user_role`, `ab_permission`, `ab_view_menu`; asset ownership via `created_by`/`owners`.
- JWT auth: `POST /api/v1/security/login` → access token; API docs at `/swagger/v1`.
- Security CRUD API (`/api/v1/security/users/*`) is **disabled by default** (`FAB_ADD_SECURITY_API`), flagged beta in FAB — unreliable for IaC. FAB PUT is full-replacement: omitting `roles` **clears all role assignments** (critical IaC pitfall).
- RLS exists (`RowLevelSecurity`, `security/api.py`) — per-dataset policies, currently global (not workspace-scoped).
- Auth providers: db, LDAP, OIDC, SAML, remote_user. No SCIM, no user-lifecycle webhooks.

### 2.4 Preset API reference model (commercial parity target)

- Hierarchy: **Organization → Teams → Workspaces** → assets (dashboards/charts/datasets/databases/SQL Lab).
- Manager API (`api.app.preset.io`) for teams/workspaces/users/guest tokens/permissions [beta]; per-workspace proxy to the native Superset REST API. *"The Preset API extends Superset's native REST API… existing Superset API clients work with minimal changes."*
- Workspace attributes: `slug`, `region`, `title`, `hostname`, status (active/**hibernated**).
- Auth: API key → short-lived JWT.
- `preset-cli` (open source, uses the API): `preset-cli --workspaces=<url> superset <command>`, `superset import-ownership $yaml`, `--continue-on-error`.
- Asset export/import: zip bundles with `metadata.yaml` (`type: assets|dashboard|chart|dataset`); API import can overwrite full dependency trees; UI import only overwrites the imported asset.

---

## 3. Requirements

### 3.1 Functional

| ID | Requirement |
|----|-------------|
| F1 | Create/read/update/delete **workspaces** (slug, title, description, status, settings, quotas) via REST API |
| F2 | Manage **workspace membership** (add/remove user, assign role: `viewer`/`editor`/`admin`) |
| F3 | Workspace-scoped **visibility**: members see only their workspace's dashboards/charts/datasets/databases; global (non-workspace) assets visible only to global roles |
| F4 | **User lifecycle as code**: invite, activate, deactivate, update profile, list users — via API and YAML |
| F5 | **Optional SCIM 2.0** endpoint (`/scim/v2/Users`, `/scim/v2/Groups`) for IdP-driven provisioning (Okta, Entra ID, JumpCloud) |
| F6 | **Scoped API keys** (service accounts): per-workspace, read-only or full, expiring |
| F7 | **Assets as code**: export/import dashboards, charts, datasets, databases within workspace context; import with dependency-tree overwrite; ownership mapping |
| F8 | **CLI + YAML manifests**: `apply`, `plan`/`diff`, `export`, `delete`; idempotent; drift detection |
| F9 | **CI/CD**: manifests applied from git (PR → plan, merge → apply), environment promotion (dev/staging/prod workspaces) |
| F10 | **Workspace admin delegation**: workspace admins manage their own members (separation of duties from global admins) |
| F11 | **Audit trail**: who created/updated/deleted workspaces, memberships, roles, assets (workspace-aware) |
| F12 | Optional: workspace **hibernation** (pause; queued queries rejected), guest tokens scoped to a workspace, workspace-scoped RLS policies, teams grouping |

### 3.2 Non-functional

| NFR | Target |
|-----|--------|
| Performance | Workspace filtering adds < 10 ms p95 overhead per API call; list queries use indexed join; membership cached in Redis (TTL 60 s) |
| Scale | 10k users, 500 workspaces, 50k assets per instance; workspace switch < 200 ms |
| Availability | Stateless; no new required infra beyond existing Redis/DB; fails **closed** if membership cache misses DB (not the reverse) |
| Upgradeability | Extension survives core minor/major upgrades via semantic-versioned extension APIs; no core patches |
| Security | TLS everywhere; API keys stored hashed (scrypt, FAB-consistent); SCIM via bearer token; RBAC enforced server-side; audit logging immutable-ish (append-only) |
| Compliance | SCIM 2.0 RFC 7643/7644 shape; audit retention configurable |

### 3.3 Constraints

- **No fork**: must work against stock `apache/superset:6.1.0` image (+ extension installed).
- Extension runs in-process (upstream: no sandboxing) → treat as trusted platform code.
- Cannot modify core models without a fork → workspace↔asset linkage must not require new columns on core tables (use an association table owned by the extension).
- Core REST APIs (`/api/v1/dashboard/*`, etc.) are the compatibility surface for existing clients (Preset parity claim) → workspace scoping must be enforced at the *permission* layer, not by hiding endpoints.

---

## 4. High-Level Architecture

```
┌────────────────────────────────────────────────────────────────────────────┐
│                             Clients                                        │
│  Browser (React SPA)      superset-ws CLI      SCIM IdP      Terraform*    │
└───────────────┬───────────────────┬──────────────────┬────────────────────┘
                │  JWT / session    │  JWT (API key)   │  Bearer (SCIM)
                ▼                   ▼                  ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                 Reverse proxy (nginx / envoy)                              │
│   routes /workspaces/{slug}/...  →  instance (passes X-Workspace header)   │
└───────────────────────────────────┬────────────────────────────────────────┘
                                    ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                        Apache Superset 6.1.0 instance                       │
│                                                                             │
│  ┌──────────────────────────────────────────────────────────────────────┐  │
│  │  Workspace Extension (.supx)  —  superset-workspaces                 │  │
│  │                                                                    │  │
│  │  API layer (/extensions/workspaces, /extensions/users,             │  │
│  │             /scim/v2, /extensions/apikeys, /extensions/audit,      │  │
│  │             /extensions/assets)                                    │  │
│  │  ┌────────────┐ ┌─────────────┐ ┌──────────────┐ ┌──────────────┐  │  │
│  │  │ Workspace  │ │ Membership  │ │ User Life-   │ │ Audit log    │  │  │
│  │  │ Service    │ │ Service     │ │ cycle + SCIM │ │ Service      │  │  │
│  │  └─────┬──────┘ └──────┬──────┘ └──────┬───────┘ └──────┬───────┘  │  │
│  │        │               │               │                │           │  │
│  │  ┌─────▼──────────┐    │          ┌────▼──────┐    ┌────▼────────┐  │  │
│  │  │ Context        │    │          │ API Key   │    │ Sync/Drift  │  │  │
│  │  │ Resolver       │    │          │ Service   │    │ Engine      │  │  │
│  │  │ (X-Workspace)  │    │          └───────────┘    └─────────────┘  │  │
│  │  └─────┬──────────┘    │                                             │  │
│  │  ┌─────▼────────────────▼───────────┐      ┌─────────────────────┐   │  │
│  │  │ SupersetWorkspacesSecurityMgr    │      │ Frontend:           │   │  │
│  │  │ (subclass, CUSTOM_SECURITY_MANAGER│      │  WorkspaceSwitcher, │   │  │
│  │  │  → scoped can_access + get_roles) │      │  Workspace Admin UI,│   │  │
│  │  └───────────────────────────────────┘      │  asset pickers      │   │  │
│  │                                             └──────────┬──────────┘   │  │
│  └─────────────────────────────────────────────────────────┼─────────────┘  │
│                                                            │                │
│  Core services (stock): dashboards/charts/datasets/        │                │
│  databases REST APIs, SQL Lab, reports, RLS, guest tokens  │                │
└────────────────────────────────────────────────────────────┼───────────────┘
                                                             │
        ┌───────────────┬──────────────────┬─────────────────┼───────────────┐
        ▼               ▼                  ▼                 ▼               ▼
  Metadata DB      Redis (cache,      Celery workers     Object store    External
  (PostgreSQL)     membership,        (reports, sync     (export zips,   datasources
  + ws tables      async queries)     tasks)             screenshots)    (50+ engines)
```

**Why this works without a fork:** every integration point is an *officially documented* 6.1.0 mechanism:

1. New API surface → extension `@api` endpoints (namespace `/extensions/`).
2. Enforcement on core endpoints → `CUSTOM_SECURITY_MANAGER` config injection of a subclass shipped by the extension.
3. UI → Module-Federation frontend (registerView/registerCommand) using `@apache-superset/core`.
4. Workspace routing → reverse-proxy path/header convention (no core change).
5. Persistent extension data → extension-owned tables + the extension Storage API; Alembic migrations shipped with the package (documented ops step), or extension storage fallback.

---

## 5. Data Model (extension-owned)

### 5.1 Tables (metadata DB, namespace `ws_`)

```sql
CREATE TABLE ws_workspaces (
  id            INTEGER PRIMARY KEY,
  slug          VARCHAR(128) NOT NULL UNIQUE,     -- URL + header identifier
  title         VARCHAR(255) NOT NULL,
  description   TEXT,
  status        VARCHAR(16)  NOT NULL DEFAULT 'active',  -- active|hibernated
  team_id       INTEGER REFERENCES ws_teams(id),  -- NULL-able (teams optional, F12)
  settings      JSONB NOT NULL DEFAULT '{}',      -- quotas, feature toggles
  created_by_fk INTEGER, updated_by_fk INTEGER,
  created_on    TIMESTAMP, changed_on TIMESTAMP
);

CREATE TABLE ws_teams (                            -- optional grouping (F12)
  id INTEGER PRIMARY KEY, slug VARCHAR(128) NOT NULL UNIQUE,
  title VARCHAR(255) NOT NULL, description TEXT,
  created_on TIMESTAMP, changed_on TIMESTAMP
);

CREATE TABLE ws_memberships (                      -- single source of truth for access
  workspace_id INTEGER NOT NULL REFERENCES ws_workspaces(id) ON DELETE CASCADE,
  user_id      INTEGER NOT NULL REFERENCES ab_user(id) ON DELETE CASCADE,
  role         VARCHAR(16) NOT NULL,               -- viewer | editor | admin
  created_on   TIMESTAMP, changed_on TIMESTAMP,
  PRIMARY KEY (workspace_id, user_id)
);

CREATE TABLE ws_workspace_assets (                 -- linkage, NO core model changes
  workspace_id INTEGER NOT NULL REFERENCES ws_workspaces(id) ON DELETE CASCADE,
  asset_type   VARCHAR(32) NOT NULL,               -- dashboard|chart|dataset|database
  asset_id     INTEGER NOT NULL,                   -- id in core table
  created_on   TIMESTAMP,
  PRIMARY KEY (workspace_id, asset_type, asset_id)
);
CREATE INDEX ix_ws_assets_type_id ON ws_workspace_assets (asset_type, asset_id);

CREATE TABLE ws_api_keys (                         -- service accounts
  id INTEGER PRIMARY KEY, name VARCHAR(128) NOT NULL,
  key_hash    VARCHAR(255) NOT NULL,               -- scrypt
  key_prefix  VARCHAR(16) NOT NULL,                -- 'wsk_' + 8 chars (lookup hint)
  workspace_id INTEGER REFERENCES ws_workspaces(id) ON DELETE CASCADE, -- NULL = org-wide
  user_id    INTEGER NOT NULL REFERENCES ab_user(id) ON DELETE CASCADE,
  scopes     JSONB NOT NULL DEFAULT '["read"]',    -- read|write, endpoint allowlist
  expires_on TIMESTAMP, created_on TIMESTAMP, revoked_on TIMESTAMP NULL
);

CREATE TABLE ws_audit_log (                        -- append-only
  id BIGSERIAL PRIMARY KEY,
  ts TIMESTAMP NOT NULL DEFAULT now(),
  actor_user_id INTEGER, workspace_slug VARCHAR(128),
  action VARCHAR(64) NOT NULL,                     -- ws.create, member.role.change, user.deactivate...
  entity_type VARCHAR(32), entity_id INTEGER,
  before JSONB, after JSONB, ip VARCHAR(45)
);
CREATE INDEX ix_ws_audit_ws_ts ON ws_audit_log (workspace_slug, ts DESC);
```

### 5.2 Rationale

- **`ws_workspace_assets` association table** (instead of adding `workspace_id` FKs to `dashboards`/`slices`/`datasets`/`databases`): zero core-model changes; assets can be shared across workspaces (a "golden" dataset can live in many workspaces) and remain visible globally to global roles. Mirrors Superset's existing `tagged_objects` association pattern (`models/core.py`).
- **Role stored on membership** (denormalized): membership is the single source of truth; FAB roles are derived and auto-synced (see §6.3).
- **API keys hashed, prefix-lookup**: never store raw keys; `key_prefix` enables index lookups without full-scan hash compare (same pattern as GitHub/Stripe).

### 5.3 Migrations

- Ship `alembic/` revisions in the extension package. Ops step documented in the deployment guide: `superset-ws migrate` (runs Alembic against the metadata DB using the same `SQLALCHEMY_DATABASE_URI`). If extension runtime can't run Alembic itself, a small wrapper CLI (part of `superset-ws`) invokes it.
- Fallback for key-value metadata (settings, scopes): extension Storage API (`superset_core/extensions/storage/persistent.py`).

---

## 6. Access Control Design

### 6.1 Workspace context resolution

1. **Routing convention**: reverse proxy maps `https://<instance>/workspaces/{slug}/...` → `https://<instance>/...` and adds header `X-Workspace: {slug}` (works: nginx/envoy/ALB). Direct header use also supported for API clients.
2. **Context resolver** (extension middleware): resolves `X-Workspace` → `ws_workspaces` row (Redis-cached); 404 if missing, 409 if `status = hibernated` (F12), attaches to `g.workspace`.
3. **Global mode**: requests without `X-Workspace` are unscoped — for global admins and backward-compatible clients.

### 6.2 Enforcement model (soft isolation)

- **Workspace-scoped** endpoints (the extension's own API + core endpoints when a workspace header is present): membership check first, then role check.
- **Core endpoints** (`/api/v1/dashboard/*`, `/api/v1/chart/*`, `/api/v1/dataset/*`, `/api/v1/database/*`, `/api/v1/sqllab/*`): scoping happens in `can_access`/`get_user_roles` of the injected security manager:

```python
# superset-workspaces/backend/src/superset_workspaces/security.py
from superset.security.manager import SupersetSecurityManager  # 6.1.0

class SupersetWorkspacesSecurityManager(SupersetSecurityManager):
    """Enforces workspace scoping for core resources."""

    def get_user_roles(self, user):            # membership-derived roles injected
        roles = super().get_user_roles(user)
        for ws in self.get_user_workspaces(user):      # from ws_memberships (cached)
            roles.append(self._workspace_role(ws))    # "[WS:slug]:viewer|editor|admin"
        return roles

    def can_access(self, permission, view_menu, user=None):   # resource-level gate
        # if a workspace context exists (g.workspace), additionally require
        # membership OR the asset be linked via ws_workspace_assets
        if not self._workspace_membership_check(user): return False
        return super().can_access(permission, view_menu, user)

    def scoped_asset_ids(self, asset_type, user): # used by extension API queries
        ...
```

- **List-query scoping**: FAB `ModelRestApi` respects the security manager's `filter_owned_assets`/role-based filtering; the extension also exposes its own filtered list endpoints for assets in a workspace (correct answer for "dashboards in workspace X") via `ws_workspace_assets`.
- **Enforcement order**: authentication (JWT/session) → workspace context → membership (Redis-cached, fallback DB) → role → resource-level `can_access` → ownership (unchanged core behavior).
- **Guarantee**: any path a user can read must pass all of the above; every write in workspace context is audited (F11).

### 6.3 Roles: derived FAB roles, one source of truth

| Membership role | Derived FAB role(s) | Capabilities within workspace |
|-----------------|---------------------|-------------------------------|
| `admin` | `[WS:{slug}]:admin` | everything in workspace + manage members (F10) |
| `editor` | `[WS:{slug}]:editor` | create/edit/delete dashboards, charts, datasets, queries |
| `viewer` | `[WS:{slug}]:viewer` | read-only |
| (global) | existing FAB roles | unaffected; org-wide visibility |

- FAB roles are **auto-synced** from `ws_memberships` by a sync task (task framework, `superset_core/tasks`): membership change → role create/assign/revoke. Idempotent, transactional (sync in the same DB transaction as membership change; async retry for failures).
- **Why derived roles**: FAB permission model stays intact (auditing, `security/api.py` role endpoints still work), and existing Superset API clients see standard roles → Preset parity claim holds.

### 6.4 Authentication & provisioning

- **Interactive users**: existing FAB SSO (OIDC/SAML/LDAP) unchanged; extension never stores passwords.
- **API/service access**: `POST /extensions/auth/token` with API key (`wsk_...`) → scoped JWT (audience `ws:{slug}`, claims: `ws_role`, `scopes`, `exp`). JWT lifetime 15 min (mirrors core).
- **SCIM 2.0** (F5, optional, behind feature flag): `POST /scim/v2/Users`, `PATCH /scim/v2/Users/{id}` (activate/deactivate = `active` attr → FAB user active flag), `DELETE`, `GET /scim/v2/Users`, `Groups` ↔ workspace membership (group → workspace+role mapping table `ws_scim_group_map`). Bearer-token auth (operator-configured static token or OAuth2 client-credentials). SCIM events also write audit log (F11).
- **Pitfall handled**: FAB security API PUT is full-replacement (can clear roles). Our lifecycle endpoints do **targeted PATCH** semantics (`PATCH /extensions/users/{id}` with explicit field ops) and the CLI never issues FAB-style full PUTs.

### 6.5 Workspace-scoped RLS (F12) — implemented (2026-08-05)

Workspace admins manage RLS through the existing host page (Security → Row Level
Security, `RLSRestApi`). The derived `[WS:<slug>]:admin` role carries
`can_read`/`can_write`/`menu_access` on "Row Level Security" (ADR-004 matrix);
`enterprise/workspaces/rls.py` wraps `RLSRestApi` so inside a workspace only
rules owned by that workspace (role-set ⊆ its derived roles) are visible and
editable, role/table pickers are restricted to the workspace's derived roles and
linked datasets, and rule names are stored `[WS:<slug>]: <name>` (globally-unique
column). A `_write_guard` backstop denies RLS writes in picker mode to callers
whose access derives only from `[WS:*]` roles — host admins keep full control.
Core RLS evaluation is untouched (clauses apply per held role; raw SQL Lab
remains RLS-free, matching Preset).

---

## 7. REST API Surface (extension namespace)

All endpoints under `/api/v1/extensions/...` (registered via `@api` decorator per extension framework; `/extensions/` backend namespace). OpenAPI auto-documented; all endpoints JWT-auth (workspace-scoped JWTs for workspace endpoints). Response envelope follows core FAB conventions (`{id, result, message}`).

| Method | Path | Description | F# |
|--------|------|-------------|-----|
| POST/GET/PUT/DELETE | `/extensions/workspaces` | workspace CRUD (slug, title, status, settings, quotas) | F1 |
| POST | `/extensions/workspaces/{slug}/hibernate` | pause workspace | F12 |
| GET | `/extensions/workspaces/{slug}` | detail incl. member count, asset counts | F1 |
| GET | `/extensions/workspaces/{slug}/members` | list members (filter by role) | F2 |
| POST | `/extensions/workspaces/{slug}/members` | invite/add user with role (idempotent upsert) | F2 |
| PATCH | `/extensions/workspaces/{slug}/members/{userId}` | change role | F2, F10 |
| DELETE | `/extensions/workspaces/{slug}/members/{userId}` | remove (revokes derived role) | F2 |
| POST | `/extensions/users` | create (invite) user | F4 |
| PATCH | `/extensions/users/{id}` | update fields incl. `active` (targeted, never clears roles) | F4 |
| GET | `/extensions/users` | list/filter (workspace membership, role, status) | F4 |
| POST | `/extensions/users/{id}/password-reset` | admin reset (db-auth users) | F4 |
| POST | `/extensions/apikeys` | create scoped API key (returns `wsk_` secret once) | F6 |
| GET/DELETE | `/extensions/apikeys` / `.../{id}` | list / revoke | F6 |
| GET | `/extensions/workspaces/{slug}/assets?type=dashboard&q=...` | workspace-scoped asset listing (all 4 types) | F3 |
| GET | `/extensions/workspaces/{slug}/assets/export?type=assets&ids=...` | zip export (core format + ownership map) | F7 |
| POST | `/extensions/workspaces/{slug}/assets/import` | zip import, `overwrite: true` for dependency-tree overwrite | F7 |
| POST | `/extensions/workspaces/{slug}/assets/ownership` | map ownership YAML (preset-cli `import-ownership` parity) | F7 |
| GET | `/extensions/audit?workspace=&action=&actor=` | audit queries | F11 |
| POST | `/extensions/auth/token` | API-key → scoped JWT | — |
| GET | `/extensions/teams` (+CRUD) | teams (optional) | F12 |

Core endpoints remain fully functional; in workspace context they are scoped by the security manager (§6.2). Existing Superset API clients keep working (global mode) — matching Preset's compatibility promise.

---

## 8. Infrastructure as Code — CLI + YAML Manifests

### 8.1 Package: `superset-ws` (Python CLI, published to PyPI)

```
superset-ws
  --url https://superset.example.com  --token wsk_...        # or SUPERSET_WS_URL/TOKEN env
  --workspace staging                  # target workspace context (header)
  plan    --file manifests/            # dry-run: compute diff vs server state, exit 0/2
  apply   --file manifests/            # idempotent apply in dependency order
  diff    --file manifests/ --workspace staging              # quick output
  export  --workspace staging --out manifests/               # server → YAML (drift remediation)
  delete  --resource user:jdoe --file manifests/
  sync-roles                             # rebuild derived FAB roles (repair)
  migrate                                # run extension Alembic migrations
  import-ownership --file ownership.yaml # preset-cli parity
```

### 8.2 Manifest format (declarative YAML)

```yaml
# manifests/workspaces.yaml
version: 1
workspaces:
  - slug: prod-finance
    title: Finance Production
    status: active
    members:
      - email: alice@corp.com
        role: admin
      - email: bob@corp.com
        role: viewer
    settings:
      quotas: {dashboards: 500, datasets: 200}

# manifests/users.yaml
users:
  - email: carol@corp.com
    first_name: Carol
    last_name: Chen
    active: true
    roles: ["[WS:prod-finance]:viewer"]   # explicit FAB roles OR via workspace membership

# manifests/assets.yaml
assets:
  - type: dashboard
    file: dashboards/finance-overview.zip      # export zips (native format)
    workspace: prod-finance
    overwrite: true
  - type: dataset
    file: datasets/revenue.yaml                # dataset-level YAML (columns, metrics)
    workspace: prod-finance
```

JSON Schema validation (`schemas/`) fails fast on malformed manifests; `plan` exits non-zero on drift so CI can gate PRs.

### 8.3 Drift detection & sync engine

1. `superset-ws plan` fetches server state (`GET /extensions/...` per resource), builds a **resource graph** keyed by immutable handles (email, slug), compares to manifests.
2. **Dependency-ordered apply**: users → workspaces → memberships/roles → databases → datasets → charts → dashboards (assets reference datasets; dashboards reference charts — reuse core import/export to materialize).
3. Idempotency: every create is an upsert keyed by handle; role changes are PATCH (never full-replace) to avoid the FAB role-clearing trap.
4. **State file** `manifests/state.yaml` (last-applied snapshot) alongside the git repo → `plan` = manifest − (server ⊕ state) reconciliation; hand-edits of state are detected and flagged.
5. Concurrency: apply runs inside an advisory lock (Postgres `pg_advisory_lock` on `ws:sync`) so two pipelines never race; retries with backoff for task-queue operations.

### 8.4 CI/CD reference (GitHub Actions)

```yaml
on:
  pull_request:    jobs: plan   -> superset-ws plan --file manifests/staging/   (gate)
  push: main       jobs: apply  -> superset-ws apply --file manifests/prod/
                                   superset-ws sync-roles
  schedule: daily  jobs: drift  -> superset-ws diff --workspace prod (Slack alert on drift)
```

Environment promotion: same manifest, different `--workspace` (dev → staging → prod) — the multi-workspace pattern from Preset docs, native to this design.

---

## 9. Frontend (Module-Federation extension)

- **Entry `index.tsx`** registers via `@apache-superset/core`: `views.registerView` (Workspace Admin console, Workspace switcher), `commands.registerCommand` (Create workspace, Invite member, Assign role, Hibernate).
- **Workspace switcher** in the top nav: sets the `X-Workspace` header on subsequent API calls (fetch interceptor) and prefixes asset URLs with `/workspaces/{slug}`.
- **Workspace Admin UI**: members table (role dropdown, invite by email), API keys panel (scopes/expiry), asset inventory with export/import, audit viewer, RLS policy editor.
- **Embedding (F12)**: workspace-scoped guest tokens via `POST /api/v1/security/guest_token/` with workspace claim; compatible with `superset-embedded-sdk`.
- All UI components use extension-compatible components from `@apache-superset/core/components`.

---

## 10. Key Decisions (ADRs)

### ADR-001: Soft isolation over per-instance workspaces

- **Option A (rejected)**: Preset-style physical isolation — separate Superset install per workspace. Strongest isolation; requires control-plane orchestrator, fleet of instances, cross-workspace asset sync; ops cost orders of magnitude higher; contradicts "community edition" operating model.
- **Option B (chosen)**: logical workspaces in one instance (Azure APIM federation pattern). Single metadata DB, shared compute, low cost; isolation is RBAC + RLS + context-scoping, not sandboxing.
- **Residual risk**: RBAC misconfiguration can leak assets across workspaces → mitigated by (a) single enforcement path (security manager), (b) membership caching fails-closed, (c) weekly `drift` CI job re-asserts scoping invariants (test: user in wsA cannot read wsB asset), (d) optional hard-isolation escape hatch (promote workspace to dedicated instance via export/import) for regulated tenants.

### ADR-002: Native extension over fork

- Fork gives total control but perpetual rebase cost across 6.x releases; the 6.1.0 extension framework already exposes the needed points (REST under `/extensions/`, frontend registration, storage, tasks, **security-manager customization**). Chosen: `.supx` extension; `CUSTOM_SECURITY_MANAGER` config injection (documented FAB/Superset admin customization point).
- If upstream adds new extension points later (sandboxing), the extension automatically benefits; code stays in a separate repo with independent release cadence (upstream recommendation).

### ADR-003: Association table instead of core-column FKs

- Adding `workspace_id` to core models = fork (constraint). Association table (`ws_workspace_assets`) keeps core untouched, supports asset sharing across workspaces, and mirrors Superset's `tagged_objects` precedent. Cost: one join for scoping; mitigated by `ix_ws_assets_type_id` index and cached membership.
- Alternative considered: extension Storage API (key-value) — insufficient for relational membership/audit queries.

### ADR-004: Derived FAB roles, membership as source of truth

- Storing roles only in FAB (status quo) loses workspace semantics; storing everything in custom tables but bypassing FAB breaks core permission machinery. Chosen: membership table authoritative → FAB roles derived and auto-synced. Keeps `security/api.py`, auditing, and all core API compatibility; enables F10 delegation without global-admin powers.

### ADR-005: CLI + YAML first; Terraform deferred

- preset-cli precedent + lower build cost than a Terraform provider; a future `terraform-provider-superset-workspaces` (Phase 6) wraps the same REST API — no design change required (API is the contract, mirroring Preset's "API is the source of truth" stance).

### ADR-006: Targeted PATCH over FAB full-PUT

- FAB security API's full-replacement PUT silently clears roles (verified pitfall in current FAB). All lifecycle writes use PATCH semantics; CLI state engine enforces this (see §8.3). This is a correctness decision, not preference.

### ADR-007: SCIM optional (feature flag)

- Native SCIM is absent from OSS and Preset does not advertise it either; enterprise IdPs (Okta/Entra) expect it. Build as opt-in endpoint with static bearer auth; Groups↔workspace mapping table. Deferred if SSO + API lifecycle is sufficient (decision D4 allows both).

### ADR-008: Teams hierarchy deferred (F12)

- Preset's Organization→Team→Workspace adds a grouping level with marginal early value; `ws_teams` schema exists, API + UI come in Phase 5. Keeps Phase 1-4 surface smaller.

### ADR-009: Implicit RLS ownership via derived-role set (F12)

Rule → workspace ownership is derived, not stored: a rule belongs to workspace W
iff every attached role is one of W's derived roles
(`[WS:<slug>]:viewer|editor|admin`). No mapping table or migration; host
evaluation is untouched because derived roles are the only connective tissue.
Cost: a host admin attaching a derived role to a global rule makes it
workspace-visible (documented); rules with mixed/empty role sets are host-owned
and invisible in workspace mode. Spec:
`docs/superpowers/specs/2026-08-05-workspace-rls-design.md`.

---

## 11. Phased Implementation Plan

Team assumption: 2 backend, 1 frontend, 1 DevOps. Each phase ends with tests green and a tagged release.

### Phase 0 — Foundation (2 wks)

- Scaffold extension via `superset-extensions-cli` (`.supx` skeleton, Module Federation config, `@api` wiring).
- Migrations: `ws_workspaces`, `ws_memberships`, `ws_workspace_assets`, `ws_audit_log`; `superset-ws migrate`.
- Context resolver middleware (X-Workspace → `g.workspace`, Redis cache).
- Acceptance: extension loads on stock `apache/superset:6.1.0` with `ENABLE_EXTENSIONS=True`; `/api/v1/extensions` lists it; smoke tests in docker-compose.

### Phase 1 — Workspaces + scoped RBAC (4 wks)

- Workspace CRUD API + hibernation flag; membership API (invite/role change/remove).
- `SupersetWorkspacesSecurityManager` (ADR-004) + derived-role sync task (idempotent, transactionally consistent).
- Scoped asset listing via `ws_workspace_assets`; core endpoint scoping (dashboard/chart/dataset/database).
- Frontend: Workspace switcher + Admin console (members).
- Tests: per-workspace isolation matrix (user A × workspace B × resource C × action D) — the core security test suite (see §12).

### Phase 2 — User lifecycle + SCIM (3 wks)

- `/extensions/users` CRUD with PATCH semantics; invite/activate/deactivate; password reset for db-auth.
- SCIM 2.0 (`/scim/v2/Users`, `/scim/v2/Groups`, bearer auth, feature-flagged) + `ws_scim_group_map`.
- Frontend: user management screens.

### Phase 3 — Assets as code (3 wks)

- Workspace-scoped export/import (native zip format, `metadata.yaml`), `overwrite` semantics (full dependency-tree like Preset API vs single-asset like Preset UI — both modes).
- Ownership import (`import-ownership` parity).
- Frontend: asset inventory + export/import UI.

### Phase 4 — CLI + manifests + CI/CD (4 wks)

- `superset-ws` (plan/apply/diff/export/delete), JSON Schemas, resource graph + dependency ordering, advisory lock, state file.
- GitHub Actions examples; drift cron; Slack alerting.
- Docs: operator guide, IaC guide, security model.

### Phase 5 — Enterprise extras (3 wks)

- API keys with scopes + workspace-scoped JWTs; audit queries + retention.
- Workspace-scoped guest tokens (embedded SDK parity); workspace-scoped RLS editor; teams API/UI; hibernation enforcement; quotas.
- Perf pass: index audit, membership cache tuning, load test (10k users / 500 ws).

### Phase 6 — Optional scale-out (as needed)

- `terraform-provider-superset-workspaces` wrapping the same API; MCP tools for workspaces (extension MCP integration); hard-isolation promotion tooling (export → dedicated instance).

### Repository layout (extension)

```
superset-workspaces/
  backend/src/superset_workspaces/
    models.py  api/{workspaces,members,users,scim,apikeys,assets,audit,auth}.py
    security.py  context.py  permissions.py  sync/engine.py  tasks.py  schemas.py
    alembic/versions/
  frontend/src/{index.tsx, components/, views/, commands/}
  cli/src/superset_ws/{main.py, plan.py, apply.py, state.py, export.py}
  schemas/{workspaces.yaml.json, users.yaml.json, assets.yaml.json}
  .supx build output
```

---

## 12. Testing & Verification

- **Isolation matrix (must-pass, CI)**: for every pair (workspace A, workspace B) × (viewer/editor/admin/none) × (dashboard/chart/dataset/database): user in A must not read/write assets of B through (1) extension API, (2) core API with `X-Workspace: B`, (3) core API global mode (admin-only), (4) SQL Lab on B's datasources, (5) embedded/guest-token path.
- **Idempotency**: run `apply` twice → zero diff; membership/role reconciliation after manual FAB tampering (`sync-roles` restores truth).
- **Role-clearing regression test**: lifecycle PATCH must never reduce unrelated roles (ADR-006).
- **Upgrade test**: extension runs against stock image `6.1.0`; re-run matrix after each core release.
- **SCIM conformance**: basic RFC 7643/7644 test suite (create, patch active=false → login blocked, group→workspace mapping).
- **Perf**: p95 API latency with 500 workspaces / 50k assets; membership cache hit ratio > 99%; index scan plans reviewed.
- **Chaos**: Redis down → fails closed (no membership → no access), DB down → 503s with cache fallback for reads; sync task retry/backoff.

---

## 13. Security Considerations

- Secrets: API keys hashed (scrypt), never logged; tokens short-lived; `wsk_` prefix for detection; revocation endpoint + periodic expiry sweep.
- SCIM endpoint: bearer-token auth, TLS-only, rate-limited (infra), audit every provisioning event.
- Least privilege: global admin ≠ workspace admin (F10 separation of duties); extension API key scopes enforced in middleware, not just UI.
- Audit log append-only; retention configurable; no PII beyond email/name (align with corporate policy).
- Extension trust: in-process execution (upstream doc) — vendor security review, signed `.supx`, pin extension version in images (same as dependencies).
- Input validation on slugs (regex `[a-z0-9-]{1,63}`) to prevent header injection via proxy; normalize `X-Workspace` case.
- SSRF/database safety unchanged from core (`analytics_db_safety`, `db_engine_specs` safety checks remain active for workspace datasources).

---

## 14. Failure Modes & Operations

| Failure | Impact | Mitigation |
|---------|--------|------------|
| Membership cache stale | Transient wrong role visibility | TTL 60 s; fails closed; `sync-roles` repair command |
| Redis down | All workspace ops blocked (fails closed) | Cache optional layer: fallback to DB with degraded latency; alerts |
| Metadata DB down | Full outage (core too) | Standard Superset HA (managed Postgres, backups); Alembic migrations run with `--before-upgrade` backup |
| Sync task failure mid-apply | Partial apply | Advisory lock + transactional per-resource apply + state file; `plan` shows residual drift; retry |
| SCIM IdP desync | Users out of sync | Drift cron + reconcile job (`export` vs IdP report) |
| Extension incompatible with next core release | Workspace endpoints fail | Semver-pinned extension; upgrade test in CI (§12); feature flag off = core works normally (extension must degrade gracefully, global mode unaffected) |
| Hibernated workspace receives traffic | Queries rejected | 409 at context resolver + proxy can 503 on `status` (status endpoint) |

---

## 15. Risks & Mitigations

| Risk | Severity | Mitigation |
|------|----------|------------|
| Extension framework API still maturing (6.x) | Medium | Build behind `ENABLE_EXTENSIONS`; keep extension thin, core-pinned, semver-contract tests; monitor upstream SIPs (sandboxing, more extension points) |
| `CUSTOM_SECURITY_MANAGER` injection semantics shift across minor versions | Medium | Subclass only documented override points; an integration-test matrix per minor release; drift job asserts invariants |
| Soft isolation misconfiguration leaks cross-workspace | High | Single enforcement path, isolation matrix in CI, fails-closed cache, weekly drift audit, optional hard-isolation promotion |
| FAB PUT role-clearing traps | High | PATCH-only lifecycle; regression tests; CLI never emits full-replace (ADR-006) |
| SCIM scope creep | Low | Feature-flagged, minimal RFC subset, Groups mapped to memberships only |
| Operator complexity (proxy routing, migrations) | Medium | `superset-ws` wraps migrations; docker-compose/helm reference configs; docs as part of Phase 4 |
| Performance degradation from per-request scoping | Medium | Cached membership + indexed association join (< 10 ms p95 target), load-tested in Phase 5 |

---

## 16. Open Questions / Next Steps

1. Decide target deployment stack (docker-compose vs Helm/K8s) → drives proxy config and ops docs.
2. Confirm SSO provider for interactive auth (OIDC/SAML) — orthogonal to this design but needed for end-to-end demo.
3. Set upstream SIP monitoring (sandboxing, extension API stability) as a recurring task.
4. If Terraform standardization is mandated, add Phase 6 provider early.
5. Demo roadmap: Phase 0-1 → "workspaces + member management via API" proof; Phase 4 → full IaC story.

## 17. Phase 0 Status (implementation log)

Phase 0 (extension scaffold + data layer + lifecycle API skeleton) is **implemented and unit-tested** in `superset-workspaces/`:

| Component | Status | Where |
|---|---|---|
| Extension scaffold (`.supx` metadata, backend/frontend/CLI packages) | Done | `extension.json`, `backend/`, `frontend/`, `cli/` |
| Data layer: `ws_teams`, `ws_workspaces`, `ws_memberships`, `ws_workspace_assets`, `ws_audit_log` | Done | `backend/src/enterprise/workspaces/models.py` |
| DAOs (Workspace / Membership / AuditLog) with host-session hook | Done | `backend/src/enterprise/workspaces/daos.py` |
| `X-Workspace` context resolver (400/404/409, TTL cache, `g.workspace`) | Done | `backend/src/enterprise/workspaces/context.py` |
| Alembic migration chain (`alembic_version_ws` version table) | Done, verified against SQLite | `backend/src/enterprise/workspaces/alembic/` |
| Workspace lifecycle REST API (`@api`, FAB `protect`/`safe`, audit writes, cache invalidation) | Done | `backend/src/enterprise/workspaces/api/workspaces.py` |
| `superset-ws` CLI (migrate + workspaces group) | Done, smoke-tested | `cli/src/superset_ws/` |
| Tests | 52 passing (49 backend + 3 CLI) | `backend/tests/`, `cli/tests/` |
| Frontend workspace switcher UI | **Deferred to Phase 1** | `frontend/src/index.tsx` (scaffold panel only) |
| Docker smoke test (`apache/superset:6.1.0` + `ENABLE_EXTENSIONS`) | **Done — full CRUD + audit verified live** | `superset-workspaces/dev/` |

Notable implementation facts:

- The `@api` decorator from `superset_core.rest_api.decorators` raises `NotImplementedError` outside the host; tests stub it in `backend/tests/conftest.py`.
- The package `enterprise.workspaces` is import-safe (models only); registration (API endpoints, context hook) lives in `entrypoint.py`, which the host imports at startup. This lets the CLI's `migrate` run without a host.
- FAB 5.2.2 facts learned during implementation: `response_404()` takes no arguments (use `self.response(404, message=...)`); `Model`/`Base` come from `flask_appbuilder.models.sqla`; `AppBuilder(app, db.session)` requires an app context.
- Models keep plain integer `ab_user.id` references (no FK constraint) so the extension never depends on the host schema during DDL; `ws_memberships.user_id` follows the same rule.
- SQLite quirks handled for tests: `PRAGMA foreign_keys=ON` per connection (cascades) and `BigInteger` PK → `Integer` variant (autoincrement).
- pip resolves `file:../backend` dependencies relative to the current working directory — install the CLI with `pip install -e .` from `cli/` (backend installed as editable first).
- `superset-ws` script dir (`...\AppData\Roaming\Python\Python314\Scripts`) is not on `PATH` on this machine; use `python -m superset_ws` or add it to `PATH`.

Host-side facts learned in the Docker smoke test (`dev/docker-compose.smoke.yml`, port 8089, SQLite metadata DB):

- Extension discovery: config `EXTENSIONS_PATH` (a directory scanned for `*.supx`; there is **no** env var — set it in `superset_config.py`, mounted to `/app/pythonpath`), gated by feature flag `ENABLE_EXTENSIONS` (env `SUPERSET_FEATURE_ENABLE_EXTENSIONS=True`).
- The host loads `.supx` fully in memory (no unzip, no pip install): `manifest.json` + `frontend/dist/*` (served via `/api/v1/extensions/<publisher>/<name>/<file>`) + `backend/src/*` (via a `sys.meta_path` in-memory importer — tracebacks show `supx://enterprise.workspaces/...`). Loading happens in `SupersetAppInitializer.init_extensions()` → `discover_and_load_extensions()`; the backend entrypoint is `eager_import`-ed inside `extension_context`.
- `@api`-decorated APIs are mounted at **`/extensions/<publisher>/<name>/...`** (confirmed via OpenAPI at `/api/v1/_openapi`; our routes: `/extensions/enterprise/workspaces/` + `/{slug}`).
- The host's `db.create_all()` runs before extension models are imported, so `ws_*` tables are **not** auto-created — the entrypoint now creates missing `ws_*` tables at import (`_ensure_ws_tables()`, idempotent `checkfirst` on the host-replaced `get_session` bind). Alembic (`superset-ws migrate`) remains the production upgrade path.
- The 6.1.0 image's default CMD (`entrypoints/run-server.sh`) **no longer bootstraps the DB**; wrap `/app/docker/docker-init.sh` (db upgrade + admin + roles) then run-server (see `dev/run-smoke.sh`).
- Single-file bind mounts on Docker Desktop for Windows can appear as empty directories — mount a directory containing the `.supx` instead.
- Verified live end-to-end: create → get → hibernate → reactivate+rename → delete → 404; audit trail rows `workspace.create/update/update/delete` present in `ws_audit_log`.
- The pip-installed `apache-superset-core` shim has **no** extension loader (host-only); `superset-extensions` CLI commands (`validate`/`build`/`bundle`) fail on Windows at the `npm` check because `npm` is a `.cmd` shim — patched installed `cli.py` with a `_npm_cmd()` helper that routes through `cmd /c` (upstream bug; revisit on reinstall). Run `bundle` in-process (`python -c "...app.main(['bundle', '-o', ...])"`) since the console-script exe loses stderr.

Next: Phase 1 (members API + derived FAB role sync + workspace switcher UI) and the Docker smoke test for the packaged `.supx` bundle.

## 18. Phase 1 Status (implementation log)

Phase 1 (members API + derived FAB role sync + workspace switcher UI) is **implemented, unit-tested, and live-verified** in `superset-workspaces/`:

| Component | Status | Where |
|---|---|---|
| Membership schemas (`MembershipCreate`/`Update`/`Get`, `role` validated against `MembershipRole.ALL`, default `viewer`) | Done | `backend/src/enterprise/workspaces/schemas.py` |
| Membership DAO (upsert / delete / list_for_user / list_page / get_by_id) | Done | `backend/src/enterprise/workspaces/daos.py` |
| Derived FAB role sync (ADR-004): `sync_user` / `sync_workspace` / `sync_all` + `resolve_user_id` / `get_user_info` | Done | `backend/src/enterprise/workspaces/security.py` |
| Members REST API: GET list (`?workspace_slug=`), POST (idempotent upsert by username), PATCH role, DELETE; 400/404/409; audit + immediate `sync_user` on every write | Done | `backend/src/enterprise/workspaces/api/members.py` |
| `Membership.workspace` ORM relationship (needed by sync + serialization; host `ab_user` still referenced by plain int only) | Done | `backend/src/enterprise/workspaces/models.py` |
| Tests: 33 new (14 security + 19 members) — total **91 passing (86 backend + 5 CLI)** | Done | `backend/tests/test_security.py`, `backend/tests/test_members_api.py`, `backend/tests/test_entrypoint_nav.py`, `cli/tests/test_cli.py` |
| Workspace switcher UI (panel at `sqllab.panels`, commands, `X-Workspace` fetch interceptor) | Done, live-verified | `frontend/src/{index.tsx,api.ts,store.ts,components/WorkspacesPanel.tsx}` |
| CLI `members` group (`list <slug>` / `add <slug> <user> --role` / `role <id> <role>` / `remove <id>`, role choice validated, remove confirms) | Done, live-verified | `cli/src/superset_ws/main.py` |
| Top-level "Workspaces" navigation item (first-class sibling of Dashboards/Charts/Datasets/SQL, links to SQL Lab where the panel lives) | Done, live-verified | `backend/src/enterprise/workspaces/entrypoint.py` (`register_top_level_nav`) |

Notable Phase 1 facts:

- `security.py` is import-safe and lazily imports `flask_appbuilder.security.sqla.models` (`Role`/`User`); `sync_user` keeps every non-derived role (`Admin`, `Gamma`, custom) and replaces only the derived subset (`[WS:` prefix), so idempotency is judged on the derived subset alone.
- `sync_all()` also sweeps users holding derived roles with no membership row (deleted memberships never re-synced).
- Members API routes: `/extensions/enterprise/workspaces/members` (GET/POST), `.../members/<id>` (PATCH/DELETE); mounted via the same `@api` decorator; `resource_name = "workspaces"` keeps the FAB harness base in sync with the host mounting.
- Membership writes to hibernated workspaces are rejected (409) to match workspace lifecycle semantics.
- The backend package must be installed **editable** (`pip install -e .`) for new modules (`security.py`, `api/members.py`) to resolve — a regular install freezes a copy in site-packages.
- **Live-verified in Docker (rebuilt `.supx` bundle, `superset-ws-smoke` container, port 8089)**: host users created via `/api/v1/security/users/` (note: trailing slash required, 308 otherwise); member add → FAB role `[WS:demo]:editor` appears in `/api/v1/security/roles/`; role PATCH → derived role swapped; member DELETE → derived role removed from the user while their base role stays and they can still authenticate. Guards confirmed live: unknown username 404, hibernated workspace 409.
- Host routing fact (important): the host mounts **every** API of an extension at the same base — `/extensions/<publisher>/<name>/...` — regardless of class (`resource_name` is only meaningful in the FAB harness). Two APIs of one extension therefore share the base path and must differentiate by static route segments; a `/<slug>` rule on one API would swallow `members/<id>` on the other. The members API uses `members` and `members/<int:id>` (static segments win over dynamic rules in Werkzeug routing).
- **Frontend host contract** (from the host SPA bundle): the host loads `remoteEntry` as a script, calls `window[moduleFederationName].init(shareScope)` then `container.get("./index")()` — the exposed `./index` module's **side effects** perform the registration (the trailing call itself may throw harmlessly when the module exports an object; host logs `Failed to initialize extension` on error). The `@apache-superset/core` stub types (`views.registerView(id, location, provider)`, `commands.registerCommand`, `menus.registerMenuItem`) match the host's real module (`window.superset`).
- **Frontend live-verified in browser**: panel tab "Workspaces" appears in the SQL Lab south pane (`sqllab.panels` location; rendered as an antd tab alongside Results/Query history with `forceRender`); workspace list loads from the extension API; members auto-load for the auto-selected (first active) workspace; add-member and role change round-trip through the API; switching workspace persists `ws.current` in localStorage and the fetch interceptor attaches **`X-Workspace`** to same-origin API calls (verified on the wire). Two frontend bugs found during browser verification and fixed: (1) members were only fetched on explicit selection, not on mount/auto-selection — now driven by a `useEffect` on the resolved `selected` workspace; (2) the interceptor only matched absolute URLs while the app calls `fetch` with relative paths — now resolved via `new URL(url, location.origin)`.
- **CLI `members` group live-verified**: `superset-ws members list demo` → tabular members; `members add demo alice --role editor` → idempotent upsert echoing membership id; `members remove <id>` → interactive confirmation then DELETE. Works against the running host via `SUPERSET_WS_URL`/`SUPERSET_WS_TOKEN`.
- **Transient 404 episode (post-deploy, root cause not fully pinned)**: after deploying the first frontend bundle, live requests to extension routes returned routing-level 404s for several minutes while `/api/v1/_openapi` and an in-process URL-map probe showed the routes registered; the server recovered without intervention and all smoke checks then passed consistently across container restarts. Hypothesis: a race between the per-request extension discovery/eager-import (`init_extensions`, which swallows import exceptions via `print`) and the worker's URL map during gunicorn boot. If 404s recur post-deploy, restart the container; if persistent, capture the untimestamped `print(ex)` output from `init_extensions` in `docker logs` and verify the worker's URL map differs from a fresh `create_app()` probe.
- **Nav placement verdict (workspaces is a "layer above" Dashboards/Charts/Datasets)**: the host's extension **view** system only exposes SQL Lab-scoped locations (`sqllab.editor/html/leftSidebar/panels/queryHistory/results/rightSidebar/statusBar` — verified exhaustive in the SPA chunk), and the `menus` registry is only consumed by SQL Lab panel toolbars; there is **no frontend extension API for top-level navigation**. The top nav is instead **server-rendered FAB menu data** (`menu_data` → `appbuilder.menu.get_data()` in host `superset/views/base.py`, injected into the SPA bootstrap), and the nav component renders a top-level menu item with a `url` as a plain link (`<a href>`; verified in the nav component source). The extension therefore injects the top-level item **at load time**: `register_top_level_nav()` in `entrypoint.py` calls `appbuilder.add_link("Workspaces", href="/sqllab/", ...)` — safe because extensions load inside `init_app_in_ctx` after `configure_fab()`/`init_views()` have built the FAB menu, and soft-fails (traceback to stderr, extension still boots) if the host internals change. Live-verified: the top nav now shows a first-class `Workspaces` item next to Dashboards/Charts/Datasets/SQL, and clicking it lands in SQL Lab where the panel tab is. Caveat: the panel *UI* still physically renders in SQL Lab (only location the host offers), so the nav link is `/sqllab/`; a host enhancement (a non-SQL-Lab view location or extension-contributed SPA route) would be needed to move the UI itself out.

### 18.1 Phase 1.5: Workspace Containers (implementation log)

Phase 1.5 (workspace-scoped visibility F3 + workspace-as-container model) is **implemented, unit-tested, and live-verified** in `superset-workspaces/`. The workspace-as-container model supersedes the §18 nav-placement verdict: the top-level "Workspaces" item now links to the **console** at `/workspaces/` instead of SQL Lab, and the SQL Lab panel is gone.

| Component | Status | Where |
|---|---|---|
| Context model: `X-Workspace` header → `g.workspace`; no header + FAB Admin → **global**; no header + other → **picker** mode | Done | `backend/src/enterprise/workspaces/context.py`, `scoping.py` (`resolve_context`) |
| Read scoping: wraps host access filters (`DashboardAccessFilter`, `ChartFilter`, `DatasourceFilter`, `DatabaseFilter`, `SavedQueryFilter`), runs the original filter first then intersects with workspace-linked asset ids | Done | `backend/src/enterprise/workspaces/scoping.py` (`install_read_scoping`) |
| Write guard: 403 for disallowed writes/creates in picker/workspace modes (viewer denied; POST auto-links; PATCH/DELETE require linked asset) | Done | `backend/src/enterprise/workspaces/scoping.py` (`_write_guard`, `decide_write`) |
| SQL Lab execution guard: 403 unless database is linked to the active workspace | Done | `backend/src/enterprise/workspaces/scoping.py` (`decide_execute`) |
| SQL Lab database bootstrap scoping (only linked DBs listed) | Done | `backend/src/enterprise/workspaces/scoping.py` (`install_sqllab_scoping`) |
| Nav hiding: picker mode hides host categories (Dashboards/Charts/Datasets/SQL Lab) driven by the `ws_current` cookie | Done | `backend/src/enterprise/workspaces/nav.py` |
| Console at `/workspaces/` (settings, members, assets link/unlink) | Done | `backend/src/enterprise/workspaces/` (console views/APIs) |
| Asset link/unlink sharing semantics (`ws_workspace_assets`; `assets/link` POST `{id, type}`) | Done, live-verified | `backend/src/enterprise/workspaces/api/assets.py` |
| Tests | 122 passing (117 backend + 5 CLI) | `backend/tests/`, `cli/tests/` |

Context model facts (documented for `docs/architecture.md` §16 reference):

- Frontend persists the active workspace in `localStorage ws.current`; the fetch interceptor attaches `X-Workspace` to same-origin API calls; the resolver populates `g.workspace` (TTL-cached by slug). Global mode is represented by `GLOBAL_WORKSPACE = "__global__"` — the frontend sends **no header** for it (`X-Workspace: global` correctly 404s).
- The nav hiding uses the **`ws_current` cookie** (set alongside `ws.current` on switch); server mode resolution only ever reads the header.
- Picker mode (authenticated, no header, non-global): host reads return empty lists and writes are 403 — a user must select a workspace first.

Notable Phase 1.5 facts:

- **Two bugs found live and fixed**: (1) `context.py` cached the detached ORM instance instead of the workspace id (fixed in commit `59d30c0` — reload via DAO per request); (2) the sqllab execute guard compared `request.path` with a trailing-slash form, but Flask normalizes paths without the trailing slash, so the branch never matched — fixed by comparing the slash-less form (commit `387d5c0`, regression test `test_sqllab_execute_guard_path_variants`).
- **Intersect-by-design**: read scoping only narrows host access (original filter first, then workspace-linked intersection); a Gamma viewer without host-level access to a linked asset sees nothing — workspaces never widen access.
- **Live-verified matrix (smoke container, port 8089)**: dashboard create in beta → 201 + auto-link, beta list 1 / global list 1; global dashboard invisible to beta PATCH (404 fail-closed); sqllab execute non-linked 403 → link → 200; viewer 403 write/execute; editor create/delete round-trip in beta; picker mode empty reads + 403 writes (via raw API client — the SPA's fetch interceptor injects `X-Workspace`, so page-level probes always run in workspace mode); nav hides categories in picker mode, shows them with `ws_current=beta`.
- **Members API shape**: `/extensions/enterprise/workspaces/members?workspace_slug=<slug>` (GET/POST `{workspace_slug, username, role}`), not `/<slug>/members`.
- **CLI regression**: `superset-ws --url <base> --token <JWT> members list <slug>` works against the running host (bearer JWT from `/api/v1/security/login`).
- Smoke-only config: `dev/superset_config.py` sets `PREVENT_UNSAFE_DB_CONNECTIONS = False` so SQLite can be used as a test datasource.

### 18.2 Phase 2: Workspace Instance Model (implementation log)

Phase 2 removes the Phase 1.5 "global mode" entirely and adopts the
Preset-style instance model: the console at `/workspaces/` is the **only**
layer; the host SPA is the *instance* UI that renders content only once a
workspace is active. Implemented, unit-tested, and live-verified on the smoke
container (port 8089).

| Component | Status | Where |
|---|---|---|
| Context model: `X-Workspace` header → `g.workspace`; no header → **picker** mode (global mode deleted) | Done | `backend/src/enterprise/workspaces/scoping.py` (`resolve_context`, `is_admin_user`) |
| Read scoping: workspace mode = linked assets only (membership replaces host owner-visibility); picker/non-member = empty | Done | `backend/src/enterprise/workspaces/scoping.py` (`apply_workspace_scoping`) |
| Write guard: 403 in picker mode; viewer denied; POST auto-links; PATCH/DELETE require linked asset | Done | `backend/src/enterprise/workspaces/scoping.py` (`decide_write`) |
| SQL Lab execute guard: 403 unless database linked; viewer always denied | Done | `backend/src/enterprise/workspaces/scoping.py` (`decide_execute`) |
| Derived-role capability injection: editor/admin get `WRITE_PAIRS + SQL_LAB_PAIRS` (full `SQLLAB_ONLY_PERMISSIONS` mirror), viewer gets `VIEWER_PAIRS`; `sync_user` heals permissions | Done | `backend/src/enterprise/workspaces/security.py` |
| Nav rules: picker hides all host categories + any "Workspaces" item; workspace shows original tabs; viewer hides SQL Lab; non-member hides all | Done | `backend/src/enterprise/workspaces/nav.py` |
| Instance shell: host pages without a workspace redirect to `/workspaces/`; "Back to workspaces" button in host header clears workspace + returns to console | Done | `frontend/src/instance.ts` |
| Superuser semantics: FAB `Admin` = workspace superuser (role `admin` in any workspace, no membership row); `/me` lists every workspace for superusers | Done | `backend/src/enterprise/workspaces/api/workspaces.py` (`_serialize_me`) |
| Post-login landing: after login (302 to the default `/superset/welcome/`) the user is sent to the console picker at `/workspaces/?login=1` and any stale `ws_current` cookie is cleared; deep-link `next` targets are preserved; the console forces picker view and clears `localStorage ws.current` on the marker | Done | `backend/src/enterprise/workspaces/scoping.py` (`_login_redirect_to_picker`); `frontend/console/App.tsx` |
| Settings items workspace-scoped: `css_template`/`theme`/`annotation_layer` joined the linked-asset set — view-function wraps (`settings.py`, RLS-style linked-id filtering) + `_write_guard`/`_auto_link`; editor/admin write, viewer read-only (no `menu_access`) | Done | `backend/src/enterprise/workspaces/settings.py`, `scoping.py`, `security.py` |
| Picker mode hides Settings items (CSS Templates/Themes/Annotation Layers/RLS/Databases) for derived-only callers; host admins keep them; RLS Security-menu fix (`menu_access` "Security" for derived admins) | Done | `backend/src/enterprise/workspaces/nav.py`, `security.py` |
| Tests | 191 backend passing | `backend/tests/` |
| Teams + LDAP provisioning | Done, live-verified against a real LDAP directory | declarative `teams.yaml` manifest + `superset-ws teams apply` convergence (`--apply`/`--confirm`, dry-run default) + `groups check` drift; LDAP lifecycle sync (`superset-ws ldap-sync` + login hook) in `backend/src/enterprise/workspaces/ldap.py`; derived `[WS:*]` role reconciliation; manual memberships (`source=manual`) survive syncs |

Phase 2 facts:

- **Capability matrix**: editor/admin derived roles mirror Superset's
  `SQLLAB_ONLY_PERMISSIONS` (menu_access for SQL Lab/SQL Editor/Saved
  Queries/Query Search, the SQLLab REST API set, TabState/TableSchema views)
  plus `WRITE_PAIRS`; viewers get read-only pairs only. The per-workspace
  hard-scoping still confines everything to the active workspace.
- **SQL Lab visibility bug found live**: the initial `SQL_LAB_PAIRS`
  (`can_sqllab/Superset` only) was insufficient — Gamma users could not see
  the SQL Lab menu item (`menu_access/SQL Lab`) nor call the SQLLab API
  (`can_execute_sql_query/SQLLab` etc.). Fixed by mirroring the full
  `SQLLAB_ONLY_PERMISSIONS` set (commit `33d0770`). Also fixed a duplicate
  pair (`can_write/SavedQuery`) which caused a UNIQUE constraint failure in
  `ab_permission_view_role` on re-sync — `_canonical_permissions` now dedupes.
- **Live-verified matrix (smoke container, port 8089, users `admin`/`wseditor`/`wsviewer`)**: gate redirects to console without a workspace; admin superuser picker lists all workspaces with role admin; editor sees SQL Lab and executes `SELECT 1` on the linked db (200); editor creates/deletes dashboards (201 auto-linked / 200); viewer has SQL Lab hidden, POST dashboard 403, execute 403, empty reads without workspace; back button clears workspace + cookie; CLI `members list beta` regression green; console create + auto-enter works. All 14 rows passed.
- **Nav note**: the host header nav renders the SQL Lab item as an ant-menu
  submenu (li), not a `button`/`a` — smoke probes must query
  `.ant-menu-submenu-title` too.
- The `ws_current` cookie (set alongside `localStorage ws.current` on every
  context switch) is the server-side nav signal; `setCurrentWorkspace(null)`
  clears it (`Max-Age=0`).


