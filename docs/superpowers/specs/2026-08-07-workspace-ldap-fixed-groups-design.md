# Workspace LDAP: Fixed Superset Group Vocabulary (v2)

Date: 2026-08-07
Status: Implemented

## Problem

v1 required IT to maintain per-team and per-workspace LDAP groups:
`cn=<team>-viewer/editor/admin` role groups plus optional
`cn=ws-<slug>-<role>` per-workspace overrides. The group inventory grows
linearly with teams and workspaces; changing a user's role means editing
the correct per-team group; per-workspace exceptions multiply the surface
area LDAP admins must understand.

v2 replaces that with a **fixed superset-owned vocabulary**: department
groups define *where* a user is a member; a small constant set of
`superset-*` groups defines *whether* they have access and *what* role
they hold.

## Goals

- IT onboarding = one action: add user to their department group(s).
- Role management = one action: add/remove the user to/from one of a
  fixed, documented set of `superset-*` groups.
- Group inventory constant regardless of team/workspace count.
- Deny-by-default: department membership alone grants nothing.

## Non-goals

- Self-service group requests in Superset (requests happen in the org's
  identity platform; Superset only consumes group membership).
- Backward compatibility with v1 schema/groups (clean cutover).
- Per-workspace or per-team role overrides via LDAP.

## Group model

### Department groups (LDAP-owned)

`cn=hr`, `cn=finance`, `cn=retail` (arbitrary names, declared per team in
the manifest). Membership in a department group makes the user a member
of that team and its declared workspaces — subject to the access gate
below. A department group carries no role meaning.

### Superset groups (fixed vocabulary, manifest-owned)

Declared in the manifest's `superset_groups:` section; DN → role. The
vocabulary is intended to be small and stable (the examples below are
the default set):

| Group | Role | Grants |
|---|---|---|
| `cn=superset-viewer` | viewer | Read-only access to the user's department workspaces |
| `cn=superset-editor` | editor | Read + create/edit dashboards and charts in the user's department workspaces |
| `cn=superset-ws-admin` | admin | Workspace admin (member/role management in their department workspaces) + team admin (create/retire workspaces under their departments) |

Roles are ordered: **admin > editor > viewer**. A user holding several
superset groups resolves to the highest.

### Access gate

- A user must hold **both** a department group (scope) and a superset
  group (role) to receive any membership.
- Department-only user → zero memberships (no access to anything).
- Superset-group-only user (no department) → zero memberships (nothing
  to scope over).

## Manifest schema v2

```yaml
version: 2
superset_groups:
  - group_dn: cn=superset-viewer,ou=groups,dc=hhhh,dc=com
    role: viewer
  - group_dn: cn=superset-editor,ou=groups,dc=hhhh,dc=com
    role: editor
  - group_dn: cn=superset-ws-admin,ou=groups,dc=hhhh,dc=com
    role: admin
teams:
  hr:
    title: HR
    description: HR department
    ldap_org_group: cn=hr,ou=groups,dc=hhhh,dc=com
    workspaces:
      - hr-selfservice
  finance:
    title: Finance
    description: Finance department
    ldap_org_group: cn=finance,ou=groups,dc=hhhh,dc=com
    workspaces:
      - finance-reporting
      - finance-ops
  retail:
    title: Retail
    description: Retail department
    ldap_org_group: cn=retail,ou=groups,dc=hhhh,dc=com
    workspaces:
      - retail-dashboards
```

Removed from v1: per-team `role_groups`, per-team
`default_workspace_role`, top-level `ldap_groups` (per-workspace
overrides).

## Resolution semantics

Per user, per sync run:

1. **Gate**: no held DN matches a `superset_groups` entry → desired
   memberships empty.
2. **Scope**: held DN matches a team's `ldap_org_group` → team membership
   (role `member`, or `admin` when `superset-ws-admin` held).
3. **Role**: for each workspace of each matched team, the resolved role
   is the highest-ranked superset group the user holds.
4. Membership rows are materialized as `source="ldap"` exactly as in v1.

Read-time effective role per workspace: maximum role across the user's
membership rows (LDAP and manual) — manual promotions continue to
override and survive re-syncs, as in v1.

## Sync engine changes

- `effective_role` / `desired_memberships` rewritten around the gate +
  fixed vocabulary; per-workspace and per-team map-row precedence
  branches removed.
- `LdapGroupMap` rows: superset groups stored with team_slug=NULL,
  workspace_slug=NULL, role set; org-group rows unchanged.
- Reconcile logic (only `source="ldap"` rows touched; deactivation when
  revoked>0 and zero memberships, manual rows protect) unchanged.
- Login hook (`auth_user_ldap` wrapping) unchanged.

## Migration & testing

1. LDAP fixture update: delete per-team role groups and per-workspace
   override group; create the three `superset-*` groups; assign existing
   users to the equivalent superset group (hreditor/fineditor/
   retaileditor → superset-editor, hrviewer/finviewer/retailviewer →
   superset-viewer, finadmin → superset-ws-admin); add a new hire in
   `cn=hr` with no superset group.
2. Rewrite `dev/teams.yaml` to v2; `teams apply`; run `ldap-sync`.
3. Live verification matrix:
   - viewer: read 200, dashboard POST 403, team workspace POST 403;
   - editor: read 200, dashboard POST 201 (auto-linked), team ops 403;
   - superset-ws-admin: dashboard POST 201, team workspace POST 201;
   - department-only user: no workspace memberships (picker empty,
     API access denied);
   - picker grouping per department;
   - manual override still survives a re-sync.
4. Backend unit tests updated: manifest v2 parsing/validation, gate
   semantics, resolution precedence, deactivation rules.
5. Docs: this spec to Implemented, plan Log entry, README §2.8 rewrite.
