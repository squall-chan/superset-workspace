# Workspaces Extension for Apache Superset

**Author: Squall Chen** — designed, built, and maintained by Squall Chen.

A multi-tenant workspace layer for Apache Superset 6.1.0, shipped as a self-contained
extension (`.supx` bundle). No fork, no patched Superset source: the extension loads
into the stock image through Superset's native extension runtime and enforces
workspace isolation in-process (Flask hooks + runtime wrapping of host classes).

Every user starts at a **workspace picker**. Entering a workspace turns Superset into
an *instance* scoped to that workspace: dashboards, charts, datasets and SQL Lab only
see the assets linked to the workspace, and every write is checked against the
user's role in that workspace.

---

## 1. Roles

| Role | Meaning |
|---|---|
| **Super admin** | A Superset FAB `Admin` user. Workspace *superuser*: sees every workspace (role `admin` in all of them, no membership row needed), can create workspaces and assign any member (including workspace admins) to any workspace. |
| **Workspace admin** | A user with the `admin` role in a specific workspace (`[WS:<slug>]:admin`). Manages that workspace's members, settings and asset links, plus full editor abilities. |
| **Editor** | A user with the `editor` role in a workspace (`[WS:<slug>]:editor`). Creates and edits dashboards/charts/datasets, uses SQL Lab, but cannot manage members or workspace settings. |
| **Viewer** | A user with the `viewer` role in a workspace (`[WS:<slug>]:viewer`). Read-only: sees only workspace-linked assets, cannot write, SQL Lab hidden. |

### Capability matrix (per workspace)

| Capability | Super admin | Workspace admin | Editor | Viewer |
|---|---|---|---|---|
| See all workspaces / create workspaces | yes (role `admin` everywhere) | own memberships only | own memberships only | own memberships only |
| Open a workspace (instance UI) | any | own | own | own |
| Add/remove members, assign roles | any workspace | own workspace only | — | — |
| Edit title/description, delete workspace | any workspace | own workspace only | — | — |
| Link/unlink assets (share across workspaces) | yes | own workspace only | — | — |
| Create/edit/delete dashboards, charts, datasets | yes | yes | yes | — |
| SQL Lab (execute on linked databases) | yes | yes | yes | hidden / 403 |
| Read dashboards/charts/datasets | any workspace | workspace-linked only | workspace-linked only | workspace-linked only |
| Create a workspace card | yes | — | — | — |

Super admin ≠ automatic membership: a FAB `Admin` can enter any workspace, but
workspace content is still listed through membership, so super admins see everything
they are allowed to see without needing a membership row.

---

## 2. User journeys

### 2.1 Super admin (FAB Admin) — create a workspace and assign a workspace admin

1. **Log in** (`admin` / password). The login flow redirects straight to the
   workspace selection page (`/workspaces/`); any stale workspace context from a
   previous browser session is cleared.
2. **Picker**: every workspace is listed with role `admin` (superuser view).
3. Click **Create workspace**; enter a slug and title (e.g. `acme` / "Acme Corp").
   The workspace is created, the picker refreshes and you are dropped into it.
4. Open the new workspace's **Workspace settings** (picker card **⋮ → Manage**,
   see 2.5). In the **Members** tab: **Add member** → pick a username and the
   role `admin` (or `editor` / `viewer`). The member's derived FAB role
   (`[WS:acme]:admin`) is created and synced immediately — the workspace admin
   can log in and administer the workspace right away.
5. Return to dashboards via **Open workspace** in the console header. The
   workspace admin can now run journey 2.2 independently; you retain access to
   every workspace's Workspace settings (members, assets, settings).

### 2.2 Workspace admin — run the workspace

1. **Log in** → redirected to the picker; only workspaces you belong to are shown
   (e.g. "Demo Workspace", role `admin`).
2. Click the workspace card → instance UI with the original Superset nav
   (Dashboards / Charts / Datasets / SQL) plus a **Back to workspaces** button
   and the workspace name shown in the header next to the Superset logo
   (Preset-style; resolved from `/me`, so renames are reflected on reload).
