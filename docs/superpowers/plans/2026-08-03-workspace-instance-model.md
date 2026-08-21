# Plan: Workspace Instance Model (Phase 2)

- **Date**: 2026-08-03
- **Status**: Implemented (2026-08-03) — see Log
- **Repo**: `superset-workspaces/` (all paths below relative to it; git is run from the super-repo root `C:\Users\squal\Documents\Projects\superset-with-workspace-ds4v`, branch `feature/bigquery-dual-auth`)
- **Baseline**: commit `d1856f2` ("docs(ws): workspace instance model design (phase 2)")
- **Design**: `docs/superpowers/specs/2026-08-03-workspace-instance-model-design.md` (approved)
- **Test baseline**: 117 backend + 5 CLI = 122 passing

## Goal

Replace the Phase 1.5 dual "workspace/global" model with the Preset-style instance model:

1. **No global mode.** Every asset belongs to exactly one workspace. Admins create assets inside workspaces like everyone else.
2. **Console is the higher layer.** Post-login (no active workspace) you land on `/workspaces/`. There is NO "Workspaces" tab in the host nav — the host nav keeps the original Dashboards / Charts / Datasets / SQL Lab tabs, unchanged, plus a single "Back to workspaces" button in the header when a workspace is active.
3. **Workspace role drives capabilities.** Inside a workspace, the membership role (viewer / editor / admin) overrides the host FAB role. SQL Lab is gated per-workspace.
4. **Membership replaces host visibility.** Inside a workspace, read scoping is "linked assets only" — the host owner-based filter is bypassed. Picker mode (no active workspace) shows nothing.
5. **Admins = workspace superusers.** FAB `Admin` enters any workspace as `admin` even without a membership row.

## Success criteria (all must pass)

- Backend suite green after each task (command below).
- No `__global__`, `GLOBAL_SLUG`, `is_global_user`, or `mode == "global"` remains in backend source or frontend bundles.
- Live smoke matrix (Task 7) passes end-to-end.
- Phase 2 documented in architecture.md §18.2; spec status updated.

## Verification commands

Backend tests (from `superset-workspaces\backend`):

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests -q
```

Targeted (during a task):

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests\test_scoping.py tests\test_security.py -q
```

Frontend build (from `superset-workspaces\frontend`):

```powershell
npm run build
```

Extension bundle (from `superset-workspaces` — delete the old zip first):

```powershell
python -c "from superset_extensions_cli.cli import app; app.main(['bundle'])"
```

Deploy to smoke container:

```powershell
Copy-Item workspaces-0.1.0.supx dev\extensions\ -Force
docker restart superset-ws-smoke
# wait ~60-70 s; probe until 200:
Invoke-WebRequest http://localhost:8089/api/v1/extensions/enterprise/workspaces/console.js
```

---

## Task 1 — Two-mode context model (remove global mode)

**Goal**: `resolve_context` yields only `workspace` or `picker`; the global branch is deleted; workspace superuser fallback added. Everything downstream (guards, `/me`) keeps working on the new keys.

**Files**: `backend/src/enterprise/workspaces/scoping.py`, `backend/src/enterprise/workspaces/api/workspaces.py`, `backend/tests/test_scoping.py`, any test asserting `is_global`/`mode == "global"` (grep `tests` for `is_global` and `global`).

### Steps

1. `scoping.py` — delete the constant:

   ```python
   GLOBAL_SLUG = "__global__"   # <- remove this line
   ```

   Check for other references to `GLOBAL_SLUG` in the backend (`grep -r GLOBAL_SLUG src tests`) and remove them.

2. `scoping.py` — rename the global-role check (the FAB Admin check itself is unchanged; only the name and docstring):

   ```python
   def is_admin_user(user: Any) -> bool:
       """Workspace superuser = the user holds the FAB ``Admin`` role."""
       roles = getattr(user, "roles", None) or []
       return any(getattr(role, "name", None) == ADMIN_ROLE_NAME for role in roles)
   ```

   Keep `ADMIN_ROLE_NAME = "Admin"` as is.

3. `scoping.py` — rewrite `resolve_context` (lines 74-109). The global branch is deleted; the superuser fallback is added inside the workspace branch:

   ```python
   def resolve_context(workspace: Workspace | None = None, user: Any = None) -> dict:
       """Resolve the request context into workspace or picker mode.

       workspace context: ``X-Workspace`` header resolved to a workspace the
       user may access (membership role, or ``admin`` for FAB Admin even
       without a membership row).
       picker mode:       no active workspace — every asset list is empty;
                          the console at ``/workspaces/`` is the only UI.
       """
       from flask import g

       if workspace is None:
           try:
               workspace = getattr(g, "workspace", None)
           except RuntimeError:  # noqa: BLE001 - outside a request context
               workspace = None
       if user is None:
           try:
               user = getattr(g, "user", None)
           except RuntimeError:  # noqa: BLE001 - outside a request context
               user = None

       if workspace is not None:
           role = None
           if user is not None and getattr(user, "is_authenticated", False):
               user_id = getattr(user, "id", None)
               if user_id is not None:
                   role = membership_role(workspace.id, user_id)
                   if role is None and is_admin_user(user):
                       role = "admin"
           return {"mode": "workspace", "workspace": workspace, "role": role}
       return {"mode": "picker", "workspace": None, "role": None}
   ```

