# Workspace-Scoped Settings Items — Design

**Date**: 2026-08-05
**Status**: Approved
**Author**: opencode session (with user decisions)

## 1. Problem

Preset workspaces are isolated Superset instances: every Settings item the
workspace admin manages (databases, CSS templates, themes, annotation layers,
RLS) belongs to that workspace alone. The extension's soft-isolation model
(one shared instance + logical scoping) currently scopes only
dashboards/charts/datasets/databases/saved queries (asset-link + guards) and
RLS (role-set + view-function wrapping). Everything else under Settings —
**CSS Templates**, **Themes**, **Annotation Layers** — is global: any user
with the FAB permission sees and edits every instance-wide object.

Goal: treat those Settings items under the selected workspace, matching
Preset's isolated-instance behavior within soft isolation.

## 2. Decisions (user-approved)

| # | Decision |
|---|----------|
| D1 | Scope the three "Manage" items — CSS Templates, Themes, Annotation Layers — plus verify Databases (already scoped). Roles/Users/Groups/Action Log remain host-level (Preset team-level analog). |
| D2 | Ownership = the existing **asset-link model** (`ws_workspace_assets`) with three new asset types: `css_template`, `theme`, `annotation_layer`. Auto-link on create; explicit cross-workspace linking like other assets. |
| D3 | Management rights: **editor + admin** can create/edit (auto-linked); **viewer** read-only. |
| D4 | Viewer pairs include `can_read` on the three models (chart annotation rendering needs them) but **no menu_access** — viewers do not see Settings items. |

## 3. Host facts (verified in smoke container)

- APIs (all `BaseSupersetModelRestApi`, **no access-filter classes** — so read
  scoping uses the view-function wrapping pattern established for RLS):
  - `CssTemplateRestApi` — `resource_name = "css_template"`, class permission `CssTemplate`, model `CssTemplate` (`superset/models/css_templates.py`).
  - `ThemeRestApi` — `resource_name = "theme"`, class permission `Theme`, model `Theme` (`superset/models/themes.py`).
  - `AnnotationLayerRestApi` — `resource_name = "annotation_layer"`, class permission `Annotation`, model `AnnotationLayer` (`superset/models/annotations.py`).
- FAB registers routed view functions under endpoint names `<Class>.<method>`
  (verified for `RLSRestApi.*`) — the wrap point is `app.view_functions`.
- Databases (`database`) are already fully scoped (read filter + write guard +
  SQL Lab + auto-link) — no change, only verification.
- RLS menu gap discovered during exploration: the Settings → Security submenu
  requires `menu_access` on the "Security" view menu, which derived admin roles
  lack — so the RLS item is unreachable from the menu for workspace admins.

## 4. Implementation

### 4.1 Backend scoping (`scoping.py` + new `settings.py` module)

- `_HOST_WRITE_RESOURCES` gains `"css_template"`, `"theme"`,
  `"annotation_layer"` → the existing `_write_guard` (PATCH/DELETE require the
  pk linked to the active workspace; POST allowed for editor/admin) and
  `_auto_link` (after-request link on create) cover them automatically.
- New module `enterprise/workspaces/settings.py`:
  - `install_settings_scoping(app=None)` — wraps the routed view functions of
    the three APIs (`get_list`, `get`, `post`, `put`, `delete`, `info`) with
    the RLS-style access decision + linked-id scoping:
    - workspace mode, member (editor/admin/viewer): `get_list`/`get` filtered
      to `linked_asset_ids(ws.id, asset_type)` (DB-backed by pk, like RLS);
    - workspace mode, non-member: 403;
    - picker mode: allowed only when the caller has non-derived access to the
      model (FAB `Admin` or a non-derived role holding `can_read` on it) —
      derived-only callers get 403; the pages are empty for them anyway;
    - writes in workspace mode additionally require the editor/admin role
      (viewer → 403) and, for `put`/`delete`, the pk linked (404 otherwise).
  - Registered from `register_scoping()` (idempotent, fail-soft per endpoint).
- Picker-mode empty-list semantics for `get_list` use the RLS precedent
  (response-payload filtering by linked ids with `count` rewrite).

### 4.2 Capability grants (`security.py`)

New constants appended to the pair matrix (names to be confirmed against the
FAB view-menu rows during implementation; the REST permission names are
`CssTemplate`/`Theme`/`Annotation`):

- `SETTINGS_WRITE_PAIRS` (editor + admin):
  - `("can_read", "CssTemplate")`, `("can_write", "CssTemplate")`, `("menu_access", "CSS Templates")`
  - `("can_read", "Theme")`, `("can_write", "Theme")`, `("menu_access", "Themes")`
  - `("can_read", "Annotation")`, `("can_write", "Annotation")`, `("menu_access", "Annotation Layers")`
- `SETTINGS_READ_PAIRS` (viewer): `can_read` on the three (no menu_access).
- `("menu_access", "Security")` added to the admin matrix (RLS menu fix).

### 4.3 Menu (`nav.py`)

In picker mode, hide the workspace-scoped Settings items (`CSS Templates`,
`Themes`, `Annotation Layers`, `Row Level Security`, `Databases`) **only for
users whose access to them comes solely from derived roles** (helper
`has_host_menu_access(user, view_menu)` — non-derived role check; FAB `Admin`
is implicit and keeps everything). Host admins in picker mode are unchanged.
Workspace mode: items show per FAB perms (now granted), lists scoped.

### 4.4 Behavior notes (documented)

- The host *active theme* flag remains global (host-level); the Theme REST
  API (CRUD/list) is workspace-scoped.
- Cross-workspace sharing of these objects happens by explicit link (Assets
  tab already exposes database links; CSS/theme/annotation links are
  out-of-scope for the console UI in this iteration).
- The console Assets tab inventory is not extended in this iteration (API
  scoping only).

## 5. Testing

- `tests/test_settings.py` (new; mirrors `test_rls.py` fakes):
  - guard matrix per API: workspace editor/admin create → 200 via original;
    viewer → 403; picker + derived-only → 403; picker + host Admin → 200;
  - list filtering to linked ids (DB-backed) + picker empty;
  - put/delete on unlinked pk → 404; name/id shapes per endpoint;
  - installer wraps the three APIs' view functions (fake `app.view_functions`
    entries), idempotent, fail-soft per endpoint.
- `tests/test_scoping.py`: `match_resource` extended cases for the three new
  paths; auto-link test for a `css_template` POST.
- `tests/test_security.py`: derived editor/admin gain the settings pairs;
  viewer gains read-only pairs only.
- `tests/test_nav.py`: picker mode hides settings items for derived-only
  users, keeps them for host admins.
- Live smoke: as wsdemo (demo admin) create a CSS template → auto-linked,
  visible in workspace mode, invisible to wseditor in beta, list empty in
  picker; viewer sees linked annotation data; RLS now reachable from the
  Settings menu.

## 6. Docs

- README §2.x: Settings scoping subsection (CSS templates/themes/annotation
  layers per workspace, editor/admin manage, viewer read-only).
- `docs/architecture.md`: update the scoping inventory (§18/§3.3-style table)
  and note the RLS menu fix.
- Plan Log row.

## 7. Out of scope

- Console Assets-tab integration for the three new types.
- Workspace-scoped Alerts & Reports (not present in this build's Settings
  menu for workspace admins).
- API tokens / embedded / guest tokens (host-level, as in Preset).