3. Open **Workspace settings** (see 2.5) from the picker card menu
   (**⋮ → Manage**, admin-only). Administer members, assets and settings, then
   return to dashboards with **Open workspace**.
4. Work as an editor too: create dashboards (auto-linked to the workspace), use
   SQL Lab on linked databases, edit content.

### 2.3 Editor — build content inside a workspace

1. **Log in** → picker → open the workspace card.
2. **+ Dashboard** opens the standard Superset editor; the new dashboard is
   **auto-linked** to the active workspace (same for charts/datasets created via
   the API, and for dashboards imported through the import dialog).
3. Everything in the instance is workspace-scoped: lists show only linked assets;
   creating, editing, deleting and SQL Lab are allowed; PATCH/DELETE on an
   unlinked asset fails closed (404/403).
4. No access to Workspace settings: the **⋮ → Manage** menu item and the
   Members/Assets/Settings tabs are admin-only.

### 2.4 Viewer — consume dashboards

1. **Log in** → picker → open the workspace card (only their own workspaces).
2. Sees exactly the workspace-linked dashboards/charts/datasets; can open and
   explore them, download exports.
3. No write path: `POST /api/v1/dashboard/` → 403, execute SQL → 403, SQL Lab menu
   item hidden. No Workspace settings access.

### 2.5 Workspace settings (admin panel)

The admin panel is the console page with the workspace active, reached only from
the picker card menu: hover the **⋮** on the workspace card → **Manage**
(admin-only; super admins see it for every workspace, workspace admins only for
their own). The header offers **Open workspace** (back to the instance UI) and
**Back to workspaces** (clears the workspace → picker). Three tabs:

| Tab | What it does |
|---|---|
| **Members** | List members (username/email/role). **Add member** assigns a user a role (`admin`/`editor`/`viewer`); the username must exactly match an existing Superset user (create users in Superset's user management first — an unknown username is rejected with an error toast). Adding an existing member updates their role; roles can also be changed inline and members removed. Every write synchronously syncs the derived FAB role (`[WS:<slug>]:<role>`), so access changes apply immediately. |
| **Assets** | Inventory of dashboards/charts/datasets linked to the workspace; **link/unlink** shares assets across workspaces (e.g. a dashboard from another workspace). |
| **Settings** | Edit workspace title/description; **delete** the workspace (members and asset links are removed with it — the dashboards themselves are not deleted). |

### 2.6 Row level security (workspace-scoped)

Workspace admins manage the RLS rules that apply inside their workspace from the
host's **Security → Row Level Security** page (the item appears in their Manage
menu). Everything is scoped to the active workspace:

- only rules whose roles are all derived from this workspace
  (`[WS:<slug>]:viewer|editor|admin`) are listed, viewable, editable, or deletable;
- rule names are stored as `[WS:<slug>]: <name>` — the prefix keeps the shared
  instance's globally-unique names unique across workspaces;
- the role picker offers only the workspace's three roles and the table picker
  only datasets linked to the workspace;
- outside a workspace (picker mode) only real host admins keep RLS access — a
  workspace admin's RLS permission never reaches the global rule list.

Edits replace the rule: an update must send the full `roles` and `tables` sets
(omitting them is rejected), and only rules owned by the active workspace can
be edited or deleted.

Semantics: evaluation is Superset's own (Regular filters apply to the listed
roles; Base filters to everyone except the listed roles). Because rules attach
to workspace-derived roles, they only ever affect that workspace's members, and
rules from multiple workspaces only ever restrict data further, never widen it.
As in Superset/Preset, RLS is not applied to raw SQL Lab queries.

**Live smoke users** (compose setup): `admin`/`admin` (super admin), `wsdemo`/`wsdemo`
(demo workspace admin), `wseditor`/`wseditor` (beta editor), `wsviewer`/`wsviewer`
(beta viewer).

### 2.7 Settings items are workspace-scoped

Inside a workspace, the Settings menu's **CSS Templates**, **Themes** and
**Annotation Layers** (and Databases) belong to the active workspace:

- created objects are automatically linked to the workspace and only listed
  inside it (cross-workspace sharing by explicit link, like assets);
