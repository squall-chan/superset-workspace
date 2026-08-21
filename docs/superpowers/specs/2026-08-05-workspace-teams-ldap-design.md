# Teams Layer + LDAP-Driven User Management — Design

**Date**: 2026-08-05
**Status**: Implemented (2026-08-06)
**Author**: opencode session

## 1. Goal

Add the Preset-style **team** layer above workspaces (grouping, invites, default
role) and make **LDAP the primary driver of the user lifecycle** — onboarding,
department transfer, offboarding, and Superset team/workspace assignment — so
IT's only operational action is editing LDAP group memberships.

**Team creation itself is declarative and version-controlled, owned by IT**:
teams are declared in a Git-managed manifest (`teams.yaml`), reviewed and
applied by IT as code (GitOps); the sync engine converges Superset to the
manifest. LDAP supplies *who belongs* (group membership); the manifest
supplies *what exists* (teams, workspaces, default roles). No team is ever
created implicitly from LDAP discovery.

## 2. Decisions (user-approved)

| # | Decision |
|---|----------|
| D1 | Role groups live at the **department level** (`cn=<dept>-<role>`), applied across all of the department's team workspaces; per-workspace groups (`cn=ws-<slug>-<role>`) exist only for exceptions. |
| D2 | **Full offboarding deactivates the FAB account** (`active=False`); re-onboarding reactivates on the next group add. |
| D3 | Sync triggers: **login hook** (instant for active users) + **scheduled reconcile** (cron, default 15 min) via `superset-ws ldap-sync`. |
| D4 | Membership writes carry a `source` (`ldap` \| `manual`); manual overrides persist across LDAP syncs. |

## 3. Data model

```
ws_teams            (EXISTS, inert)  slug, title, description, timestamps
ws_workspaces       (EXISTS)         + team_id FK (nullable)   <- already in schema
ws_team_memberships (NEW)            team_id, user_id, team_role (admin|member),
                                     default_workspace_role, source, timestamps
ws_ldap_group_map   (NEW)            group_dn (unique), team_slug?, workspace_slug?,
                                     role?,  -- the APPLIED operational mapping,
                                     hydrated from the teams.yaml manifest
ws_memberships      (EXISTS)         + source column (ldap|manual, default manual)
```

**Manifest (`teams.yaml`) — the desired state, version-controlled, owned by
IT**:

```yaml
version: 1
teams:
  finance:
    title: Finance
    description: Finance department
    default_workspace_role: editor
    ldap_org_group: cn=Finance,ou=Departments,dc=corp,dc=com   # membership source
    role_groups:      # defaults to the cn=<dept>-<role> naming convention
      viewer: cn=Finance-viewer,ou=WorkspaceAccess,dc=corp,dc=com
      editor: cn=Finance-editor,ou=WorkspaceAccess,dc=corp,dc=com
      admin:  cn=Finance-admin,ou=WorkspaceAccess,dc=corp,dc=com
    workspaces:       # declared workspaces auto-created under the team
      - finance-ops
      - finance-reporting
ldap_groups:          # per-workspace exceptions + team admin + host admin
  - group_dn: cn=ws-acme-admin,ou=WorkspaceAccess,dc=corp,dc=com
    workspace: acme
    role: admin
  - group_dn: cn=team-acme-admin,ou=WorkspaceAccess,dc=corp,dc=com
    team: acme
    role: admin
```

The manifest is the single source of truth for **team existence, team
configuration, and the LDAP access mapping**; LDAP is the source of truth for
**membership**. The applied state lives in `ws_teams` / `ws_ldap_group_map` /
membership tables; `superset-ws teams apply` converges them to the manifest.

## 4. LDAP group design

Two axes, never mixed:

```
Organizational (structure)          Access-bearing (permissions)
  cn=Finance, cn=HR, ...              cn=<dept>-viewer|editor|admin      (3 per dept)
                                      cn=ws-<slug>-<role>                (exceptions)
                                      cn=team-<slug>-admin               (team admin)
                                      cn=superset-admins                 (host admin, break-glass)
```

- Grants only via groups; never direct user grants.
- `memberOf` nesting allowed (org group may contain access groups).
- IT maintains ~3 groups per department regardless of workspace count.
- **Org group = membership source, not team creation**: the org group
  referenced in the manifest supplies the team's member list. A team's
  existence and configuration come only from `teams.yaml`.
- An optional LDAP attribute `preset-team-slug` pins the team slug so a group
  rename does not orphan the team.

## 5. Mapping and role resolution