4. `scoping.py` — `_write_guard`: the linked-id computation keys on `ctx["mode"] == "workspace"` in two places (lines 259-263 and 281-286). With only two modes this is now `ctx["workspace"] is not None`:

   ```python
   linked = (
       linked_asset_ids(ctx["workspace"].id, "database")
       if ctx["workspace"] is not None
       else set()
   )
   ```

5. `api/workspaces.py` — `me()` (lines 210-215) must not import the deleted name:

   ```python
   from enterprise.workspaces.scoping import is_admin_user
   ...
   is_global = bool(user is not None and is_admin_user(user))
   ```

   Keep the response field name `is_global` (frontend drops it in Task 5; renaming would churn the console contract for no benefit).

6. `tests/test_scoping.py`:
   - Replace `test_is_global_user_checks_admin_role` with `test_is_admin_user_checks_admin_role` (same two assertions, new import).
   - Replace `test_resolve_context_global_vs_picker` with `test_resolve_context_picker_for_authenticated`: an authenticated FAB-Admin user with no workspace now resolves to `{"mode": "picker", "workspace": None, "role": None}` (no more global mode).
   - Add `test_resolve_context_superuser_gets_admin_role`: call `resolve_context(workspace=<fake with id>, user=<authenticated id 999>)` with `membership_role` monkeypatched to `None` and `is_admin_user` monkeypatched to `True` → role `"admin"`. And a companion case with `is_admin_user` → `False` → role `None`.
   - Grep for other global-mode assertions (e.g. `"global"` in `test_apply_workspace_scoping`, `test_decide_write_matrix`, `test_decide_execute`, `test_filter_sqllab_databases`, `test_read_scoping_wrap_behavior`) — they must be rewritten to the new semantics **in Task 2**, not here. If a test fails purely because it exercised `mode == "global"`, update it in this task to the new expected value.
   - Grep the rest of `tests` for `is_global`/`global` expectations and update them (e.g. any `/me` test asserting `is_global: true` for Admin — now computed via `is_admin_user`, same visible result).

### Verify

- Targeted pytest run (command above) green.
- `grep -r "is_global_user\|GLOBAL_SLUG\|mode.*global" src` → empty.

### Commit

`refactor(ws): two-mode context model; remove global mode`

---

## Task 2 — Enforcement: picker is empty, workspace is linked-only

**Goal**: Read scoping replaces (not intersects) the host owner filter inside a workspace; picker mode and non-members see zero rows. Writes/executes: viewer and non-member denied everywhere; editor/admin allowed on workspace resources. SQL Lab db list follows the same rules.

**Files**: `backend/src/enterprise/workspaces/scoping.py`, `backend/tests/test_scoping.py`.

### Steps

1. `apply_workspace_scoping` (lines 125-136) — drop the global branch; workspace mode filters by linked ids regardless of the original query; role `None` (non-member) and picker fail closed:

   ```python
   def apply_workspace_scoping(query: Any, model: Any, asset_type: str, ctx: dict):
       """Scope a list/detail query to workspace-linked asset ids.

       workspace mode: linked assets only (replaces host owner-visibility).
       picker mode / non-member: empty — ``in_([])`` renders as ``IN (NULL)``.
       """
       workspace = ctx["workspace"]
       if workspace is None or ctx["role"] is None:
           return query.filter(model.id.in_(set()))
       allowed = linked_asset_ids(workspace.id, asset_type)
       return query.filter(model.id.in_(allowed))
   ```

2. `install_read_scoping` — the wrapped `apply` (lines 170-186) must bypass the host filter entirely in workspace mode (membership replaces owner visibility) and never call `_original`'s filter result in workspace/picker mode:

   ```python
   @functools.wraps(original)
   def wrapped(self, query, value, *, _original=original, _asset_type=asset_type):
       try:
           if not has_request_context():
               return _original(self, query, value)
           model = getattr(self, "model", None)
           if model is None:
               return query
           ctx = resolve_context()
           return apply_workspace_scoping(query, model, _asset_type, ctx)
       except Exception:  # noqa: BLE001 - fail soft, never break host reads
           traceback.print_exc()
           return query

   filter_cls.apply = wrapped
   ```

   Note the host filter (owner visibility) is deliberately not run in the workspace/picker branches. `value` is only consumed outside a request context.

3. `decide_write` (lines 220-232) — remove the global branch; picker/non-member → deny; viewer → deny:

   ```python
   def decide_write(
       resource: str, method: str, pk: int | None, ctx: dict, linked: set[int]
   ) -> bool:
       """True = allow the write."""
       if ctx["workspace"] is None or ctx["role"] is None:
           return False
       if ctx["role"] == "viewer":
           return False
       if method == "POST":
           return True
       return pk is not None and pk in linked
   ```

4. `decide_execute` (lines 235-241):

   ```python
   def decide_execute(db_id: int | None, ctx: dict, linked: set[int]) -> bool:
       """True = allow SQL Lab execution against ``db_id``."""
       if ctx["workspace"] is None or ctx["role"] in (None, "viewer"):
           return False
       return db_id is not None and db_id in linked
   ```