- editors and admins can create/edit; viewers are read-only (they see
  annotation data rendered on charts, but no Settings menu items);
- in picker mode these items are hidden unless the caller has host-level
  access (FAB Admin or a host role with the permission) — a workspace role
  alone never reaches instance-wide settings;
- the host *active theme* flag stays global; RLS management is covered in
  §2.6.

### 2.8 Teams and LDAP-driven user management

Teams group workspaces (Preset-style) and the user lifecycle is automated
through LDAP group membership — IT's only actions are editing department
membership and the fixed `superset-*` role groups.

**Group model (v2, fixed vocabulary):**

- **Department groups** (`cn=hr`, `cn=finance`, `cn=retail`, ...) are declared
  per team in the manifest (`ldap_org_group`). Membership in a department
  group scopes the user to that team and its declared workspaces. A
  department group carries no role meaning.
- **Superset groups** are a small fixed, manifest-owned vocabulary mapping
  DN → role, applied to every workspace of every department the user belongs to:

  | Group | Role | Grants |
  |---|---|---|
  | `cn=superset-viewer` | viewer | Read-only access to the user's department workspaces |
  | `cn=superset-editor` | editor | Read + create/edit dashboards and charts in the user's department workspaces |
  | `cn=superset-ws-admin` | admin | Workspace admin + team admin (create workspaces under their departments) |

  Roles resolve with precedence **admin > editor > viewer**: a user holding
  several superset groups gets the highest. The role applies uniformly to all
  of the user's department workspaces (no per-workspace or per-team LDAP
  overrides in v2).
- **Deny-by-default gate:** a user must hold *both* a department group
  (scope) and a superset group (role) to receive any membership. A
  department-only user gets zero memberships — no workspace access at all.

**Declarative teams (GitOps):** teams exist only in a version-controlled
`teams.yaml` manifest (`version: 2`):

```yaml
version: 2
superset_groups:
  - group_dn: cn=superset-viewer,ou=groups,dc=example,dc=com
    role: viewer
  - group_dn: cn=superset-editor,ou=groups,dc=example,dc=com
    role: editor
  - group_dn: cn=superset-ws-admin,ou=groups,dc=example,dc=com
    role: admin
teams:
  hr:
    title: HR
    description: HR department
    ldap_org_group: cn=hr,ou=groups,dc=example,dc=com
    workspaces:
      - hr-selfservice
  finance:
    title: Finance
    description: Finance department
    ldap_org_group: cn=finance,ou=groups,dc=example,dc=com
    workspaces:
      - finance-reporting
      - finance-ops
```

`superset-ws teams apply` converges Superset to the manifest
(create/update/retire; dry-run by default, `--apply` to commit, `--confirm`
for retirement) and hydrates the LDAP group map (department rows + global
`superset_groups` rows); `superset-ws groups check` reports drift.

**LDAP lifecycle:** a user's LDAP group membership drives membership:
department group → team membership; held superset group → the role on every
workspace of those teams. `superset-ws ldap-sync` (cron, default 15 min)
reconciles: onboard (auto-provision), role change, transfer (revoke old +
grant new), offboard (revoke all + deactivate the account). A login hook
syncs the logging-in user immediately. Manual memberships (`source=manual`,
added in the members UI) always survive LDAP syncs and still override the
LDAP role at read time.

**Migration note (v1 → v2):** the v1 per-team role groups
(`cn=<team>-viewer|editor|admin`), the per-team `default_workspace_role` and
the per-workspace override groups (`cn=ws-<slug>-<role>`) are retired. The
live directory must delete the old groups (see `dev/ldap-3teams-migration.ldif`)
and create the three `superset-*` groups with the equivalent members; the
manifest drops `role_groups`/`default_workspace_role`/`ldap_groups` (v1
manifests are rejected). After apply + sync, roles converge automatically.

**Notes (product decisions):**

- `default_workspace_role` is a *manual-baseline-only* field: the teams API
  still accepts it, but `superset-ws teams apply` resets it to `None` on the
  next GitOps run (the manifest is the single source of truth) — a value set
  via the API only affects workspaces created before the next apply.