`ws_ldap_group_map` rows:
- `(cn=Finance-viewer, team=finance, role=viewer)` — dept-role row
- `(cn=ws-acme-admin, workspace=acme, role=admin)` — exception row
- `(cn=team-acme-admin, team=acme, role=admin)` — team-admin row
- `(cn=Finance, team=finance, role=member)` — org row (team membership + grouping)

`effective_role(workspace, user)` precedence:
1. per-workspace LDAP group (`ws-<slug>-<role>`)
2. department role group of the workspace's team
3. team `default_workspace_role`
4. manual membership (workspace admin exception) — overrides all of the above

Host roles: `AUTH_ROLES_MAPPING` is **not** applied — FAB's role-sync-at-login
(`AUTH_ROLES_SYNC_AT_LOGIN`) replaces the *whole* role set on login and would
wipe the extension-derived `[WS:*]` roles plus unmapped base roles, so it is
disabled (`False`). Host `Admin` promotion (`cn=superset-admins`, break-glass)
is therefore a **manual grant**: add the `Admin` role to the FAB user (e.g.
the `superset fab` CLI or a shell against `ab_user_role`) or via a one-time
bootstrap; it takes effect without a re-login role-sync.
Workspace roles are NEVER FAB-mapped — only extension-derived, keeping them
revocable and workspace-scoped.

## 6. Sync engine

**Login hook** (after FAB LDAP auth): read `memberOf` → apply map → upsert
memberships (`source=ldap`) → `sync_user` (derived roles). Instant for the
logging-in user.

**Scheduled reconcile** `superset-ws ldap-sync` (cron, default every 15 min) —
the enforcement loop:
0. **Apply the manifest (converge teams)**: for every team declared in
   `teams.yaml` — create if missing (title, description,
   `default_workspace_role`, declared workspaces auto-created under the team),
   update config if changed, hydrate `ws_ldap_group_map` rows. Teams present
   in Superset but **absent from the manifest are retired** (policy option in
   the manifest: default = detach workspaces to teamless, data preserved;
   optional hard delete with `--confirm`). No team is ever auto-created from
   LDAP discovery; LDAP groups not referenced by the manifest are reported by
   `--check`, never applied.
1. Fetch all in-scope users' LDAP group memberships.
2. Compute desired memberships per `ws_ldap_group_map` and role precedence
   (per-workspace group > dept role group > team default role).
3. Diff vs materialized rows: insert missing, update changed roles, **remove
   stale ldap-sourced memberships** (`source=manual` rows untouched).
4. `sync_user` for each affected user (derived-role reconciliation).
5. **Deactivate** (`active=False`) any FAB user with zero remaining
   memberships whose access previously came from LDAP (D2); reactivate on the
   next run when groups return.
6. Write an `AuditLogDAO` row per mutation (team/workspace/membership,
   actor=system, before/after).

**Server-side effect**: derived roles are read per request, so revocation
applies at the next request of any live session — no re-login needed.
Offboarding cutoff = reconcile interval (≤15 min, documented).

**Config**: `AUTH_LDAP_*` (TLS on, self-signed off), `AUTH_USER_REGISTRATION=True`
(first-login auto-creation), `AUTH_ROLES_SYNC_AT_LOGIN=False` — FAB's
role-sync-at-login replaces the whole role set, wiping derived `[WS:*]` roles
and unmapped base roles; the extension's own login hook reconciles memberships
and derived roles instead (step 1).

> **Divergence from this spec's earlier draft**: the draft claimed
> `AUTH_ROLES_SYNC_AT_LOGIN=True` with `AUTH_ROLES_MAPPING
> {cn=superset-admins: Admin}`. The shipped config uses `False` (see §4 for
> why); host `Admin` promotion is a manual FAB role grant, not an
> at-login mapping.

## 7. Operations — one action each

