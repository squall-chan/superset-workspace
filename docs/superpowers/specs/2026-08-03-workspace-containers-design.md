# Workspace Containers — Design (Phase 1.5)

Date: 2026-08-03
Status: Implemented (Phase 1.5)

## Background

The workspaces extension (`superset-workspaces/`) implements the multi-tenant
model from `docs/architecture.md`: workspaces are logical containers with
members, roles and assets; assets are linked via the `ws_workspace_assets`
association table (ADR-003); access is derived from `ws_memberships` into FAB
roles `[WS:<slug>]:<role>` (ADR-004).

Phase 1 delivered: workspace CRUD + members API, derived role sync, a
SQL Lab panel (switcher/members UI), a CLI `members` group, and a top-level
"Workspaces" nav item. **It did not implement F3 (workspace-scoped
visibility) or the workspace-as-container model** — the nav item was a sibling
of Dashboards/Charts/Datasets/SQL and all host assets stayed global.

This phase completes the intended architecture:

- **Context model**: an active workspace is a per-browser context
  (`localStorage ws.current` → `X-Workspace` header → `g.workspace`). A new
  admin-only **Global** context sees everything. With **no context** the app is
  in **picker mode**.
- **Hard scope** (chosen "a + i"): with a workspace active, dashboards, charts,
  datasets, databases and saved queries are scoped to assets linked to that
  workspace; SQL Lab datasources and query execution are scoped too; assets
  not linked to the active workspace are invisible (404 on detail, absent from
  lists, 403 on writes).
- **Asset lifecycle** (chosen "b + yes"): assets created inside a workspace are
  auto-linked to it; assets can be shared across workspaces via an explicit
  link action; membership roles are enforced (viewer read-only, editor+ writes,
  admin manages assets/membership).
- **Console** (chosen "b"): a self-contained full-page app served by the
  extension at `/workspaces/`, replacing the SQL Lab panel as the workspace UI.

## Non-goals (deferred to later phases)

Asset export/import, SCIM, API keys, quotas, teams UI, guest tokens,
hibernation enforcement, RLS editor. No core fork, no host config changes, no
host SPA/routing changes.

## Architecture

### 1. Enforcement layer (backend, registered at extension load)

The host funnels list/detail queries through per-resource `*AccessFilter`
classes (e.g. `superset/dashboards/filters.py:DashboardAccessFilter`,
referenced by each API's `base_filters`). Writes and creates do not.

Registered hooks (all fail-soft with `traceback.print_exc()` like
`register_top_level_nav`; pinned to host 6.1.0 internals, documented):

1. **Read scoping** — wrap `apply(query, value)` of the access-filter classes
   for: dashboard, chart, dataset, database, saved query. After the original
   filter runs, apply context scoping:
   - workspace active → intersect `query` with asset ids linked to the
     workspace (`ws_workspace_assets`); no match → empty result.
   - no context (picker mode) → empty result for non-global users.
   - Global context → leave the original result untouched.
2. **Write guard** — `before_request` on
   `PATCH|DELETE /api/v1/{dashboard|chart|dataset|database|saved_query}/<pk>`:
   403 unless the asset is linked to the active workspace (or Global context)
   and the member's role permits (viewer → 403 on any write). Also gates
   `POST /api/v1/{resource}/` **creates**: no context + non-global user → 403
   (assets can only be created inside a workspace or in Global context). This
   closes the host's "+" quick-create menu (hardcoded in the host frontend,
   not hideable from an extension) — non-admins in picker mode cannot create
   global assets.
3. **Create auto-link** — `after_request` on `POST /api/v1/{resource}/`: parse
   the created `id` from the response body and insert a `ws_workspace_assets`
   row for the active workspace (no context → no link). Non-2xx or parse
   failure → skip silently.
4. **SQL Lab scoping** — wrap the SQL Lab datasource-list and saved-query
   filters; guard query execution (`POST /api/v1/sqllab/execute`) by resolving
   the database id against workspace linkage.
5. **Membership/role resolution** — reuse the Phase 1 resolver + membership
   DAO; add a cached `membership_role(workspace, user)` helper. Global access
   = user holds a global role (Admin by default; constant).

### 2. Context model & navigation

- `ws.current` values: `null` (picker), `"__global__"` (admin-only Global
  context), or a workspace slug. The fetch interceptor (Phase 1) maps
  `__global__` → no `X-Workspace` header.
