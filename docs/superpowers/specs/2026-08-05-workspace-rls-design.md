# Workspace-Scoped Row Level Security — Design

**Date**: 2026-08-05
**Status**: Approved
**Author**: opencode session (with user decisions)
**Plan reference**: `docs/superpowers/plans/2026-08-03-workspace-instance-model.md` (Phase 5 item)

## 1. Problem

Superset's RLS (`RowLevelSecurityFilter`, table `row_level_security_filters`) is
currently global and host-admin-only. The host CRUD surface is
`RLSRestApi` at `/api/v1/rowlevelsecurity/` (FAB class permission
"Row Level Security"); only the FAB `Admin` role reaches it today (implicit
admin wildcard; no explicit permission rows exist for other roles).

Goal (Preset parity): a **workspace admin** must be able to manage the RLS
rules that apply inside their workspace — without ever seeing, or being able to
affect, other workspaces' rules or instance-level rules — and the existing host
Security → Row Level Security page must become the management surface
(no new console tab, no new page).

## 2. Decisions (user-approved)

| # | Decision |
|---|----------|
| D1 | RLS in a workspace is **admins-only**: read and write. Non-admin members get no RLS surface at all. |
| D2 | Rule names are stored as `[WS:<slug>]: <name>` (auto-prefix), guaranteeing uniqueness on the host's globally-unique `name` column and making ownership visible. |
| D3 | Management surface = the **existing host page** (Security → Row Level Security), scoped by workspace context. No new console tab. |
| D4 | Ownership model = **implicit, via role-set**: a rule belongs to workspace W iff every role attached to it is one of W's derived roles (`[WS:W.slug]:viewer\|editor\|admin`) and the set is non-empty. A rule with a host/mixed role set is host-owned (invisible in workspace mode). |

## 3. Architecture

### 3.1 Host facts (verified in smoke container)

- Model: `RowLevelSecurityFilter` (`superset/connectors/sqla/models.py`) —
  `name` (unique), `description`, `filter_type` ("Regular"/"Base" from
  `RowLevelSecurityFilterType`), `group_key`, `clause`, `roles` (M2M `ab_role`
  via `RLSFilterRoles`), `tables` (M2M `SqlaTable` via `RLSFilterTables`).
- API: `RLSRestApi` (`superset/row_level_security/api.py`), resource
  `rowlevelsecurity`, class permission `"Row Level Security"`; routes:
  GET `/` (list), GET `/<pk>`, POST `/`, PUT `/<pk>`, DELETE `/` (bulk, rison),
  related endpoints (`RouteMethod.RELATED` → `related/roles`, `related/tables`).
  Schemas: `RLSPostSchema` (name, description?, filter_type, tables[>=1],
  roles (required, may be empty), group_key?, clause — all required except
  description/group_key), `RLSPutSchema` (all optional).
- Persistence commands: `CreateRLSRuleCommand`, `UpdateRLSRuleCommand`,
  `DeleteRLSRuleCommand` (`superset/commands/security/`) — validate
  existence, run inside a transaction. We reuse them.
- Evaluation: `SecurityManager.get_rls_filters(table)` — Regular rules apply
  when the user holds one of the rule's roles; Base rules apply when the user
  holds **none** of the rule's roles; per-table via `RLSFilterTables`, cached
  on `g._rls_filter_cache` keyed `(username, table.id)`. Used by
  Explore/chart queries and the `rls_filters()` Jinja helper. **Raw SQL Lab
  queries do not receive RLS clauses** (host behavior, matches Preset).
- The frontend fetch interceptor (extension `frontend/src/api.ts`
  `installFetchInterceptor`) attaches `X-Workspace` to **every** same-origin
  `/api/v1/*` request, so the host RLS page's calls are workspace-aware once a
  workspace is active.

### 3.2 Workspace ownership predicate

```
rule_owned_by(rule, workspace) =
    len(rule.roles) > 0
    and all(role.name in {
          derived_role_name(workspace.slug, "viewer"),
          derived_role_name(workspace.slug, "editor"),
          derived_role_name(workspace.slug, "admin"),
      } for role in rule.roles)
```

Consequences (all host semantics preserved):
- A rule bound to `[WS:demo]:viewer` only ever applies to demo's viewers
  querying demo-linked datasources — inherent isolation, evaluation untouched.
- Multi-workspace users get the union of applicable Regular rules + Base
  exclusions — restrictive only, never widens access.
- Rules created by host admins (roles like `Admin`/`Gamma`) are invisible in
  workspace mode; mixed role sets (host + derived) are host-owned.
- Removing a membership/role never deletes RLS rules; rules simply apply to
  fewer users, or become host-owned if all their roles vanish.

## 4. Backend implementation

### 4.1 Permission grant (`security.py`)

Add a constant, e.g. `RLS_PAIRS`, appended to the **admin** capability pairs:

- `("can_read", "Row Level Security")`
- `("can_write", "Row Level Security")`
- `("menu_access", "Row Level Security")`

Viewers/editors get none. Existing `sync_user`/`sync_workspace` machinery
applies them (derived role `[WS:<slug>]:admin`). This makes the host menu item
and the `RLSRestApi` reachable for workspace admins **only inside** a workspace
context — see 4.2 for the picker-mode backstop.

### 4.2 New hook `install_rls_scoping()` (`scoping.py`)

Registered from `register_scoping()`. Two layers:

**A. Context guard (all `rowlevelsecurity` requests):**

Resolve context via `g.workspace` + `workspace_role()`:

1. **Workspace mode**:
   - Non-admin member (or non-member) → 403 (any RLS method).
   - Admin (workspace role `admin` or FAB Admin superuser) → allowed, then
     method-level scoping below applies.