| Operation | IT action | Automation |
|---|---|---|
| **New department** | PR: add `finance` team block to `teams.yaml` (+ create `cn=Finance` / `cn=Finance-<role>` groups) | `teams apply`/ldap-sync step 0: team created, declared workspaces auto-created, members auto-provisioned |
| **Retire department** | PR: remove the team block from `teams.yaml` | `teams apply`: team retired (policy: workspaces detached, data preserved) |
| Onboard | add user to `cn=<dept>-<role>` (+ org group) | reconcile/login: create FAB user, team membership, workspace memberships with dept role, derived roles |
| Transfer | move user between dept groups | reconcile: revoke old-dept memberships + derived roles, grant new; audited |
| Offboard | remove user from all groups | reconcile: revoke everything, deactivate account |
| Role promotion | add `cn=ws-<slug>-admin` (or dept-admin) | next reconcile/login grants it |
| New workspace (ad-hoc) | none (LDAP side) | team admin creates it; all team members auto-provisioned with their dept role |
| New workspace (declared) | none (LDAP side) | declared in teams.yaml; reconcile auto-creates it under the team |
| Team admin | add `cn=team-<slug>-admin` | next reconcile sets team_role=admin |
| Manual exception | none (LDAP side) | workspace/team admin adds/overrides in the members UI (`source=manual`) |
| Group rename | rename `cn=Finance` → `cn=Finance-NA` | `preset-team-slug` attribute keeps the team stable; without it, a manifest edit re-pins the org group once (data untouched) |
| Group deletion | delete the org group | team retained (data preserved), workspaces become teamless (still functional), memberships revoked, `--check` flags it |

## 8. Admin journeys

```
L0 IT Identity team   -> owns teams.yaml (Git, PR-reviewed) + LDAP groups.
                        Apply = PR merge + teams apply / next ldap-sync.
L1 Host admin (once)  -> AUTH_LDAP_* config, initial teams.yaml, grant first
                        team admins, schedule ldap-sync cron. Then hands off.
L2 Team admin         -> team panel: create ad-hoc workspaces (auto-provision),
                        manual member exceptions. Never touches LDAP or YAML.
L3 Workspace admin    -> unchanged: members tab (manual), Settings scoping, RLS, assets.
```

## 9. API/UI/CLI surfaces

- Extension API: `/extensions/enterprise/teams` CRUD (team admin-gated, mirroring
  `_require_admin`); team memberships; invites (by username or auto-provision);
  workspace creation under a team.
- Console: picker groups workspaces by team; new team panel (Members / Workspaces /
  Settings tabs) reachable like the workspace panel.
- CLI (`superset-ws`):
  - `teams apply` — converge Superset to `teams.yaml` (create/update/retire
    teams, declared workspaces, LDAP mapping; dry-run by default,
    `--apply` to commit, `--confirm` for retirement)
  - `groups --check` — drift report: teams in DB not in manifest, LDAP groups
    not referenced, renamed/deleted groups
  - `ldap-sync` — the reconcile loop (membership enforcement, incl. team
    membership materialization from org groups)
  - `teams bootstrap` — import existing ungrouped workspaces into a team
  - `teams ...` — list/audit

## 10. Security & operational concerns

- **Latency**: offboarding cutoff ≤ reconcile interval; optional tighter FAB
  session lifetime for stricter SLAs.
- **Break-glass**: `cn=superset-admins` is FAB-mapped, never touched by the
  reconcile; documented emergency path (host admin can also disable the
  deactivation rule).
- **Manual override safety**: `source=manual` memberships survive LDAP syncs;
  only ldap-sourced rows are auto-revoked. A workspace admin can still remove a
  manual member.
- **TLS/self-signed**: `AUTH_LDAP_USE_TLS=True`, `AUTH_LDAP_ALLOW_SELF_SIGNED=False`
  in production.
- **Audit**: every lifecycle mutation is an `AuditLogDAO` row (system actor),
  viewable by team/workspace admins.
- **Failure modes**: LDAP unreachable → reconcile fails loudly, keeps last-good
  state (no mass revocation on LDAP outage); login sync degrades to allow
  (identity already authenticated by FAB) with a logged warning.
- **Group hygiene**: `teams.yaml` documents the intended map; drift between
  LDAP and the manifest is reported by `groups --check` (dry-run mode).

## 11. Testing & verification

- Unit: `effective_role` precedence matrix; membership upsert/revoke/stale
  removal; source-preservation; deactivation/reactivation rules; audit rows;
  CLI dry-run vs apply; **manifest convergence** (create/update/retire teams,
  declared workspaces, `--check` drift detection).
- Integration (fake LDAP directory in tests): onboard → memberships + derived
  roles; transfer → revoke+grant; offboard → deactivate; manual override
  survives a sync; `ldap-sync --check` detects drift.
- Live smoke (compose): configure a test LDAP (or directory fixture), run the
  three lifecycle flows as IT would, verify picker grouping, team panel,
  workspace access, RLS/settings scoping intact.

## 12. Flow walkthroughs (team creation & membership management)

Timeline traces for the full lifecycle. In every trace, the only human
actions are marked **IT** (LDAP) or **admin** (Superset); everything else is
automation.

### 12.1 New department goes live (declarative, GitOps)