- **Nav**: wrap `flask_appbuilder.menu.Menu.get_data` (monkeypatched once at
  load): in picker mode filter out the server-driven host top-level categories
  (Dashboards/Charts/Datasets/SQL) so the nav shows only **Workspaces**; in
  workspace/Global context show everything (lists are scoped server-side).
  The host's "+" quick-create menu is hardcoded in the host frontend bundle
  and cannot be hidden; asset creation outside a workspace context is gated by
  the write guard instead (§1.2). Menu data is computed per request, so a
  context switch is applied on the next page load; the console performs a full
  reload on switch.
- The "Workspaces" nav item (`register_top_level_nav`, Phase 1.1) now links to
  `/workspaces/` (the console) instead of `/sqllab/`.

### 3. Console (full page)

- Extension-registered Flask route `GET /workspaces/` (`login_required`,
  `/workspaces/<path:...>` 404) serving an HTML template + a **standalone**
  React/antd bundle shipped inside the `.supx` (own webpack entry; no Module
  Federation, no `window.superset`, no host chunks).
- Page layout:
  - **Picker mode**: my workspaces (membership), create workspace (creator
    becomes admin), Global entry (admins only).
  - **In-workspace**: header with workspace title + context switcher; tabs:
    - **Members** — ported from the Phase 1 panel (list/add/role/remove).
    - **Assets** — inventory by type (from extension API); search-and-link
      global assets; unlink (sharing = linking to multiple workspaces).
      Link/unlink admin-gated.
    - **Settings** — rename, description, hibernate, delete.
- Context switch → persist `ws.current` → `window.location.reload()` (the host
  SPA and console both read the same localStorage key).
- The SQL Lab panel registration (`sqllab.panels` view) is removed; commands
  stay registered (no-op safe).

### 4. API surface (extension)

| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/workspaces/{slug}/assets?type=` | workspace asset inventory | member |
| GET | `/workspaces/{slug}/assets/available?type=&q=` | search global assets for linking (queries core tables directly) | admin |
| POST | `/workspaces/{slug}/assets/link` `{type, id}` | link asset into workspace (share) | admin |
| DELETE | `/workspaces/{slug}/assets/link` `{type, id}` | unlink asset from workspace | admin |

Existing endpoints (workspaces CRUD, members) unchanged.

### 5. Data flow (auto-link on create)

POST `/api/v1/dashboard/` (X-Workspace: acme)
→ host creates dashboard → `after_request` reads `{"id": 42}` → inserts
`ws_workspace_assets(workspace_id=acme, type="dashboard", asset_id=42)`.
Subsequent list/detail reads in acme see it; in other contexts it is
invisible until shared.

### 6. Error handling

- 404 for assets invisible in the current context (filters apply to detail
  reads via `_base_filters`).
- 403 for: writes to unlinked assets, viewer-role writes, link/unlink by
  non-admin, non-admin Global context.
- 400/404/409 from the existing context resolver unchanged.
- Hook registration failures log a traceback and leave the extension running
  (host boot never breaks).

### 7. Testing

- **Isolation matrix (unit, in-memory harness — extended)**: for each resource
  type (dashboard/chart/dataset/database/saved query): list in wsA shows only
  wsA-linked; wsA member cannot read/list wsB assets; picker mode (no context)
  yields empty lists; Global context (admin) unfiltered; detail read of
  unlinked asset → 404; PATCH/DELETE unlinked → 403; viewer write → 403;
  editor write → ok; POST auto-links; link/unlink role-gated (admin).
- Nav wrapper: picker mode hides host categories; workspace context shows all.
- Console: Playwright browser verification (picker, create, members, assets
  link/unlink, settings, Global entry) against the smoke container.
- Full suite stays green (91 tests + new ones).

### 8. Risks & mitigations

- Host internals pinned to 6.1.0 (access-filter class names, API path shapes):
  fail-soft hooks + a load-time self-check that logs the missing symbols.
- after_request auto-link depends on host response shape: parse defensively,
  skip on any failure, verified per resource during implementation.
- The console bypasses host SPA chrome (no host nav on the console page):
  accepted — the console has its own header/nav.
- Context scoping adds one join to list queries: mitigated by
  `ix_ws_assets_type_id` and membership TTL cache (Phase 0).

## Deliverables

- Backend: `scoping.py` (filter wraps, write guard, auto-link, sql lab scope),
  `nav.py` (menu wrap), asset link/unlink/inventory endpoints, membership-role
  helper, tests.
- Frontend: standalone console build + template + route registration; nav item
  retarget to `/workspaces/`; panel registration removed.
- Docs: `docs/architecture.md` §18 updated (F3 complete, console, context).