- Deactivation asymmetry is intended: a user removed from *all* superset
  groups is deactivated (cannot log in) as offboarding, while a
  never-provisioned department-only user CAN log in with an empty picker
  (deny-by-default gate). Removing a user from one superset group but keeping
  another never deactivates (role change only).

**Journeys:**
1. New department: IT adds the team block to teams.yaml (PR) + creates the
   LDAP groups → apply + sync → team, declared workspaces and members all
   exist before first login.
2. Hire/transfer/offboard: IT edits LDAP group memberships only (department
   group + superset group) → the next sync (≤15 min) or login applies
   everything.
3. Team admin: creates ad-hoc workspaces (members auto-provisioned from the
   department), manual exceptions; never touches LDAP.

**Production LDAP notes (learned live):** users need a host base role —
set `AUTH_USER_REGISTRATION_ROLE = "Gamma"` (the extension scopes Gamma's
broad perms to the active workspace; a Public-only base 403s every read).
Keep `AUTH_ROLES_SYNC_AT_LOGIN = False` — FAB's role-sync-at-login replaces
the whole role set and wipes the derived `[WS:*]` roles (the extension's
own login hook reconciles them). Host-admin promotion (break-glass) is a
manual FAB role grant — `AUTH_ROLES_MAPPING` is not applied at login (see the
`AUTH_ROLES_SYNC_AT_LOGIN` note), so granting `cn=superset-admins` requires a
manual role grant to take effect. LDAP groups must never be left empty
(`groupOfUniqueNames` requires `uniqueMember`). FAB's LDAP auth needs the
`python-ldap` package (the smoke image compiles it on start).

---

## 3. Architecture

```
                        ┌─────────────────────────────────────────────┐
                        │             Browser                         │
                        │                                             │
                        │   Host SPA (instance UI)   Console app      │
                        │   ┌──────────────────┐    ┌──────────────┐  │
                        │   │ instance.ts      │    │ /workspaces/ │  │
                        │   │ gate + back btn  │    │ picker       │  │
                        │   └────────┬─────────┘    │ members      │  │
                        │            │ ws.current   │ assets       │  │
                        │            │ localStorage │ settings     │  │
                        └────────────┼──────────────┼──────────────┘──┘
                                     │ ws_current   │
                                     │ cookie       │
┌────────────────────────────────────┼──────────────┼───────────────────────┐
│  apache/superset:6.1.0             ▼              ▼                       │
│                                                                           │
│  ┌──────────────────────────── extension runtime (native) ─────────────┐ │
│  │  EXTENSIONS_PATH scans *.supx  ·  ENABLE_EXTENSIONS flag            │ │
│  └─────────────────────────────────────────────────────────────────────┘ │
│            │ loads bundle                                                 │
│            ▼                                                              │
│  enterprise.workspaces (bundle: backend/ + frontend/dist/)                │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │ entrypoint.py   — import-time wiring (idempotent, fail-soft)       │  │
│  │  • register_scoping()       hooks + enforcement                    │  │
│  │  • install_nav_wrapper()    nav hiding per mode                    │  │
│  │  • register_console()       GET /workspaces/                       │  │
│  │  • _ensure_ws_tables()      create ws_* tables                     │  │
│  │                                                                     │  │
│  │ context.py    — X-Workspace header → g.workspace                    │  │
│  │ scoping.py    — read scope · write guard · SQL Lab guard ·          │  │
│  │                 auto-link · import link · login → picker redirect  │  │
│  │ security.py   — derived roles [WS:<slug>]:<role> + capability pairs │  │
│  │ nav.py        — host nav: picker hides all, viewer hides SQL Lab    │  │
│  │ console.py    — full-page console (picker / admin tabs)             │  │
│  │ api/          — workspaces · members · assets REST                  │  │
│  │ daos.py       — WorkspaceDAO / MembershipDAO / WorkspaceAssetDAO    │  │
│  │ models.py     — ws_* tables (FAB Base)                              │  │
│  │ alembic/      — versioned migrations (alembic_version_ws)           │  │
│  └────────────────────────────────────────────────────────────────────┘  │
│            │                                                              │
│  ┌─────────▼─────────────────────────────────────────────────────────┐  │
│  │ Metadata DB (ws_workspaces, ws_memberships, ws_workspace_assets,  │  │
│  │  ws_teams, ws_audit_log)      + FAB role/permission tables        │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└───────────────────────────────────────────────────────────────────────────┘
```