```
T+0   IT:      PR on the identity repo: add the finance block to teams.yaml
                 teams:
                   finance:
                     title: Finance
                     default_workspace_role: editor
                     ldap_org_group: cn=Finance,ou=Departments,dc=corp,dc=com
                     workspaces: [finance-ops, finance-reporting]
               (PR review = the approval gate for team creation)
T+0   IT:      create cn=Finance, cn=Finance-viewer, cn=Finance-editor,
               cn=Finance-admin in LDAP (4 objects)
T+0   CI/CD:   PR merge runs superset-ws teams apply --apply
       Apply:  step 0 converges: creates ws_teams{finance}, hydrates the
               mapping, auto-creates finance-ops + finance-reporting
T+15m Cron:    ldap-sync materializes team memberships + workspace memberships
               for every current member (dept role group or default),
               sync_user per member (derived roles)
T+15m Users:   first Finance member logs in -> picker shows "Finance" section
               with both workspaces, correct role, everything scoped
```

Total human effort: **1 PR + 4 LDAP objects** — and the PR is the reviewable,
versioned record of the team's existence and configuration. The department is
fully operational before anyone asks for access.

### 12.2 Retire a department (declarative decommission)

```
T+0   IT:      PR: remove the finance block from teams.yaml
T+0   CI/CD:   teams apply --apply --confirm (retirement policy from the
               manifest: default detach workspaces to teamless, data kept)
       Apply:  team retired; declared workspaces detached (still functional,
               ungrouped); ldap-sourced memberships revoked on next ldap-sync
```

Retiring a team is as deliberate as creating one — reviewed, versioned,
reversible (re-adding the block restores it).

### 12.3 Hire (onboard)

```
IT:   add newhire to cn=Finance-viewer
T+0   login hook: FAB auto-creates the user (AUTH_USER_REGISTRATION), reads
      memberOf, materializes team membership + both workspaces as viewer,
      sync_user. First login already lands on the correct picker section.
OR    T+15m reconcile: same result without a login (account exists, active,
      provisioned before first login).
```

### 12.4 Transfer (Finance -> HR)

```
IT:   remove newhire from cn=Finance* groups; add to cn=HR-viewer
T+15m reconcile: diff engine revokes Finance team/workspace memberships
      (source=ldap) and the [WS:finance-*] derived roles, grants HR ones.
      Audit rows for every mutation. Live sessions lose Finance access at
      their next request (roles read per request).
```

### 12.5 Offboard

```
IT:   remove user from all groups
T+15m reconcile: zero memberships left -> revoke derived roles, deactivate
      account (active=False). Re-hire later = IT re-adds a group -> next
      reconcile reactivates and re-provisions.
```

### 12.6 Role change / promotion

```
IT:   add user to cn=ws-finance-admin
T+15m reconcile: per-workspace override (precedence 1) materializes as
      ws_memberships{finance-ops, admin, source=ldap}; sync_user upgrades
      the derived role. (No login needed.)
```

### 12.7 Manual exception (contractor, cross-dept secondment)

```
Team admin: members tab -> add username, role editor  (source=manual)
LDAP sync:  never touches this row; the contractor keeps the manual role even
            if they have no LDAP groups. Removing them = one UI click.
```

### 12.8 Design choices (made deliberately)

- **Materialized memberships, not virtual**: keeps `sync_user`, the role
  cache, member-list UI, and audit working unchanged; LDAP rows are
  refreshable snapshots.
- **Declarative teams over LDAP discovery**: team existence and configuration
  come only from the version-controlled `teams.yaml` (PR-reviewed, applied by
  IT). LDAP is never allowed to create teams implicitly — no "magic" teams,
  every team has a reviewable record. LDAP stays the membership source.
- **Convergence, not append**: `teams apply` reconciles to the manifest —
  creating, updating, AND retiring (removing a block decommissions the team).
- **Ad-hoc workspace creation stays human**: a team's workspace topology is a
  product decision, not an identity fact; the cost is one click and everyone
  is auto-provisioned into it (declared workspaces in the manifest are the
  automated path).
- **Rename safety**: `preset-team-slug` attribute keeps slug stability across
  group renames; without it a manifest edit re-pins the org group once (data
  untouched).

## 13. Out of scope

- Team-level billing/SSO/usage metrics (Preset Manager parity — n/a for a
  self-hosted extension).
- IdP-driven SCIM push (Phase 2 keeps `ws_scim_group_map` as an alternative
  ingestion path; LDAP group map is the primary path).
- Guest tokens / embedding.