5. `filter_sqllab_databases` (lines 314-320):

   ```python
   def filter_sqllab_databases(
       databases: dict[int, Any], ctx: dict, linked: set[int]
   ) -> dict[int, Any]:
       if ctx["workspace"] is None or ctx["role"] in (None, "viewer"):
           return {}
       return {db_id: data for db_id, data in databases.items() if db_id in linked}
   ```

6. `_auto_link` (line 386): `if ctx["mode"] != "workspace"` → `if ctx["workspace"] is None`. (It is already unreachable for picker because `decide_write` now denies every picker POST with 403; the guard stays for clarity.)

7. `tests/test_scoping.py` — rewrite the global-mode cases to the new semantics:

   - `test_apply_workspace_scoping`: workspace ctx (role `"viewer"`, one linked asset, one unrelated asset) → result ids == linked ids only; picker ctx → `[]`; workspace ctx with role `None` → `[]`. (Reuse the existing session/query fixture; drop the "global passes through" case.)
   - `test_read_scoping_wrap_behavior`: build a fake filter whose `_original` returns ALL rows (owner-filter ignoring user), then assert workspace ctx returns linked rows only — this proves replacement, not intersection. Assert picker ctx returns zero rows even though `_original` would have returned rows.
   - `test_decide_write_matrix`: viewer → False for POST and for PATCH/DELETE of linked pks; editor/admin → True for POST and for PATCH/DELETE of linked pks, False for unlinked pk; picker (workspace None) → False; role None → False. (The old "global → True" rows are deleted.)
   - `test_decide_execute`: editor + linked db → True; editor + unlinked db → False; viewer → False; picker → False.
   - `test_filter_sqllab_databases`: editor + linked → filtered; viewer → `{}`; picker → `{}`; role None → `{}`.
   - `test_write_guard` style tests (if present) that used the global Admin path must now use an editor-membership ctx or be removed.

### Verify

- Targeted pytest green; then full backend suite green.

### Commit

`feat(ws): picker-empty and workspace-linked enforcement`

---

## Task 3 — Capability injection into derived roles

**Goal**: derived roles `[WS:<slug>]:editor|admin` carry the permissions needed for workspace capabilities (SQL Lab + writes); `:viewer` carries read-only additions. These replace the current zero-permission derived roles. Additive to the user's base FAB roles; scoping still confines everything to the active workspace.

**Files**: `backend/src/enterprise/workspaces/security.py`, `backend/tests/test_security.py`, `dev/perm_probe.py` (throwaway; delete after).

### Steps

1. Read `security.py` in full first (derived-role sync: `sync_user`, `sync_workspace`, `sync_all`, `ROLE_SEP`). Note how `_resolve_models` returns FAB `Role`/`User` and how membership rows are loaded.

2. Add the permission matrix at module level:

   ```python
   #: (action, view menu) pairs granted to derived roles.
   WRITE_PAIRS: tuple[tuple[str, str], ...] = (
       ("can_write", "Dashboard"),
       ("can_write", "Chart"),
       ("can_write", "Dataset"),
       ("can_write", "Database"),
       ("can_write", "SavedQuery"),
   )

   SQL_LAB_PAIRS: tuple[tuple[str, str], ...] = (
       ("can_sqllab", "Superset"),
       ("can_sqllab_history", "Superset"),
   )

   VIEWER_PAIRS: tuple[tuple[str, str], ...] = (
       ("can_read", "Dashboard"),
       ("can_read", "Chart"),
       ("can_read", "Dataset"),
       ("can_read", "Database"),
       ("can_read", "SavedQuery"),
   )
   ```

   (Check the FAB 5.x menu names used by this host in `flask_appbuilder/security/sqla/models.py` — on FAB 5 the view-menu names are singular `Dashboard`/`Chart`/`Dataset`/`Database`/`SavedQuery`. If the probe shows `can_read` is missing from the Permission model, drop the READ pairs — visibility comes from read-scoping anyway; then viewer pairs is `()`. Verify against the probe output before finalizing.)

3. Add a permission resolver (lazy imports, mirrors `_resolve_models`):

   ```python
   def _canonical_permissions(role_level: str, session: Session) -> list:
       """Existing PermissionView rows matching the role-level pairs."""
       pairs = (
           WRITE_PAIRS + SQL_LAB_PAIRS
           if role_level in ("editor", "admin")
           else VIEWER_PAIRS
       )
       if not pairs:
           return []
       from flask_appbuilder.security.sqla.models import (
           Permission,
           PermissionView,
           ViewMenu,
       )

       pvs = []
       for action, view_menu in pairs:
           pv = (
               session.query(PermissionView)
               .join(Permission, PermissionView.permission)
               .join(ViewMenu, PermissionView.view_menu)
               .filter(Permission.name == action, ViewMenu.name == view_menu)
               .first()
           )
           if pv is not None:
               pvs.append(pv)
       return pvs
   ```

4. In `sync_user` (and the shared role-creation path used by `sync_workspace`/`sync_all`), after a derived role is created/reused, set its permission set:

   ```python
   level = name.rsplit(ROLE_SEP, 1)[-1]
   role.permissions = _canonical_permissions(level, session)
   ```

   Only ever touch roles whose name starts with `ROLE_SEP`-prefixed pattern (as today); base roles are untouched.