### 3.1 Runtime integration (no source changes to the base image)

Everything is wired at import time or via Flask hooks — no file in the base image
is modified:

- **before/after request hooks** — context resolution (`X-Workspace` header →
  `g.workspace`), write guard, REST auto-link, server-side create link, post-login
  redirect to the picker.
- **Runtime wraps (monkeypatching, in-memory)** — the dashboard import command
  (`ImportDashboardsCommand.run`), the read/list DAO paths, SQL Lab execute, and
  the host nav rendering.
- **Registered routes/blueprints** — console page at `GET /workspaces/`, REST APIs
  under `/extensions/enterprise/workspaces/`, console assets at
  `/extensions/enterprise/workspaces/console.{js,css}` (extension-owned, auth-only —
  the host's `/api/v1/extensions/...` static endpoint is `@protect()`-gated on the
  `Extensions` permission, which LDAP-provisioned `Public` users lack).
- **DB, not files** — `ws_*` tables are created idempotently at import (or via the
  bundled Alembic chain); no filesystem writes.

### 3.2 Context model

| Layer | Mechanism |
|---|---|
| SPA state | `localStorage.ws.current` (current slug or absent = picker mode) |
| Server-side signal | `ws_current` cookie, kept in sync by the SPA (`SameSite=Lax`) |
| API context | `X-Workspace: <slug>` header injected by the SPA fetch interceptor → `g.workspace` |
| No workspace | **Picker mode**: host lists are empty, host nav hidden, writes 403 |

### 3.3 Enforcement

- **Read scoping** — in workspace mode, reads return only assets linked to the
  active workspace (membership replaces host owner-visibility); picker mode and
  non-members get empty lists.
- **Write guard** — 403 in picker mode; viewers denied; `POST` creates are
  auto-linked; `PATCH`/`DELETE` fail closed unless the asset is linked.
- **SQL Lab guard** — 403 unless the database is linked to the active workspace;
  viewers always denied.
- **Admin gating** — workspace mutations (PATCH/DELETE, members, asset
  link/unlink) require `workspace_role() == admin` or the FAB Admin superuser
  fallback.
