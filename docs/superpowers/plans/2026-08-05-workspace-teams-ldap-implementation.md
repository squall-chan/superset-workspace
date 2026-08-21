# Teams Layer + LDAP-Driven User Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the teams layer (declarative `teams.yaml`, team/workspace membership via LDAP groups, login + scheduled sync) and verify it end-to-end against the live LDAP server (`ldap://host.docker.internal:389`, base `dc=hhhh,dc=com`, bind `cn=admin,dc=hhhh,dc=com` / `123456`).

**Architecture:** Declarative manifest (`teams.yaml`, GitOps, applied by `superset-ws teams apply`) converges team existence/config; LDAP group membership (users' `memberOf`) drives membership materialization; `effective_role` precedence resolves workspace roles; `ldap-sync` (CLI/cron) + a FAB login hook enforce state; deactivation on full offboard. All enforcement reuses the existing `sync_user` derived-role machinery.

**Tech Stack:** Python 3.10+, Flask/FAB 5.x, SQLAlchemy, alembic, click CLI (`superset_ws`), PyYAML, `ldap3` (add to backend deps for the sync engine), React console.

## Global Constraints

- Test command (from `superset-workspaces/backend`): `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests -q`
- LDAP facts (verified live): base `dc=hhhh,dc=com`; people OU at `ou=people,dc=hhhh,dc=com` (users `test1`, `test2`, both `memberOf: cn=starrocks,ou=groups,dc=hhhh,dc=com`); groups OU at `ou=groups,dc=hhhh,dc=com` (existing group `cn=starrocks`, objectClass `groupOfUniqueNames`, currently no members); admin bind `cn=admin,dc=hhhh,dc=com`/`123456` works. LDAP config for smoke: `AUTH_LDAP_SERVER=ldap://host.docker.internal:389`, `AUTH_LDAP_USERNAME_FORMAT=uid=%s,ou=people,dc=hhhh,dc=com`, `AUTH_LDAP_SEARCH=ou=people,dc=hhhh,dc=com`, `AUTH_LDAP_UID_FIELD=uid`, `AUTH_LDAP_BIND_USER=cn=admin,dc=hhhh,dc=com`, `AUTH_LDAP_BIND_PASSWORD=123456`.
- Spec: `docs/superpowers/specs/2026-08-05-workspace-teams-ldap-design.md` (decisions D1–D4, manifest shape, precedence, §6 engine, §12 flows).
- Declarative-only team creation: teams are never auto-created from LDAP discovery; only `teams.yaml` creates/retires teams. LDAP groups supply membership only.
- `source` column on `ws_memberships` (and team memberships): `ldap|manual`; sync only reconciles `ldap` rows.
- Git add paths are CWD-relative (e.g. `superset-workspaces/backend/...` from `C:\Users\squal\Documents\Projects\superset-with-workspace-ds4v`).

---

### Task 1: Data model, migration, DAOs

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/models.py`
- Create: `superset-workspaces/backend/src/enterprise/workspaces/alembic/versions/0002_teams_ldap.py`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/daos.py`
- Test: `superset-workspaces/backend/tests/test_models.py`, `tests/test_daos.py`

**Interfaces:**
- Produces (used by Tasks 2–4):
  - `Team` gains `default_workspace_role` (String, nullable) and `retire_policy` (String, default `"detach"`).
  - `TeamMembership` (table `ws_team_memberships`): `id, team_id, user_id, team_role (admin|member), source (ldap|manual, default manual), created_on, changed_on`; unique (team_id, user_id).
  - `LdapGroupMap` (table `ws_ldap_group_map`): `id, group_dn (unique), team_slug?, workspace_slug?, role?, created_on`; exactly one of team_slug/workspace_slug non-null; `role` required when workspace_slug set.
  - `Membership` gains `source` (String, default `"manual"`).
  - DAOs: `TeamDAO` (get_by_slug/create/update/delete/list), `TeamMembershipDAO` (upsert/get/list_for_team/delete, source-aware), `LdapGroupMapDAO` (upsert by group_dn, list_all, delete_missing).

- [ ] **Step 1: Write the failing tests** — model round-trips (create Team with default_workspace_role; TeamMembership unique constraint; LdapGroupMap team/workspace exclusivity via DAO validation; Membership.source default) and DAO behavior (upsert, delete_missing).

- [ ] **Step 2: Run to verify fail** — models/DAOs don't exist yet.

- [ ] **Step 3: Implement models** (columns/relationships/tables + `__all__`), **migration 0002** (create the two tables, `ALTER TABLE ws_memberships ADD COLUMN source`, `ALTER TABLE ws_teams ADD COLUMN default_workspace_role`, `retire_policy`), **DAOs**.

- [ ] **Step 4: Pass + regression** — `python -m pytest tests/test_models.py tests/test_daos.py -q`, then full suite.

- [ ] **Step 5: Commit** — `feat(ws): teams + LDAP data model (team memberships, group map, source)`

---

### Task 2: Manifest (`teams.yaml`) + `teams apply` CLI convergence

**Files:**
- Create: `superset-workspaces/cli/src/superset_ws/manifest.py` (schema parse + validation)
- Modify: `superset-workspaces/cli/src/superset_ws/main.py` (commands `teams apply`, `groups check`, `teams bootstrap`)
- Modify: `superset-workspaces/cli/src/superset_ws/client.py` (teams endpoints)
- Modify: `superset-workspaces/cli/pyproject.toml` (add `PyYAML` dependency)
- Test: `superset-workspaces/cli/tests/test_manifest.py` (new)

**Interfaces:**
- `parse_manifest(path) -> dict` — validates against the spec's shape: `version`, `teams.{slug}.{title,description,default_workspace_role,ldap_org_group,role_groups.{viewer,editor,admin},workspaces[]}`, `ldap_groups[]` rows with `group_dn` + `workspace|team` + `role`. Raises `ManifestError` with line-level messages.
- `converge_teams(manifest, session, *, dry_run) -> list[dict]` — create/update/retire teams per manifest; auto-create declared workspaces under the team; hydrate `LdapGroupMap` (upsert by group_dn, delete rows absent from manifest); retirement policy `detach` (workspaces `team_id=None`) or `delete` (with confirm). Returns change records.
- CLI: `superset-ws teams apply [--file teams.yaml] [--apply] [--confirm]` (dry-run by default); `superset-ws groups check [--file]` (drift report: teams in DB not in manifest, LDAP group rows not referenced, workspaces without team); `superset-ws teams bootstrap --team <slug>` (attach ungrouped workspaces).

- [ ] **Step 1: Failing tests** — parse valid manifest; reject bad shapes; convergence: create team + declared workspaces + mapping rows; update config; retire with detach; dry-run produces no writes; drift check output.

- [ ] **Step 2: Verify fail.**

- [ ] **Step 3: Implement** `manifest.py`, CLI commands (client.py gains `teams` API calls), pyproject dep.

- [ ] **Step 4: Pass + regression** — `python -m pytest cli/tests -q` (from `superset-workspaces/cli`), backend suite unaffected.

- [ ] **Step 5: Commit** — `feat(ws): declarative teams.yaml + teams apply CLI convergence`

---

### Task 3: LDAP client + sync engine + login hook + `ldap-sync` CLI

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/ldap.py` (client)
- Create: `superset-workspaces/backend/src/enterprise/workspaces/sync.py` (engine)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py` or `scoping.py` (login hook wiring)
- Modify: `superset-workspaces/cli/src/superset_ws/main.py` (`ldap-sync` command)
- Modify: `superset-workspaces/backend/pyproject.toml` (add `ldap3` dependency)
- Test: `superset-workspaces/backend/tests/test_ldap_sync.py` (new; fake directory)

**Interfaces:**
- `ldap.py`:
  - `LDAPSettings.from_config()` — reads `AUTH_LDAP_*` (server, username_format, search, uid_field, bind_user, bind_password, use_tls).
  - `LDAPClient(settings)` with `bind()`, `list_users() -> list[LdapUser]` (search `AUTH_LDAP_SEARCH` base, filter `(uid=*)`, attributes `[uid, memberOf]`), `user_groups(uid) -> list[dn]`, `close()`. Fail-loud on bind/search errors (`LDAPError`).
- `sync.py`:
  - `effective_role(workspace_slug, user_id, memberships, group_map_rows) -> str` — precedence: per-workspace map row > dept role group (team's role_groups) > team default_workspace_role; manual memberships win at read time (handled by the caller: manual rows are never modified).
  - `sync_user_from_ldap(user: LdapUser, *, session, dry_run) -> list[dict]` — compute desired team + workspace memberships from the user's `memberOf` DNs vs `LdapGroupMap`; diff vs materialized `source=ldap` rows (insert/update/revoke); call `security.sync_user` for derived roles; deactivate (`active=False`) when zero memberships remain and the account was LDAP-provisioned; audit via `AuditLogDAO` (actor=None system).
  - `run_ldap_sync(*, session, dry_run) -> SyncReport` — iterate `LDAPClient.list_users()`, apply per-user, report counts (created/updated/revoked/deactivated/errors).
  - `sync_user_on_login(uid)` — the login-hook entry (same logic for one user, swallow errors with logged warning).
- Login hook: wrap `SecurityManager.auth_user_ldap` (module `flask_appbuilder.security.manager`) — after successful auth, call `sync_user_on_login(uid)`; registered idempotently from `register_scoping` (or entrypoint).

- [ ] **Step 1: Failing tests** — fake directory: `effective_role` precedence matrix (per-workspace > dept > default; manual untouched); user with groups → team + workspace memberships created (`source=ldap`); role change → update + derived-role resync; group removal → revoke; zero memberships → deactivate; audit rows written; dry-run no writes; unknown LDAP group DNs ignored.

- [ ] **Step 2: Verify fail.**

- [ ] **Step 3: Implement** ldap.py + sync.py + login hook + CLI `ldap-sync` (needs backend session; reuse the migrate-style DB wiring) + pyproject `ldap3`.

- [ ] **Step 4: Pass + regression** — full backend suite.

- [ ] **Step 5: Commit** — `feat(ws): LDAP sync engine (login hook, reconcile, deactivation)`

---

### Task 4: Teams REST API + `/me` extension

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/api/teams.py`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/api/workspaces.py` (`/me` gains teams)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py` (register API)
- Test: `superset-workspaces/backend/tests/test_teams_api.py` (new)

**Interfaces:**
- `TeamsAPI` (`class_permission_name = "WorkspaceTeams"`) under `/extensions/enterprise/teams`:
  - `GET /teams` — my teams + my team_role (any authenticated member; FAB Admin sees all).
  - `POST /teams` — create (host admin only).
  - `PATCH /teams/<slug>` — title, description, default_workspace_role (team admin or host admin).
  - `POST /teams/<slug>/members` — assign user (username) with team_role + optional default_workspace_role, `source=manual`; team admin gated (mirrors `_require_admin`).
  - `DELETE /teams/<slug>/members/<user_id>` — team admin.
  - `POST /teams/<slug>/workspaces` — create workspace under the team; auto-provision all team members with `effective_role` (`source=ldap` for group-derived, `manual` default) — team admin.
  - `GET /teams/<slug>` — team detail + members + workspaces (team admin).
- `/me` result gains `teams: [{slug, title, role}]`.

- [ ] **Step 1: Failing tests** — gates (host admin create; team admin member ops; non-admin 403); member assign + auto-provision on workspace creation; `/me` includes teams.

- [ ] **Step 2: Verify fail.**

- [ ] **Step 3: Implement** teams.py API + `/me` + entrypoint registration.

- [ ] **Step 4: Pass + regression.**

- [ ] **Step 5: Commit** — `feat(ws): teams REST API and /me teams`

---

### Task 5: Console UI — picker grouping + team panel

**Files:**
- Modify: `superset-workspaces/frontend/src/api.ts` (teams endpoints + types)
- Modify: `superset-workspaces/frontend/console/components/Picker.tsx` (group cards by team)
- Create: `superset-workspaces/frontend/console/components/TeamPanel.tsx` (Members / Workspaces / Settings tabs)
- Modify: `superset-workspaces/frontend/console/App.tsx` (route to team panel; header)

- [ ] **Step 1: Implement** (frontend has no test harness — verify by build + live smoke): api.ts types/functions; picker sections per team (team header + cards; ungrouped section "Ungrouped"); TeamPanel with members table (assign/remove, role), workspaces (create under team), settings (title/default role). Reuse Members.tsx/WorkspaceList.tsx/Settings.tsx patterns.
- [ ] **Step 2: Build** — `npm run build` (via the bundle step) succeeds.
- [ ] **Step 3: Commit** — `feat(ws): console team panel and picker grouping`

---

### Task 6: Smoke config — LDAP auth wiring + password reset

**Files:**
- Modify: `superset-workspaces/dev/superset_config.py` (AUTH_LDAP block from the provided config + `AUTH_TYPE=AUTH_LDAP`, `AUTH_USER_REGISTRATION=True`, `AUTH_ROLES_SYNC_AT_LOGIN=True`)
- Modify: `superset-workspaces/dev/docker-compose.smoke.yml` only if needed (LDAP container already runs on the host)

- [ ] **Step 1: Reset test user passwords** via the admin bind (`ldapmodify` replacing `userPassword` for `uid=test1,uid=test2` to `123456`) so LDAP login is testable.
- [ ] **Step 2: Update superset_config.py** with the provided LDAP config.
- [ ] **Step 3: Redeploy + restart**; verify LDAP login: `test1`/`123456` logs in (FAB auto-registers the user), `test2` too; host `admin`/`admin` still works (DB auth fallback is lost with AUTH_LDAP — keep `AUTH_TYPE=AUTH_LDAP` and re-create admin via CLI if needed; verify host admin path).
- [ ] **Step 4: Commit** — `chore(ws): smoke LDAP auth config (test1/test2 provisioned)`

---

### Task 7: Live LDAP end-to-end verification

**Files:** none (verification); prepare `teams.yaml` in the smoke workspace.

- [ ] **Step 1: Prepare directory + manifest** — in LDAP (via admin bind): add `cn=starrocks-viewer`, `cn=starrocks-editor` (groupOfUniqueNames under `ou=groups`); ensure `cn=starrocks` members `uid=test1` (uniqueMember). Manifest:
  ```yaml
  version: 1
  teams:
    starrocks:
      title: StarRocks
      default_workspace_role: editor
      ldap_org_group: cn=starrocks,ou=groups,dc=hhhh,dc=com
      role_groups:
        viewer: cn=starrocks-viewer,ou=groups,dc=hhhh,dc=com
        editor: cn=starrocks-editor,ou=groups,dc=hhhh,dc=com
      workspaces: [starrocks-main]
  ```
- [ ] **Step 2: `teams apply`** (dry-run shows creates; `--apply`) — team + declared workspace exist; mapping hydrated.
- [ ] **Step 3: `ldap-sync`** — test1/test2 get team membership + workspace membership with role from their groups; `sync_user` derived roles present; picker (login as test1) shows the StarRocks team section; workspace opens with scoping intact.
- [ ] **Step 4: Lifecycle flows** (live):
  - onboard: create `uid=test3` (memberOf starrocks-editor) → sync → auto-provisioned; login as test3.
  - role change: move test1 to `cn=starrocks-admin` (add group) → sync → derived role upgrade.
  - transfer: move test1 to a second team's groups → sync → old memberships revoked, new granted.
  - offboard: remove test1 from all groups → sync → zero memberships → deactivated; login fails.
- [ ] **Step 5: Manual-override check** — team admin manually adds a user (source=manual) → `ldap-sync` leaves the row intact.
- [ ] **Step 6: Record** — plan Log row + hashes.

---

### Task 8: Documentation

**Files:**
- Modify: `superset-workspaces/README.md` (§2.8 teams + LDAP)
- Modify: `docs/architecture.md` (implementation log row)
- Modify: `docs/superpowers/plans/2026-08-03-workspace-instance-model.md` (plan Log row, byte-safe append)
- Modify: `docs/superpowers/specs/2026-08-05-workspace-teams-ldap-design.md` (status → Implemented)

- [ ] **Step 1: README §2.8** — declarative teams (teams.yaml, teams apply), LDAP lifecycle (groups, sync, precedence), admin journeys L0–L3.
- [ ] **Step 2: architecture + plan Log + spec status.**
- [ ] **Step 3: Commit** — `docs(ws): teams + LDAP provisioning docs`

---

## Log

- **2026-08-07** — v1 vocabulary (per-team role groups + per-workspace overrides) retired; superset-group vocabulary v2 implemented and live-verified via docs/superpowers/plans/2026-08-07-workspace-ldap-fixed-groups-implementation.md (implemented 2026-08-07).