5. **Permission probe** (throwaway, run inside the smoke container later in Task 7 — but the pair names must be validated NOW against the smoke host): copy `dev/perm_probe.py` into the container (`docker cp`; avoid inline `docker exec python -c`, PowerShell quoting breaks it) and dump `db.session.query(Permission.name).distinct()`, `ViewMenu.name` for the five resources, and Admin's role permissions. Adjust the pairs to reality. This file is deleted at the end of Task 7.

6. `tests/test_security.py`:
   - Extend the existing fixtures (they already create the FAB app + user) with FAB permission rows: create `Permission("can_write")`, `ViewMenu("Dashboard")`, `PermissionView(permission=..., view_menu=...)` rows (via `flask_appbuilder.security.sqla.models`).
   - `test_derived_editor_gets_sqllab_and_write_perms`: membership role `editor` → `sync_user` → the user's `[WS:acme]:editor` role has `can_write`/Dashboard and `can_sqllab`/Superset PermissionViews.
   - `test_derived_viewer_gets_no_write_perms`: membership role `viewer` → the `[WS:acme]:viewer` role has none of the write/SQL Lab pairs.
   - `test_base_roles_untouched`: a base role (e.g. `Gamma`) keeps its original `permissions` after `sync_user`.
   - `test_missing_permission_rows_are_skipped`: pairs whose PermissionView row does not exist are skipped silently (role still created, just fewer permissions).

### Verify

- Targeted pytest green; full backend suite green.

### Commit

`feat(ws): derived-role capability injection (SQL Lab + writes)`

---

## Task 4 — Nav: console-only picker, SQL Lab gating, no "Workspaces" tab

**Goal**: the host nav shows the original tabs unchanged inside a workspace (SQL Lab hidden for viewers); in picker mode it shows none of the host categories; the top-level "Workspaces" link is removed from the host nav entirely (the console is reached via the back button / redirect, Task 6).

**Files**: `backend/src/enterprise/workspaces/nav.py`, `backend/src/enterprise/workspaces/entrypoint.py`, `backend/tests/test_nav.py`, `backend/tests/test_entrypoint_nav.py` (deleted).

### Steps

1. `nav.py` — rewrite `wrapped` in `install_nav_wrapper` (current lines 50-74) to:

   ```python
   def wrapped(self, *args, **kwargs):
       data = original(self, *args, **kwargs)
       try:
           from flask import g, has_request_context, request

           if not has_request_context():
               return data

           def drop(names_to_hide: tuple[str, ...]) -> list:
               return [
                   item
                   for item in data
                   if not (
                       isinstance(item, dict) and item.get("name") in names_to_hide
                   )
               ]

           slug = request.cookies.get("ws_current")
           if not slug:
               # Picker: the console is the only layer. Hide every host
               # category plus any stale "Workspaces" item.
               return drop(HOST_CATEGORIES + ("Workspaces",))

           from enterprise.workspaces.daos import WorkspaceDAO
           from enterprise.workspaces.scoping import is_admin_user, membership_role

           role = None
           user = getattr(g, "user", None)
           if user is not None and getattr(user, "is_authenticated", False):
               uid = getattr(user, "id", None)
               if uid is not None:
                   workspace = WorkspaceDAO.get_by_slug(slug)
                   if workspace is not None:
                       role = membership_role(workspace.id, uid)
                   if role is None and is_admin_user(user):
                       role = "admin"
           if role in ("viewer", None):
               # Viewers get no SQL Lab; non-members never see asset tabs.
               return drop(("SQL Lab", "Workspaces"))
           return drop(("Workspaces",))
       except Exception:  # noqa: BLE001 - fail soft
           traceback.print_exc()
           return data
   ```

   Update the module docstring: picker shows no host categories; workspace shows the original tabs (SQL Lab gated by role); the console lives outside the nav.

2. `entrypoint.py` — delete `register_top_level_nav` and its call; remove the `_NAV_REGISTERED` flag. (Grep the repo for `register_top_level_nav` — only entrypoint + its test reference it.)

3. `tests/test_nav.py` — update to the new rules (keep the existing monkeypatch style: fake `Menu.get_data`, `test_request_context` with `Cookie: ws_current=<slug>`):

   - `test_wrapper_hides_categories_in_picker_mode`: unchanged expectations (no cookie → only "Workspaces"… wait — "Workspaces" is now also dropped, so the result contains **neither** host categories **nor** "Workspaces"; only "Manage" etc.). Update assertions: `"Dashboards" not in names`, `"Workspaces" not in names`, `"Manage" in names`.
   - `test_wrapper_shows_all_with_workspace_cookie`: now needs a role. Monkeypatch `enterprise.workspaces.nav.WorkspaceDAO.get_by_slug` to return a fake with `.id = 1` and `enterprise.workspaces.nav.membership_role` to return `"editor"` → all four categories shown (no "Workspaces" item). Keep `g.user` authenticated with an id.
   - Replace `test_wrapper_shows_all_for_global_user` with `test_wrapper_hides_sqllab_for_viewer`: role `"viewer"` → Dashboards/Charts/Datasets shown, "SQL Lab" hidden.
   - Add `test_wrapper_superuser_shows_all`: membership_role → `None`, `is_admin_user` monkeypatched `True` → all four shown.
   - Add `test_wrapper_non_member_shows_nothing`: membership_role → `None`, `is_admin_user` → `False` → no host categories.