- **Derived roles** — membership writes synchronously create/sync
  `[WS:<slug>]:<role>` FAB roles carrying the capability pairs
  (`WRITE_PAIRS + SQL_LAB_PAIRS` for editor/admin, `VIEWER_PAIRS` for viewer,
  mirroring Superset's `SQLLAB_ONLY_PERMISSIONS` for SQL Lab access).

### 3.4 Data model

| Table | Purpose |
|---|---|
| `ws_workspaces` | slug (unique), title, description, status, timestamps |
| `ws_memberships` | workspace × user × role (`admin`/`editor`/`viewer`) |
| `ws_workspace_assets` | workspace × asset type (`dashboard`/`chart`/`dataset`) × asset id |
| `ws_teams` | team grouping (reserved) |
| `ws_audit_log` | audit trail of workspace/membership/asset changes |

---

## 4. Building the extension

Prerequisites: Python 3.10+ with the `superset_extensions_cli` package, Node.js
for the frontend build, and the Python deps used by the extension (the bundle
ships the package source; the host image supplies Superset/FAB runtime deps).

```bash
# 1. Backend tests (from superset-workspaces/backend)
PYTHONPATH=src python -m pytest tests -q

# 2. Bundle: validation → frontend build (console + host module-federation
#    remote) → backend sync → manifest → .supx
python -c "from superset_extensions_cli.cli import app; app.main(['bundle'])"
```

Output: `workspaces-0.1.0.supx` in the project root, containing

- `manifest.json`
- `backend/src/enterprise/workspaces/**` — the extension package + Alembic migrations
- `frontend/dist/` — compiled `console.js`/`console.css` and the `remoteEntry.js`
  module-federation remote the host SPA loads

Other CLI commands: `validate` (manifest/consistency check), `build` (frontend
only), `dev` (watch mode), `init` (scaffold).

---

## 5. Building a custom image with the official Apache Superset image

The base image is used **as-is**; the only workspace-specific artifacts baked in
are the compiled `.supx` bundle and a minimal config file.

### 5.1 Dockerfile

```dockerfile
FROM apache/superset:6.1.0

USER root
COPY workspaces-0.1.0.supx /app/extensions/
COPY superset_config.py /app/pythonpath/superset_config.py
USER superset

# Native extension runtime flag (feature flag exists in the 6.1.0 image)
ENV SUPERSET_FEATURE_ENABLE_EXTENSIONS=True
# Generate a strong value for production:
ENV SUPERSET_SECRET_KEY=change-me-to-a-random-secret
```

`superset_config.py` (mounted/copied to `/app/pythonpath`):

```python
EXTENSIONS_PATH = "/app/extensions"
PREVENT_UNSAFE_DB_CONNECTIONS = False  # optional: allow SQL Lab on non-allowlisted DBs
```

Bootstrapping (DB init + admin user) is unchanged from stock Superset: run
`docker-init.sh` (or the image's own entrypoint) on first start. The extension
creates its `ws_*` tables automatically at import; for versioned production
upgrades use the bundled Alembic chain (`superset-ws migrate`).

### 5.2 Compose alternative (dev/smoke)

```yaml
services:
  superset:
    image: apache/superset:6.1.0
    command: ["sh", "/app/run-smoke.sh"]   # docker-init.sh + run-server.sh
    environment:
      SUPERSET_FEATURE_ENABLE_EXTENSIONS: "True"
      SUPERSET_SECRET_KEY: "your-secret"
    ports:
      - "8089:8088"
    volumes:
      - ./superset_config.py:/app/pythonpath/superset_config.py:ro
      - ./extensions:/app/extensions:ro   # drop workspaces-0.1.0.supx here
```

### 5.3 Verification

```bash
# After startup:
curl -s http://localhost:8089/health          # 200
curl -s http://localhost:8089/api/v1/extensions/   # lists enterprise.workspaces
# Log in as a super admin (bootstrap admin/admin):
#   /login → /workspaces/  (post-login redirect lands on the picker)
```

---

## 6. Extension API reference

| Endpoint | Purpose | Gating |
|---|---|---|
| `GET /extensions/enterprise/workspaces/workspaces` | list visible workspaces (paginated, `per_page`/`count`) | membership or superuser |
| `GET /extensions/enterprise/workspaces/me` | current user's context (workspaces + role/status/created_on) | authenticated |
| `POST /extensions/enterprise/workspaces/workspaces` | create workspace | authenticated |
| `PATCH/DELETE /extensions/enterprise/workspaces/workspaces/<slug>` | update/delete workspace | workspace admin / superuser |
| `GET/POST /extensions/enterprise/workspaces/members` | list / add members (role assignment) | list: admin; POST: admin |
| `PATCH/DELETE /extensions/enterprise/workspaces/members/<id>` | change role / remove member | workspace admin |
| `GET/POST/DELETE /extensions/enterprise/workspaces/assets` | inventory / link / unlink assets | list: member; mutations: admin |
| `GET /workspaces/` | console page (picker / admin tabs) | authenticated |
| `GET /extensions/enterprise/workspaces/console.js` | console bundle (JS) | authenticated |
| `GET /extensions/enterprise/workspaces/console.css` | console bundle (CSS) | authenticated |

## 7. License

Apache License 2.0 (extension code carries the standard Apache header; the base
image remains the official `apache/superset:6.1.0` distribution).

---

## 8. Author

**Squall Chen** is the author and maintainer of this project. All architecture,
design decisions, implementation, testing, and documentation in this repository
were authored by Squall Chen. For questions, feedback, or feature requests, please
reach out to Squall Chen.