2. **Picker mode** (no `X-Workspace`):
   - Caller holds RLS write access via a **non-derived** role (FAB `Admin`
     role, or any role not starting `[WS:` whose permission set contains
     `can_write` → `Row Level Security`) → pass through unchanged (host
     behavior).
   - Otherwise (access derives only from `[WS:*]` roles) → 403
     "Enter a workspace to manage row level security".

Implementation: wrap `RLSRestApi` methods at class level (pattern of
`install_read_scoping` / import-linking wrappers):
`get_list`, `get`, `post`, `put`, `bulk_delete`, `related`.
The class is imported lazily (`from superset.row_level_security.api import
RLSRestApi`) inside the installer.

**B. Method-level scoping (workspace mode, admin caller):**

- `get_list` / `get`: post-filter results to rules satisfying
  `rule_owned_by(rule, ws)` (restriction-only; pagination may return short
  pages, never extra rows).
- `post`: before `CreateRLSRuleCommand`:
  - name → store `f"[WS:{ws.slug}]: {name.strip()}"`; reject empty stripped
    name; combined length ≤ 255 (host unique column limit) else 422.
  - roles (list of ids): every id must resolve to one of the workspace's three
    derived role names; non-empty; otherwise 403 with a clear message.
  - tables (list of ids): every id must be a `SqlaTable` **linked to this
    workspace** (`WorkspaceAssetDAO`, asset type `dataset`); otherwise 403.
  - `filter_type` in {"Regular", "Base"}, `clause` non-empty — enforced by the
    host schema (422), no extra work.
- `put`: same validation for any field present (roles non-empty if present;
  all roles derived from ws; tables linked to ws; name: strip an existing
  `[WS:<slug>]: ` prefix if the form submits it, then re-prefix — no double
  prefix; length ≤ 255). **Scope check first**: the
  existing rule must satisfy `rule_owned_by(rule, ws)` — otherwise 403/404.
  PUT is full-replacement on the host: the wrapper requires both `roles` and
  `tables` to be present (422 otherwise) so an omitted key cannot wipe the
  role/table sets.
- `bulk_delete` (rison ids): every id must satisfy `rule_owned_by` → else 403
  (partial ids not silently deleted); then host `DeleteRLSRuleCommand`.
- `related` (roles/tables pickers): filter option lists to the workspace's
  three derived roles / linked datasets.

Defensive backstop: extend `_write_guard.match_resource` so
`/api/v1/rowlevelsecurity/...` is treated as a guarded resource
(workspace mode requires admin; the method wrappers remain the primary gate).

### 4.3 No frontend changes

The host RLS page renders names as stored; workspace admins will see the
`[WS:slug]:` prefix in the name column — accepted (D2). The host page's
role/table pickers are filtered server-side via `related` wrapping.

## 5. Testing (`tests/test_rls_scoping.py` + fake host fixtures)

Follow existing test patterns (fake host classes; no real Superset import).

1. **Ownership predicate**: all-derived-from-same-slug → owned; mixed host+
   derived → not owned; empty roles → not owned; foreign-workspace derived
   roles → not owned.
2. **Permission grant**: `[WS:x]:admin` sync includes exactly the three RLS
   pairs; viewer/editor derived roles exclude them.
3. **Guard matrix** (fake `RLSRestApi` wrapper unit tests):
   - workspace mode + ws admin: get/post/put/delete/related allowed;
   - workspace mode + editor/viewer: 403;
   - workspace mode + admin, foreign role id: 403;
   - workspace mode + admin, unlinked table id: 403;
   - workspace mode + admin, empty roles: 403;
   - picker mode + derived-only RLS access: 403;
   - picker mode + FAB Admin (implicit): pass-through;
   - update/delete of a rule not owned by ws: 403.
4. **List filtering**: only owned rules returned.
5. **Name prefixing**: create stores `[WS:<slug>]: <name>`; update preserves
   prefix rules (name field stored as `[WS:<slug>]: <stripped>`).
6. **Existing suites stay green** (146+ tests), including
   `test_entrypoint_scoping.py` hook-count assertions (updated to include the
   new hook).

## 6. Docs

- `README.md`: new subsection under workspace admin/security — "Row level
  security (workspace-scoped)" — who can manage, how it is scoped, the prefix,
  SQL Lab note, host-admin visibility.
- `docs/architecture.md`: update the Phase 5 RLS paragraph (§11.5 / RLS note)
  with the implemented model; add an ADR (implicit role-set ownership,
  host-page surface, picker-mode backstop).
- Plan Log (`docs/superpowers/plans/2026-08-03-workspace-instance-model.md`):
  record the feature + commit hashes.

## 7. Out of scope (tracked separately)

- `GET /extensions/enterprise/workspaces/members` enumeration bug (unguarded
  list; contradicts README "list: admin") — separate fix, not bundled here.
- Workspace-scoped Data Access Roles (DAR equivalent) — future.
- Teams/groups → role assignment (SCIM) — Phase 5, deferred.
- Dashboard embedding/guest-token RLS — Phase 5, deferred.

## 8. Known risks

- **Host admin attaches a derived role to a global rule** → rule becomes
  workspace-visible (role-set ⊆). Mitigated by docs + the fact that rules with
  any host role are host-owned; a purely-derived rule attached by a host admin
  is intentionally workspace-visible.
- **`RLSRestApi` internals drift across Superset versions** → wrappers are
  isolated in `install_rls_scoping`; host upgrade = re-verify.
- **Pagination short pages** on scoped lists (post-filter) → accepted;
  page size defaults are generous and rules per workspace are few.