4. Delete `tests/test_entrypoint_nav.py` (it only tests the removed `register_top_level_nav`).

### Verify

- Full backend suite green. Expected count: 117 - 4 (deleted file) with net additions in the other suites; record the actual number.

### Commit

`feat(ws): console-only picker nav and SQL Lab gating`

---

## Task 5 — Console: remove global mode (frontend)

**Goal**: the console no longer offers a Global workspace. Picker lists memberships (all workspaces for admins); entering a workspace navigates into the instance; workspace switcher inside the console drops the Global option.

**Files**: `frontend/src/api.ts`, `frontend/src/store.ts`, `frontend/src/index.tsx`, `frontend/console/App.tsx`, `frontend/console/components/Picker.tsx`, `backend/src/enterprise/workspaces/api/workspaces.py` (`/me` superuser listing), `backend/tests/`.

### Steps

1. `frontend/src/api.ts` — delete `export const GLOBAL_WORKSPACE = "__global__"` and the `is_global` field/parsing in the `WorkspaceContext` type and `me()` caller. Grep `frontend/src` and `frontend/console` for `GLOBAL_WORKSPACE` / `is_global` and remove every use:
   - `index.tsx` fetch interceptor: the header injection becomes unconditional when a workspace is current (drop the `!== GLOBAL_WORKSPACE` check).
   - `console/App.tsx`: remove the Global option from the context switcher and the `current === GLOBAL_WORKSPACE` branches; `current === null` → render `Picker`, else render the workspace console.
   - `console/components/Picker.tsx`: remove the "Enter Global" card/button. The workspace "Open" action becomes: `setCurrentWorkspace(w.slug); window.location.href = "/superset/welcome/";` (it previously reloaded the console).

2. `backend/src/enterprise/workspaces/api/workspaces.py` — `me()`: when the caller is a superuser (admin), list all workspaces instead of only memberships so admins can enter any workspace from the picker (decision 5):

   ```python
   def _serialize_me(user_id: int, is_global: bool) -> dict:
       memberships = MembershipDAO.list_for_user(user_id)
       rows = (
           WorkspaceDAO.list()  # all workspaces for superusers
           if is_global
           else memberships
       )
       workspaces = []
       for membership in rows:
           workspace = WorkspaceDAO.get(membership.workspace_id)
           ...
   ```

   Careful: `WorkspaceDAO.list()` returns `Workspace` rows, not memberships — build the same serialization shape (`slug`, `name`, `role` = `"admin"` for superuser entries). Keep `is_global` in the response (frontend ignores it).

3. Tests: update any `/me` test — superuser sees all workspaces; non-superuser sees memberships only; the `is_global` flag follows `is_admin_user`.

4. Build the frontend (`npm run build`) — must succeed.

### Verify

- `grep -r "GLOBAL_WORKSPACE\|__global__" frontend/src frontend/console` → empty.
- Frontend build green; backend suite green.

### Commit

`feat(ws): console without global mode; superuser workspace listing`

---

## Task 6 — Instance shell: redirect gate + back button (frontend)

**Goal**: host pages redirect to the console when no workspace is active; a "Back to workspaces" button appears in the host header (right column, next to the user menu) whenever a workspace is active.

**Files**: new `frontend/src/instance.ts`, `frontend/src/index.tsx`.

### Steps

1. New module `frontend/src/instance.ts`:

   ```ts
   import { getCurrentWorkspace, setCurrentWorkspace } from "./store";

   const CONSOLE_PATH = "/workspaces/";
   const BACK_BUTTON_ID = "ws-back-button";

   function isHostPage(pathname: string): boolean {
     return (
       !pathname.startsWith(CONSOLE_PATH) &&
       !pathname.startsWith("/login") &&
       !pathname.startsWith("/static") &&
       !pathname.startsWith("/api/") &&
       !pathname.startsWith("/workspaces-")
     );
   }

   function waitForHeader(cb: () => void, attempts = 20): void {
     if (document.querySelector("#main-menu")) {
       cb();
     } else if (attempts > 0) {
       window.setTimeout(() => waitForHeader(cb, attempts - 1), 250);
     }
   }

   function injectBackButton(): void {
     waitForHeader(() => {
       if (document.getElementById(BACK_BUTTON_ID)) {
         return;
       }
       const header = document.querySelector<HTMLElement>("#main-menu");
       const rightCol = header?.querySelector<HTMLElement>(".ant-col:last-child > div");
       const host = rightCol ?? header;
       if (!host) {
         return;
       }
       const btn = document.createElement("button");
       btn.id = BACK_BUTTON_ID;
       btn.type = "button";
       btn.textContent = "Back to workspaces";
       btn.className = "ant-btn ant-btn-link";
       btn.style.marginRight = "8px";
       btn.onclick = () => {
         setCurrentWorkspace(null);
         window.location.href = CONSOLE_PATH;
       };
       host.insertBefore(btn, host.firstChild);
     });
   }

   export function installInstanceShell(): void {
     if (!isHostPage(window.location.pathname)) {
       return;
     }
     const current = getCurrentWorkspace();
     if (!current) {
       // Picker mode: the host lists are empty; force the console.
       window.location.replace(CONSOLE_PATH);
       return;
     }
     injectBackButton();
   }
   ```

   Verify against the live header DOM (right column wrapper: `#main-menu > .ant-col:last-child > div` — confirmed by Playwright snapshot; if the layout class changes during smoke, adjust the selector there and re-check).

