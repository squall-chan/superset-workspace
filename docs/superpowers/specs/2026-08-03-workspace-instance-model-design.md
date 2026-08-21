# Workspace Instance Model — Design (Phase 2)

Date: 2026-08-03
Status: Implemented (Phase 2)

## Background

Phase 1.5 delivered the workspace-as-container model: workspaces own members,
roles and linked assets; the host UI is scoped to the active workspace via the
`X-Workspace` header (`g.workspace`), and enforcement happens through read
filter wrapping, a write guard, a SQL Lab execution guard, and server-side nav
data.

Live verification of Phase 1.5 exposed three behaviors that do not match a
Preset-style multi-tenant product:

1. A "global mode" exists: FAB Admins without a workspace header operate in a
   global context where assets live outside any workspace and are visible
   across the platform.
2. Read scoping *intersects* workspace linkage with the host's owner-based
   visibility, so a dashboard created by member A is invisible to member B
   inside the same workspace.
3. Capabilities inside a workspace come from the user's host FAB role
   (e.g. a Gamma user never sees SQL Lab even as a workspace editor), so a
   workspace does not feel like an isolated instance.

This design removes global mode and makes each workspace behave like an
isolated instance whose management lives in a separate, higher layer.

## Goals

- Remove global mode entirely: every asset belongs to exactly one workspace;
  there is no "global" context for anyone, Admins included.
- Workspace management is a separate higher layer: the console at `/workspaces/`
  is the post-login landing and the only place workspaces are created and
  members are managed.
- Inside a workspace, the original Superset tabs (Dashboards, Charts, Datasets,
  SQL Lab) are unmodified and present; "Workspaces" is NOT a nav item at their
  layer. The only addition is a single "Back to workspaces" button.
- Workspace membership fully determines what a member sees and can do inside
  the workspace: all members see all linked assets; the workspace role
  (viewer/editor/admin) drives capabilities, overriding the host FAB role.
- FAB Admins act as workspace superusers: they can enter any workspace as
  `admin` even without a membership row.

## Non-Goals

- No data migration tooling for orphaned assets (manual linking via the
  console Assets tab is the migration path).
- No changes to workspace lifecycle (create/hibernate/reactivate/delete),
  membership API shape, or the CLI.
- No changes to cross-workspace sharing semantics beyond what the console
  Assets tab already provides (link/unlink).

## Context model

Two modes replace the previous three:

- **workspace** — the request carries a valid `X-Workspace` header; the
  resolver populates `g.workspace` (TTL-cached by slug, fail-closed 400/404).
  Role resolution: a membership row wins (viewer/editor/admin); a FAB Admin
  without a membership row resolves to `admin` (superuser); a non-member
  non-admin is rejected (403) before any asset logic runs.
- **picker** — no header, any user. There is no workspace context: host asset
  APIs return empty lists, writes are 403, and the UI is the console only.

Removed:

- `GLOBAL_WORKSPACE` / `__global__` special slug handling.
- The `is_global_user` global-mode branches in `resolve_context`,
  `apply_workspace_scoping`, `decide_write`, `decide_execute`, the write
  guard, the sqllab bootstrap filter, and the nav wrapper.
- The ability to create assets without a workspace header: POST/PATCH/DELETE
  with no header is 403 for everyone, Admins included.

Orphaned assets (existing rows with no `ws_workspace_assets` link): remain in
the DB, are invisible in all host lists, and appear only in the console Assets
tab (platform/admin capability) for linking into a workspace.

## Entry and navigation

- **Post-login landing:** with no active workspace (`ws_current` cookie and
  `localStorage ws.current` empty) the frontend redirects from any host page to
  the console at `/workspaces/`. The console shows no asset tabs: it is the
  higher layer (workspace list, create, enter, settings, members, assets).
- **Inside a workspace:** the nav is exactly the original tab set — Dashboards,
  Charts, Datasets, SQL Lab — with no "Workspaces" item at that layer. All host
  pages are scoped to the active workspace.
- **Back to workspaces:** a single button in the header area (next to the user
  menu), visible only while a workspace is active; it clears
  `ws.current` + `ws_current` and returns to the console.
- **Direct URL guard:** a deep link to a host page with no active workspace
  redirects to the console; with an active workspace the page opens scoped to
  it (fail-closed if the asset is not linked).

Server-side nav (`menu_data` wrapper) rules:

- picker mode → no asset tabs (console only).
- workspace mode → exactly the four original items; SQL Lab additionally gated
  by role (hidden for `viewer`).

## Enforcement (backend)

**Read scoping — replace, not intersect.** In workspace mode the wrapped host
access filter is bypassed and the query is scoped to
`asset_id IN (linked assets of the workspace)` for every member and superuser;
owner-based visibility no longer applies. In picker mode the result is empty.
Orphaned assets never appear in host lists.

**Write guard.** picker → 403 always. Workspace mode: `viewer` → 403 for all
writes and SQL executions; `editor`/`admin` → create allowed (with auto-link),
PATCH/DELETE allowed only on linked assets, SQL Lab execute allowed only
against linked databases. Superuser follows the `admin` rules.

**Capability injection — workspace role drives host permissions.** The derived
FAB roles (`[WS:<slug>]:editor|admin`) already synced by `security.py` get
extended permission sets so the host's own permission checks pass for members
(the host checks `can_write` etc. before the workspace guard runs):
`editor`/`admin` → `sql_lab`, `can_write` on dashboards/charts/datasets/
databases/saved queries; `viewer` → read-only. Derived roles remain additive
to the user's base FAB roles. The workspace scoping layers confine everything
to the active workspace, so a Gamma user who is an editor in beta gets SQL Lab
and create rights inside beta only.

**SQL Lab tab gating.** The `menu_data` wrapper hides SQL Lab for `viewer`
(and, in picker mode, hides all four tabs).

**Role cache.** `membership_role` gains the superuser case (FAB Admin, no
membership row → `admin`); cache key remains `(workspace_id, user_id)`.

## Testing and migration

- **Backend tests:** `test_scoping.py` updated for the two-mode model (global
  branches removed; picker read = empty, picker write = 403; workspace read =
  replace-filter; role gating including superuser; sql-lab tab gating).
  `test_context.py` updated (superuser resolution, `__global__` removal).
  `test_security.py` updated for extended derived-role permission sets.
  `test_entrypoint_nav.py` updated for the new nav rules. CLI tests unchanged.
- **Frontend:** console gains the "Back to workspaces" header button; the
  redirect gate replaces the current tab-hiding behavior; tests for gate and
  button.
- **Smoke verification matrix (container):** login → lands on console; create
  workspace → enter → full tab set with SQL Lab for an editor (Gamma user);
  viewer sees all linked assets read-only and no SQL Lab; superuser admin
  enters a customer workspace; deep link redirect; orphaned asset invisible in
  host lists; picker-mode API 403s.
- **Docs:** `docs/architecture.md` §18.2 — two-mode model supersedes the
  three-mode model, console-as-higher-layer, back-button nav model, capability
  injection; Phase 1.5 §18.1 stays as the historical log.
- **Commit sequence:** backend → frontend → smoke verify → docs.

## Open implementation notes (resolved during planning)

- Whether the derived roles currently grant any host permissions at all — the
  extended permission sets are the core of capability injection and will be
  enumerated per role in the plan.
- The exact insertion point of the "Back to workspaces" header button in the
  host SPA (header user-area extension point) — the plan will pin the host
  component.