2. `frontend/src/index.tsx` — call `installInstanceShell()` in the bootstrap path (same place `installFetchInterceptor` runs), guarded so it runs once.

3. Notes:
   - `setCurrentWorkspace(null)` already clears `localStorage ws.current` and the `ws_current` cookie (check `store.ts`; if the cookie is only written on set, add the cookie-clear to the null branch — the server nav depends on the cookie being gone).
   - The gate excludes `/workspaces/` itself (console), `/login`, static assets, API calls.
   - The back button is only injected while a workspace is active; switching workspaces always navigates (full page load), so no state sync needed.

4. Build the frontend — must succeed.

### Verify

- `npm run build` green.
- Live check deferred to Task 7 (needs deployed bundle).

### Commit

`feat(ws): instance redirect gate and back-to-workspaces button`

---

## Task 7 — Build, deploy, live smoke matrix

**Goal**: prove the model end-to-end in the smoke container.

### Steps

1. From `superset-workspaces\frontend`: `npm run build`.
2. From `superset-workspaces`: delete old zip if present, then `python -c "from superset_extensions_cli.cli import app; app.main(['bundle'])"`.
3. `Copy-Item workspaces-0.1.0.supx dev\extensions\ -Force` (from `superset-workspaces`); `docker restart superset-ws-smoke`; wait ~60-70 s; probe `GET http://localhost:8089/api/v1/extensions/enterprise/workspaces/console.js` until 200.
4. Grep guard (both repos): `GLOBAL_SLUG`, `is_global_user`, `__global__` appear nowhere in `backend/src`, `frontend/src`, `frontend/console`.

### Smoke matrix (Playwright, live)

Smoke state: users `admin` (FAB Admin, **no** beta membership), `wseditor` (Gamma, editor in beta id 3), `wsviewer` (Gamma, viewer in beta). beta contains dash id 3 and sqlite db id 1, both linked.

| # | Actor / action | Expected |
|---|---|---|
| 1 | `admin` login (POST `/api/v1/security/login`), then GET `/superset/welcome/` with no `ws_current` cookie | 302/redirect to `/workspaces/` (gate) |
| 2 | `admin` GET `/workspaces/` | console picker lists **all** workspaces (incl. beta, no membership) |
| 3 | `admin` enters beta (set `ws_current=beta`), GET `/superset/welcome/` | nav shows Dashboards/Charts/Datasets/SQL Lab; NO "Workspaces" item; header shows "Back to workspaces" button |
| 4 | `admin` in beta, `GET /api/v1/dashboard/` with `X-Workspace: beta` (raw APIRequestContext) | contains dash 3 |
| 5 | `admin` in beta, POST `/api/v1/dashboard/` (raw context, beta header) | 201, and the new dash is auto-linked (visible in the list) |
| 6 | `wseditor` enters beta (cookie) | SQL Lab tab visible; `GET /superset/sqllab/` renders; `POST /api/v1/sqllab/execute` with `database_id: 1` → 200 (use a trivial `SELECT 1`) |
| 7 | `wsviewer` enters beta (cookie) | SQL Lab tab hidden; `POST /api/v1/dashboard/` (beta header) → 403 "Workspace context is required" |
| 8 | `wsviewer` no cookie, `GET /api/v1/dashboard/` | `[]`; POST → 403 |
| 9 | `wsviewer` direct `GET /superset/sqllab/` (cookie set) | page renders but `POST /api/v1/sqllab/execute` → 403 |
| 10 | `wseditor` in beta, `GET /api/v1/dashboard/` (beta header) | dash 3 + the admin-created dash (membership replaces host visibility; Gamma sees dash 3 despite no owner relation) |
| 11 | click "Back to workspaces" | returns to `/workspaces/`; cookie cleared; nav back to picker |
| 12 | `wseditor` DELETE dash 3 (beta header) | 200 (editor, pk linked); then re-create a dash for later docs screenshots if desired |
| 13 | CLI regression: `& "$env:APPDATA\Python\Python314\Scripts\superset-ws.exe" --url http://localhost:8089 --token <jwt> members list beta` | lists admin, wsviewer, wseditor |
| 14 | Console create-workspace + add member + enter | new workspace appears in picker; entering it shows empty asset lists |

Fix any failures before proceeding (systematic-debugging skill; this plan's assumptions to double-check first: header selector in Task 6, FAB permission pair names in Task 3, `WorkspaceDAO.list()` shape in Task 5).

Delete the throwaway `dev/perm_probe.py` from the container.

### Commit

No commit (build artifacts are gitignored). Fixes from the matrix get their own commits with the task's convention.

---

## Task 8 — Docs

**Files**: `docs/superpowers/architecture.md` (this repo), `docs/superpowers/specs/2026-08-03-workspace-instance-model-design.md`, this plan file.

### Steps

1. `architecture.md` — add §18.2 "Phase 2 — workspace instance model" after the Phase 1.5 log: context model (workspace/picker, no global), capability table (derived-role permission sets, SQL Lab gating), nav rules (console-only picker, original tabs inside, back button), superuser semantics, `/me` listing, smoke evidence summary (matrix results), test counts.
2. Spec doc — set status to "Implemented (Phase 2)".
3. This plan — append a "Log" section at the bottom: per-task outcome, final test counts, deviations (if any).

### Commit

`docs(ws): phase 2 implementation log and status updates`

---

## Exit criteria

- All tasks committed on `feature/bigquery-dual-auth`.
- Full backend suite + 5 CLI green (record final counts in the plan log).
- Smoke matrix 1-14 green (rows 5, 12 may be re-run/cleaned).
- Grep guards clean (no global-mode identifiers in code).
- Spec + architecture + plan docs updated and committed.

## Open items / risks

- FAB permission pair names must be validated by the Task 3 probe against the actual smoke host before finalizing `WRITE_PAIRS`/`VIEWER_PAIRS`.
- Header back-button selector depends on the live `#main-menu` DOM; verified anchor exists, but re-verify after deploy.
- Backend test count changes (deleted `test_entrypoint_nav.py`, added scoping/security/nav cases) — record the new number.
- No unit-test infra for frontend; its correctness is covered by the build + smoke matrix.

---

## Log

All 8 tasks completed on `feature/bigquery-dual-auth`; one deviation (Task 3
pair set was incomplete — found live during Task 7, fixed, and re-smoked).

| Task | Outcome | Commit |
|---|---|---|
| 1 — Two-mode context model | Global mode deleted; `is_admin_user` superuser fallback; `/me` field name kept | `d19722d` |
| 2 — Enforcement rewrite | `apply_workspace_scoping` workspace-linked-only; picker/None → empty; write/execute matrices | `ee95128` |
| 3 — Capability injection | `WRITE_PAIRS`/`SQL_LAB_PAIRS`/`VIEWER_PAIRS` + `_canonical_permissions` + `sync_user` healing; 18 security tests | `493880e` |
| 4 — Nav + entrypoint cleanup | Picker hides all host categories; viewer hides SQL Lab; `register_top_level_nav` removed; `test_entrypoint_nav.py` deleted | `9ee2db9` |
| 5 — Console without global; superuser `/me` | `GLOBAL_WORKSPACE`/`is_global` removed from frontend; `/me` lists all workspaces for FAB Admins | `ba98d08` |
| 6 — Instance shell | `frontend/src/instance.ts` gate (redirect to console) + back button (`ws-back-button`); wired in `index.tsx` | `7b731d7` |
| 7 — Deploy + smoke matrix 1-14 | **All 14 rows green**; grep guards clean; probes deleted | — (no commit for artifacts) |
| 7 fix — SQL Lab pairs | `SQL_LAB_PAIRS` now mirrors Superset's `SQLLAB_ONLY_PERMISSIONS` (menu_access + SQLLab API + TabState/TableSchema); dedupe in `_canonical_permissions` | `33d0770` |
| 8 — Docs | architecture.md §18.2; spec status "Implemented (Phase 2)"; this log | docs commit |
| **Workspace-scoped RLS** | derived admin role gets scoped RLS perms; `rls.py` wraps `RLSRestApi` - workspace-owned rules only, `[WS:slug]:` name prefix, role/table pickers restricted, single-rule DELETE wrapped, picker-mode backstop keeps global RLS host-admin-only (spec `docs/superpowers/specs/2026-08-05-workspace-rls-design.md`) | `5313af4` |

### Final test counts

- Backend suite: **122 passing** (118 after T1 → 118 after T2 → 123 after T3 → 121 after T4 (deleted 	est_entrypoint_nav.py) → 122 after T5 (added
  superuser /me test) → 122 final after the SQL Lab pairs fix). Post-plan
  iterations raised it to **146 passing** (import/export + admin-gating +
  post-login landing tests).
- CLI suite: unchanged (5 passing).

### Post-plan iterations (after docs commit `0b90f5f`)

| Feature | Outcome | Commit |
|---|---|---|
| Back-button host theme match; "Slug" → "Workspace ID" label | emotion classes copied from a live host link button; form label + helper text | `828e451` |
| Picker as card grid + View All list | max 6 cards + create modal + server-side-paginated `WorkspaceList` (`per_page`, `count`) | `266d0a0`, `a03d32c` |
| Global-mode leftovers removed | deleted `WorkspacesPanel.tsx`; docstrings; "Available assets"; `create`/`switch` commands navigate | `b5c1e6f` |
| Workspace admin gating | `workspace_role`/`is_workspace_admin`; PATCH/DELETE/members/assets admin-only; Members UI `canMutate` | `1dd7ef9` |
| Non-admin list/detail scoping | members-only list; non-member detail 403 | `c06006a` |
| Picker mirrors welcome dashboards | card structure, status chip, "Created X · role" footer; `/me` status/created_on | `765b519` |
| Theme parity with host | exact `THEME_DEFAULT` seeds + Inter; dark/light pixel-verified | `9158ee8` |
| Header back button; contrast fix | removed header Select; `ConsoleHeader` inside ConfigProvider | `0bfd867`, `6e817ec` |
| UI-created dashboards linked | server-side `/dashboard/new/` link via after-request hook | `5446199` |
| Console header logo + card more-menu | logo; Edit/Delete modals (admin); `/me` description | `fd6110f` |
| Imported dashboards linked | `ImportDashboardsCommand.run` wrap; id-window linking | `dda9076` |
| **Post-login lands on picker** | after-request hook rewrites the default welcome 302 to `/workspaces/?login=1` + clears stale `ws_current` cookie; console forces picker + clears localStorage on the marker; deep-link `next` preserved | `11a6ed9` |
| **Workspace admin panel entry points** | the console admin panel (Members/Assets/Settings) was unreachable via normal navigation (card click → instance UI; back button clears first). Added: admin-only "Workspace settings" button in the host header (via `/me` role check, no workspace clear), "Open workspace" button in the console header, and "Manage" in the picker card menu (admin-only) | `1e7c3a2` (TBD) |
| **Settings button theming fix** | "Workspace settings" stayed on the fallback classes (`ant-btn ant-btn-link`) → `upgradeButtonClasses` guarded on the back button's id, so the settings button never adopted the emotion classes. Now keyed by each button's own id; settings button matches Superset's official link-button style exactly | `6f2e793` |
| **Settings entry moved into the console** | per feedback, the host-header "Workspace settings" button was removed; the settings entry now lives in the workspaces UI only (picker card ⋮ → Manage", admin-only) | `cdb8806` |
| **Add member feedback** | clicking "Add member" with an empty username silently did nothing (no validation). Now shows a warning toast, a labeled "exact match" placeholder and helper text describing the roles and the existing-user requirement | `4becb3b` |
| **Workspace-scoped Settings items** | CSS Templates/Themes/Annotation Layers per workspace (asset-link + view-function wraps), editor/admin write, viewer read-only; picker hides settings categories for derived-only users; RLS Security-menu fix; spec `docs/superpowers/specs/2026-08-05-workspace-settings-scoping-design.md` | `22acdd7` |

### Deviations

1. **Task 3 pair set incomplete (found live in Task 7)**: the initial
   `SQL_LAB_PAIRS` (`can_sqllab/Superset`, `can_sqllab_history/Superset`)
   did not grant Gamma-derived editors the SQL Lab **menu item**
   (`menu_access/SQL Lab`) or the **SQLLab REST API** permissions, so
   `wseditor` could not see or use SQL Lab. Fixed by mirroring Superset's
   `SQLLAB_ONLY_PERMISSIONS` (commit `33d0770`); also removed a duplicate
   `can_write/SavedQuery` pair that caused a UNIQUE constraint failure in
   `ab_permission_view_role` on permission re-sync (deduped in
   `_canonical_permissions`).
2. **Smoke prep**: the smoke container's admin user still held a beta
   membership + stale derived role from Phase 1.5; removed the membership row
   and the `[WS:beta]:admin` FAB role directly in the DB so the matrix's
   "FAB Admin with no membership" state held. The derived roles had zero
   permissions (never synced with the new capability code); a membership
   PATCH per workspace triggered `sync_user` and injected the pairs.
3. **Row 9 nuance**: `wsviewer`'s direct `GET /superset/sqllab/` redirects to
   welcome (SPA hides SQL Lab for viewers) rather than rendering — the
   execute API still returns 403, satisfying the security intent.

### Smoke matrix evidence (all PASS)

- Row 1: gate redirect to `/workspaces/` with no workspace (localStorage +
  cookie clean).
- Row 2: admin picker lists acme/beta/demo + role admin; no "Enter Global"
  card (had to hard-reload the console page once — the browser served a
  cached pre-Phase-2 console.js).
- Rows 3/4: admin in beta sees Dashboards/Charts/Datasets/SQL + back button;
  no Workspaces nav item.
- Row 5: POST dashboard → 201 id=4; auto-linked (beta list shows 1/3/4).
- Row 6: wseditor sees SQL; `/sqllab/` renders; execute db 1 → 200
  (`SELECT 1` → `[{"one":1}]`).
- Row 7: wsviewer hides SQL; POST dashboard → 403 "Workspace context is
  required".
- Row 8: wsviewer no-workspace GET → `[]`; POST → 403.
- Row 9: wsviewer execute → 403 "Database is not part of the active
  workspace".
- Row 10: wseditor GET dashboards → dash 3 + admin dash 4 (membership
  replaces host visibility).
- Row 11: back button → `/workspaces/`; `ws.current` + cookie cleared.
- Row 12: wseditor DELETE dash 3 → 200.
- Row 13: CLI `members list beta` → wsviewer (viewer), wseditor (editor);
  admin correctly absent (no membership).
- Row 14: console "Create and open" → smoke-p2 created, auto-entered,
  back button present; `/me` lists 4 workspaces.
| **Teams + LDAP user management** | declarative teams.yaml + teams apply; LDAP-driven lifecycle (onboard/transfer/offboard/deactivate); login hook + ldap-sync reconcile; live-verified against a real LDAP directory; spec `docs/superpowers/specs/2026-08-05-workspace-teams-ldap-design.md` | 0c69786 |
