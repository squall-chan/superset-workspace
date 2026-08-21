# LDAP Fixed Superset Group Vocabulary (v2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace per-team/per-workspace LDAP role groups with a fixed `superset-*` group vocabulary (viewer/editor/ws-admin): department groups scope membership, superset groups gate access and resolve the role.

**Architecture:** `teams.yaml` becomes `version: 2` with a top-level `superset_groups:` list (DN → role, stored in `ws_ldap_group_map` with NULL team/workspace). The sync engine's `desired_memberships` gains a deny-by-default gate: no held superset group → no memberships; role = highest-ranked held superset group applied to every workspace of every department team the user belongs to. Reconcile/deactivation/audit machinery is untouched.

**Tech Stack:** Python 3.10, Flask-AppBuilder, SQLAlchemy, python-ldap (container), pytest (backend suite: `python -m pytest tests -q` from `superset-workspaces/backend`, currently 314 passed).

## Global Constraints

- Clean cutover: `version: 1` manifests and v1 keys (`role_groups`, `default_workspace_role` under teams, top-level `ldap_groups`) are rejected with `ManifestError`; v1 LDAP group rows are deleted by the existing stale-mapping cleanup.
- Only `source="ldap"` rows are ever touched by the sync; manual rows survive and win at read time (unchanged behavior).
- Role rank: `viewer < editor < admin` (`ROLE_RANK` in `sync.py`).
- Team membership is `member`, or `admin` when the user holds the `superset-ws-admin` group.
- No FAB user creation during sync (`user_missing` skip unchanged).
- Backend test run (from `superset-workspaces/backend`):
  `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests -q`
- Git super-repo root is `C:\Users\squal\Documents\Projects`; stage only own files with CWD-relative paths; `*.sh` must stay LF.

---
### Task 1: Manifest v2 — `superset_groups` vocabulary

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/manifest.py:74-169, 320-368, 466-473`
- Modify: `superset-workspaces/backend/tests/test_manifest.py` (whole file)

**Interfaces:**
- Consumes: `LdapGroupMapDAO.upsert(group_dn, team_slug=..., workspace_slug=..., role=...)`, `LdapGroupMapDAO.get`, `LdapGroupMapDAO.delete_missing`, `AuditLogDAO.record` (unchanged).
- Produces: manifest dict shape `{"version": 2, "superset_groups": [{"group_dn": str, "role": str}, ...], "teams": {slug: {"title", "ldap_org_group", "workspaces": [...]}}}`; `LdapGroupMap` rows for superset groups with `team_slug=None, workspace_slug=None, role=<role>`.

- [ ] **Step 1: Rewrite the manifest validation for version 2**

Replace `_validate_manifest` (lines 74-94), `_validate_team` (103-140) and delete `_validate_file_group` (143-169) with:

```python
def _validate_manifest(data: dict) -> None:
    if "version" not in data:
        raise _err("version", "missing")
    if data["version"] != 2:
        raise _err("version", f"unsupported version {data['version']!r}; expected 2")

    superset_groups = data.get("superset_groups") or []
    if not isinstance(superset_groups, list):
        raise _err("superset_groups", "expected a list")
    known_dns: dict[str, str] = {}
    for index, entry in enumerate(superset_groups):
        base = f"superset_groups[{index}]"
        if not isinstance(entry, dict):
            raise _err(base, "expected a mapping")
        dn = entry.get("group_dn")
        if not isinstance(dn, str) or not dn:
            raise _err(f"{base}.group_dn", "missing")
        _register_dn(known_dns, dn, f"{base}.group_dn")
        role = entry.get("role")
        if role not in VALID_ROLES:
            raise _err(f"{base}.role", f"invalid role {role!r}")

    teams = data.get("teams")
    if teams is None:
        teams = data["teams"] = {}
    if not isinstance(teams, dict):
        raise _err("teams", "expected a mapping of slug -> team spec")

    for slug, spec in teams.items():
        _validate_team(slug, spec, known_dns)


def _validate_team(slug: str, spec: object, known_dns: dict[str, str]) -> None:
    base = f"teams.{slug}"
    if not isinstance(spec, dict):
        raise _err(base, "expected a mapping")

    title = spec.get("title")
    if not isinstance(title, str) or not title:
        raise _err(f"{base}.title", "missing")

    org_dn = spec.get("ldap_org_group")
    if not isinstance(org_dn, str) or not org_dn:
        raise _err(f"{base}.ldap_org_group", "missing")
    _register_dn(known_dns, org_dn, f"{base}.ldap_org_group")

    # v1 keys are rejected outright (clean cutover).
    for key in ("role_groups", "default_workspace_role"):
        if key in spec:
            raise _err(f"{base}.{key}", f"v1 key not allowed in version 2 manifests")

    workspaces = spec.get("workspaces")
    if workspaces is not None:
        if not isinstance(workspaces, list):
            raise _err(f"{base}.workspaces", "expected a list of workspace slugs")
        for ws in workspaces:
            if not isinstance(ws, str) or not ws:
                raise _err(
                    f"{base}.workspaces", "expected a list of workspace slug strings"
                )
```

Also delete `_validate_file_group` (lines 143-169) and its docstring line entirely.

- [ ] **Step 2: Update `_validate_manifest` rejection of top-level `ldap_groups`** — not needed; it no longer exists in the code from Step 1.

- [ ] **Step 3: Converge superset group rows**

In `converge_teams` (line 248 onward), replace the `role_groups` loop (lines 328-338) and the `for entry in manifest.get("ldap_groups") or []:` loop (lines 340-368) with a single superset loop inserted after the org-group upsert:

```python
        org_dn = spec["ldap_org_group"]
        known_dns.add(org_dn)
        if _mapping_changed(org_dn, team_slug=slug):
            if not dry_run:
                _audit_mapping_upsert(org_dn, team_slug=slug)
            records.append(
                {"action": "mapping_upserted", "detail": f"{org_dn} -> team {slug}"}
            )

    for entry in manifest.get("superset_groups") or []:
        dn = entry["group_dn"]
        known_dns.add(dn)
        if _mapping_changed(dn, role=entry["role"]):
            if not dry_run:
                _audit_mapping_upsert(dn, role=entry["role"])
            records.append(
                {
                    "action": "mapping_upserted",
                    "detail": f"{dn} -> role {entry['role']}",
                }
            )
```

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/manifest.py:328-368`

- [ ] **Step 4: Update `_declared_dns`**

Replace the body of `_declared_dns` (lines 466-473) with:

```python
def _declared_dns(manifest: dict) -> set[str]:
    dns: set[str] = set()
    for spec in (manifest.get("teams") or {}).values():
        dns.add(spec["ldap_org_group"])
    for entry in manifest.get("superset_groups") or []:
        dns.add(entry["group_dn"])
    return dns
```

- [ ] **Step 5: Rewrite the manifest tests for v2**

Replace `VALID_MANIFEST` (test_manifest.py:36-59) with:

```python
VALID_MANIFEST = """
version: 2
superset_groups:
  - group_dn: cn=superset-viewer,ou=WorkspaceAccess,dc=corp,dc=com
    role: viewer
  - group_dn: cn=superset-editor,ou=WorkspaceAccess,dc=corp,dc=com
    role: editor
  - group_dn: cn=superset-ws-admin,ou=WorkspaceAccess,dc=corp,dc=com
    role: admin
teams:
  finance:
    title: Finance
    description: Finance department
    ldap_org_group: cn=Finance,ou=Departments,dc=corp,dc=com
    workspaces:
      - finance-ops
  hr:
    title: HR
    ldap_org_group: cn=HR,ou=Departments,dc=corp,dc=com
"""
```

Then make these edits to the parse tests:
- `test_parse_valid_manifest`: assert `manifest["version"] == 2`, `manifest["superset_groups"][1] == {"group_dn": "cn=superset-editor,ou=WorkspaceAccess,dc=corp,dc=com", "role": "editor"}`, `"role_groups" not in finance`, `"default_workspace_role" not in finance`, `"workspaces" not in manifest["teams"]["hr"]`, drop the `ldap_groups` assertion.
- `test_parse_requires_version`: keep.
- `test_parse_rejects_unsupported_version`: change to `version: 1` (now unsupported) — keep the same match on "version".
- `test_parse_missing_team_title`, `test_parse_missing_ldap_org_group`, `test_parse_workspaces_non_list`, `test_parse_invalid_yaml_raises_manifest_error`: change `version: 1` to `version: 2` in the YAML strings.
- Delete tests: `test_parse_bad_default_workspace_role`, `test_parse_bad_role_group_key`, `test_parse_ldap_group_exactly_one_of_workspace_or_team`, `test_parse_workspace_group_requires_role`, `test_parse_bad_role_in_file_group`, `test_parse_missing_group_dn`, `test_parse_role_groups_non_mapping`.
- `test_parse_duplicate_group_dn`: rewrite for v2 (org DN duplicated across teams, and org DN colliding with a superset group DN):

```python
def test_parse_duplicate_group_dn(tmp_path):
    with pytest.raises(ManifestError, match="duplicate"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups: []\nteams:\n"
                "  finance:\n    title: Finance\n"
                "    ldap_org_group: cn=shared,dc=corp,dc=com\n"
                "  hr:\n    title: HR\n"
                "    ldap_org_group: cn=shared,dc=corp,dc=com\n",
            )
        )
    with pytest.raises(ManifestError, match="duplicate"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups:\n"
                "  - group_dn: cn=org,dc=corp,dc=com\n    role: viewer\n"
                "teams:\n  finance:\n    title: Finance\n"
                "    ldap_org_group: cn=org,dc=corp,dc=com\n",
            )
        )


def test_parse_v1_keys_rejected_in_v2(tmp_path):
    with pytest.raises(ManifestError, match=r"teams\.finance\.role_groups"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups: []\nteams:\n  finance:\n"
                "    title: Finance\n    ldap_org_group: cn=x\n"
                "    role_groups:\n      viewer: cn=Finance-viewer\n",
            )
        )
    with pytest.raises(ManifestError, match=r"teams\.finance\.default_workspace_role"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups: []\nteams:\n  finance:\n"
                "    title: Finance\n    ldap_org_group: cn=x\n"
                "    default_workspace_role: editor\n",
            )
        )
    with pytest.raises(ManifestError, match=r"ldap_groups"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups: []\nteams: {}\n"
                "ldap_groups:\n  - group_dn: cn=ws-x\n    workspace: acme\n"
                "    role: admin\n",
            )
        )
```

- Add the unknown-top-level-key rejection (the third `test_parse_v1_keys_rejected_in_v2` case above references `ldap_groups`, which the new `_validate_manifest` would otherwise ignore):

```python
    allowed_top = {"version", "superset_groups", "teams"}
    for key in data:
        if key not in allowed_top:
            raise _err(key, f"unknown key (v1 key not allowed in version 2 manifests)")
```

- Add superset validation tests:

```python
def test_parse_superset_group_missing_dn(tmp_path):
    with pytest.raises(ManifestError, match=r"superset_groups\[0\]\.group_dn"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups:\n  - role: viewer\n",
            )
        )


def test_parse_superset_group_bad_role(tmp_path):
    with pytest.raises(ManifestError, match=r"superset_groups\[0\]\.role"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups:\n"
                "  - group_dn: cn=superset-root,dc=corp,dc=com\n    role: root\n",
            )
        )


def test_parse_superset_groups_not_a_list(tmp_path):
    with pytest.raises(ManifestError, match="superset_groups"):
        parse_manifest(
            _write(tmp_path, "version: 2\nsuperset_groups: not-a-list\n")
        )
```

Converge tests:
- `test_converge_dry_run_returns_planned_records_no_writes`, `test_converge_apply_creates_team_workspaces_and_mappings`: keep, but in the apply test replace the v1 assertions (lines 280-290) with:

```python
    org = LdapGroupMapDAO.get("cn=Finance,ou=Departments,dc=corp,dc=com")
    assert org is not None and org.team_slug == "finance" and org.role is None
    viewer = LdapGroupMapDAO.get("cn=superset-viewer,ou=WorkspaceAccess,dc=corp,dc=com")
    assert viewer is not None
    assert viewer.team_slug is None and viewer.workspace_slug is None
    assert viewer.role == "viewer"
    admin = LdapGroupMapDAO.get("cn=superset-ws-admin,ou=WorkspaceAccess,dc=corp,dc=com")
    assert admin is not None and admin.role == "admin"
    assert admin.team_slug is None and admin.workspace_slug is None
```

and drop the `team.default_workspace_role == "editor"` assertion (line 271) — assert `team.default_workspace_role is None` instead.
- `test_converge_updates_changed_team_config`: remove the `default_workspace_role="viewer"` seed and the `team.default_workspace_role == "editor"` assertion.
- `test_converge_retire_detach_detaches_workspaces_and_deletes_team`, `test_converge_retire_delete_requires_confirm`, `test_converge_retire_delete_applied_with_confirm`, `test_converge_audits_updates_retires_and_deletes`: change `"version: 1\nteams: {}"` to `"version: 2\nsuperset_groups: []\nteams: {}"` and drop `default_workspace_role` from seeds.
- `test_converge_deletes_mappings_absent_from_manifest`: keep (it already proves v1 rows are cleaned up by `delete_missing`).
- `test_converge_clears_omitted_default_workspace_role_and_description`: rewrite as a v2 test — a team DB row that still carries `default_workspace_role="editor"` (left over from v1) converges to None on first v2 apply:

```python
def test_converge_v2_clears_legacy_default_workspace_role(session, tmp_path):
    """A v1-era team row with default_workspace_role set converges to None on
    the first v2 apply (the manifest no longer carries the key)."""
    TeamDAO.create(
        slug="finance", title="Finance", default_workspace_role="editor"
    )
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    records = converge_teams(manifest, session=session, dry_run=False)
    updated = [r for r in records if r["action"] == "updated"]
    assert len(updated) == 1, records
    assert "default_workspace_role" in updated[0]["detail"]
    session.expire_all()
    team = TeamDAO.get_by_slug("finance")
    assert team.default_workspace_role is None
    records2 = converge_teams(manifest, session=session, dry_run=False)
    assert not any(r["action"] == "updated" for r in records2), records2
```

- `test_drift_report_lines`, `test_drift_report_empty_when_converged`: keep, they use `VALID_MANIFEST`.

- [ ] **Step 6: Run the manifest tests**

Run (from `superset-workspaces/backend`):
`$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests/test_manifest.py -q`
Expected: all pass (suite count changes; full suite still green at the end of Task 2).

- [ ] **Step 7: Commit**

```bash
git add superset-workspaces/backend/src/enterprise/workspaces/manifest.py superset-workspaces/backend/tests/test_manifest.py
git commit -m "feat(ws): manifest v2 - superset_groups fixed vocabulary

version: 2 rejects v1 keys (role_groups, default_workspace_role,
ldap_groups); superset_groups map DN -> role as global LdapGroupMap
rows (NULL team/workspace). Stale v1 rows cleaned by delete_missing."
```

---
### Task 2: DAO/model — allow global superset role rows

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/daos.py:422-443`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/models.py:168-175` (docstring)
- Modify: `superset-workspaces/backend/tests/test_daos.py` (LdapGroupMap upsert tests)

**Interfaces:**
- Consumes: nothing (Task 1 keeps working — `_mapping_changed`/`converge_teams` already handle NULL team/workspace rows).
- Produces: `LdapGroupMapDAO.upsert(group_dn, role="viewer")` — a global superset row with `team_slug=None, workspace_slug=None, role set`. This is a hard prerequisite for Task 3's `superset_role` (rows must be able to exist before the sync can read them).

- [ ] **Step 1: Relax the exactly-one-of invariant**

`LdapGroupMapDAO.upsert` (daos.py:423-443) currently raises when `(team_slug is None) == (workspace_slug is None)`. Replace the validation block (lines 436-443) with:

```python
        if team_slug is not None and workspace_slug is not None:
            raise ValueError(
                "LdapGroupMap requires exactly one of team_slug or workspace_slug"
            )
        if team_slug is None and workspace_slug is None and role is None:
            raise ValueError(
                "LdapGroupMap requires exactly one of team_slug or "
                "workspace_slug, or a role for a global superset group"
            )
        if workspace_slug is not None and role is None:
            raise ValueError(
                "LdapGroupMap role is required when workspace_slug is set"
            )
```

Update the class docstring (daos.py:406-411) to mention the global-superset-row form.

Update the `LdapGroupMap` model docstring (models.py:168-175) to match:

```python
class LdapGroupMap(Model):
    """LDAP group DN -> team / workspace / global superset role.

    Exactly one of ``team_slug``/``workspace_slug`` must be set, or — for a
    global superset vocabulary group — neither may be set while ``role`` is
    set. ``role`` is required when ``workspace_slug`` is set. The invariants
    are validated in the DAO, not as database constraints.
    """
```

- [ ] **Step 2: Extend the DAO tests**

In `tests/test_daos.py`, after the existing invariant tests (lines 271-283, which stay green unchanged: both-None-without-role still raises, both-set still raises), add:

```python
def test_ldap_group_map_upsert_global_superset_row():
    dn = "cn=superset-editor,ou=groups,dc=example,dc=com"
    mapping, created = LdapGroupMapDAO.upsert(dn, role="editor")
    assert created is True
    assert mapping.team_slug is None
    assert mapping.workspace_slug is None
    assert mapping.role == "editor"

    # Update clears team/workspace when moving an org row to global form.
    mapping2, created2 = LdapGroupMapDAO.upsert(dn, role="editor")
    assert created2 is False and mapping2.role == "editor"


def test_ldap_group_map_upsert_requires_role_for_global_row():
    with pytest.raises(ValueError, match="global superset"):
        LdapGroupMapDAO.upsert("cn=neither,ou=groups,dc=example,dc=com")
```

(Adjust to the file's existing test style/imports — the DAO tests use the `session` fixture pattern seen in the rest of `test_daos.py`.)

- [ ] **Step 3: Run the DAO tests**

From `superset-workspaces/backend`:
`$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests/test_daos.py -q`
Expected: all pass.

- [ ] **Step 4: Commit**

```bash
git add superset-workspaces/backend/src/enterprise/workspaces/daos.py superset-workspaces/backend/src/enterprise/workspaces/models.py superset-workspaces/backend/tests/test_daos.py
git commit -m "feat(ws): allow global superset role rows in LdapGroupMap

Exactly-one-of team/workspace relaxed: both may be NULL when role is
set (fixed superset vocabulary). Docstrings updated."
```

---
### Task 3: Sync engine — gate + fixed vocabulary resolution

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/sync.py:58-147, 415-421`
- Modify: `superset-workspaces/backend/tests/test_ldap_sync.py` (constants, `_seed`, resolution tests)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/api/teams.py:18-34` (docstring only)

**Interfaces:**
- Consumes: `desired_memberships(user: LdapUser, *, rows: list[LdapGroupMap], teams: dict[str, Team]) -> dict` (signature unchanged); `ROLE_RANK`.
- Produces: `superset_role(held_dns: set[str], rows: list[LdapGroupMap]) -> str | None` — highest-ranked held role row (rows with `role` set and both `team_slug`/`workspace_slug` None), or None. `effective_role` is removed. `__all__` exports `superset_role`.

- [ ] **Step 1: Replace `effective_role` with `superset_role` and rewrite `desired_memberships`**

Delete `effective_role` (sync.py:67-105) and replace `desired_memberships` (lines 108-147) with:

```python
def superset_role(held_dns: set[str], rows: list[LdapGroupMap]) -> str | None:
    """Highest-ranked superset vocabulary row held by the user.

    Superset groups are global rows: ``role`` set, both ``team_slug`` and
    ``workspace_slug`` NULL. Returns None when the user holds none — the
    access gate stays closed (no memberships at all).
    """
    best: str | None = None
    for row in rows:
        if (
            row.role is not None
            and row.team_slug is None
            and row.workspace_slug is None
            and row.group_dn in held_dns
        ):
            if best is None or ROLE_RANK[row.role] > ROLE_RANK[best]:
                best = row.role
    return best


def desired_memberships(
    user: LdapUser,
    *,
    rows: list[LdapGroupMap],
    teams: dict[str, Team],
) -> dict:
    """Desired memberships for ``user`` under the v2 model.

    Gate: the user must hold a superset vocabulary group; otherwise the
    desired set is empty (deny-by-default). Scope: team membership comes
    from org-group rows (``team_slug`` set, role NULL). Role: the single
    resolved ``superset_role`` applies to every workspace of every team
    the user belongs to; team role is ``admin`` when the resolved role is
    ``admin``, else ``member``.
    """
    held_dns = set(user.member_of)
    role = superset_role(held_dns, rows)
    if role is None:
        return {"team_memberships": {}, "workspace_memberships": {}}

    team_memberships: dict[str, str] = {}
    for row in rows:
        if row.team_slug and row.role is None and row.group_dn in held_dns:
            team_memberships.setdefault(
                row.team_slug, "admin" if role == "admin" else "member"
            )

    workspace_memberships: dict[str, str] = {}
    if team_memberships:
        workspaces = get_session().query(Workspace).all()
        for team_slug, team in teams.items():
            if team_slug not in team_memberships:
                continue
            for workspace in workspaces:
                if workspace.team_id != team.id:
                    continue
                workspace_memberships[workspace.slug] = role
    return {
        "team_memberships": team_memberships,
        "workspace_memberships": workspace_memberships,
    }
```

Update `__all__` (lines 415-421): replace `"effective_role"` with `"superset_role"`.

- [ ] **Step 2: Update the teams API docstring**

Replace teams.py:20-34 with:

```
Provisioning simplification: ``POST /teams/<slug>/workspaces`` materializes
baseline workspace memberships for every *manually managed* team member with
``source="manual"`` and ``role = team.default_workspace_role or "viewer"``.
LDAP-derived rows are the sync engine's job: membership comes from the
department org-group rows, the role from the fixed ``superset-*`` vocabulary
(``superset_role`` gate — no superset group means no access). Manual rows are
never touched by the sync engine, so the baseline is safe to re-provision and
the workspace is usable immediately after creation.

Members whose *team* membership is ``source="ldap"`` are skipped by the
baseline: they are provisioned by the next ``ldap-sync`` with the resolved
superset role, and a manual row here would block LDAP offboarding (the
deactivation gate refuses to deactivate a user holding a manual workspace
row). This keeps the API from fighting the sync engine.
```

- [ ] **Step 3: Rewrite the sync test fixtures for v2**

Replace the DN constants (test_ldap_sync.py:60-64) with:

```python
ORG_DN = "cn=eng,ou=groups,dc=corp,dc=com"
VIEWER_DN = "cn=superset-viewer,ou=groups,dc=corp,dc=com"
EDITOR_DN = "cn=superset-editor,ou=groups,dc=corp,dc=com"
ADMIN_DN = "cn=superset-ws-admin,ou=groups,dc=corp,dc=com"
UNKNOWN_DN = "cn=other,ou=groups,dc=corp,dc=com"
```

Replace `_seed` (lines 177-186) with:

```python
def _seed() -> Team:
    """Team eng, workspace eng-prod and the v2 mapping rows."""
    team = TeamDAO.create("eng", "Engineering")
    WorkspaceDAO.create("eng-prod", "Eng Prod", team_id=team.id)
    LdapGroupMapDAO.upsert(ORG_DN, team_slug="eng")
    LdapGroupMapDAO.upsert(VIEWER_DN, role="viewer")
    LdapGroupMapDAO.upsert(EDITOR_DN, role="editor")
    LdapGroupMapDAO.upsert(ADMIN_DN, role="admin")
    return team
```

- [ ] **Step 4: Rewrite the resolution tests**

Delete the `effective_role` precedence-matrix tests (lines 229-298) and replace with:

```python
# ---------------------------------------------------------------------------
# superset_role (v2 gate + fixed vocabulary)
# ---------------------------------------------------------------------------


def test_superset_role_none_when_no_vocabulary_row_held():
    rows = [_row(ORG_DN, team_slug="eng")]
    assert superset_role({ORG_DN}, rows) is None
    assert superset_role(set(), rows) is None


def test_superset_role_ignores_team_and_workspace_rows():
    rows = [
        _row("cn=role,ou=g,dc=x", team_slug="eng", role="viewer"),
        _row("cn=ws,ou=g,dc=x", workspace_slug="eng-prod", role="admin"),
    ]
    assert superset_role({"cn=role,ou=g,dc=x", "cn=ws,ou=g,dc=x"}, rows) is None


def test_superset_role_highest_held_vocabulary_row_wins():
    """Holding several superset groups resolves by rank (viewer < editor <
    admin), not by row order / DN sort."""
    rows = [
        _row("cn=superset-viewer,ou=g,dc=x", role="viewer"),
        _row("cn=superset-editor,ou=g,dc=x", role="editor"),
        _row("cn=superset-ws-admin,ou=g,dc=x", role="admin"),
    ]
    held = {r.group_dn for r in rows}
    assert superset_role(held, rows) == "admin"
    assert superset_role(held, list(reversed(rows))) == "admin"
    assert superset_role({"cn=superset-viewer,ou=g,dc=x"}, rows) == "viewer"
    assert superset_role({"cn=superset-editor,ou=g,dc=x"}, rows) == "editor"
```

Update the `desired_memberships` tests (lines 310-367):

```python
def test_desired_memberships_department_only_is_denied(fab_app, clean):
    """Gate: org-group membership alone grants nothing."""
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {"team_memberships": {}, "workspace_memberships": {}}


def test_desired_memberships_superset_group_only_is_denied(fab_app, clean):
    """Gate: superset group without a department has nothing to scope over."""
    _seed()
    user = LdapUser(uid="alice", member_of=[EDITOR_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {"team_memberships": {}, "workspace_memberships": {}}


def test_desired_memberships_org_plus_viewer(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, VIEWER_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {
        "team_memberships": {"eng": "member"},
        "workspace_memberships": {"eng-prod": "viewer"},
    }


def test_desired_memberships_org_plus_editor(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, EDITOR_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "member"}
    assert desired["workspace_memberships"] == {"eng-prod": "editor"}


def test_desired_memberships_admin_group_grants_team_and_workspace_admin(
    fab_app, clean
):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, ADMIN_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "admin"}
    assert desired["workspace_memberships"] == {"eng-prod": "admin"}


def test_desired_memberships_highest_held_vocabulary_group_wins(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, VIEWER_DN, ADMIN_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "admin"}
    assert desired["workspace_memberships"] == {"eng-prod": "admin"}


def test_desired_memberships_unmapped_groups_ignored(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[UNKNOWN_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {"team_memberships": {}, "workspace_memberships": {}}
```

- [ ] **Step 5: Update the `run_ldap_sync` tests for the v2 fixtures**

- `test_run_ldap_sync_onboards_user`: user `[ORG_DN, EDITOR_DN]`; expected `created: 2`; team role `member`; membership role `editor`; roles contain `[WS:eng-prod]:editor`; second run no-op. Everything else unchanged.
- `test_run_ldap_sync_updates_changed_roles`: `[ORG_DN, EDITOR_DN]` → `[ORG_DN, ADMIN_DN]`; expected `updated: 2`; team role `admin`; membership `admin`; `[WS:eng-prod]:admin` present, `:editor` absent.
- `test_run_ldap_sync_revokes_stale_ldap_rows_only`: change the final run to `[ORG_DN]` (gate closed: user lost the superset group but stays in the org) — same assertions: `revoked == 2`, `deactivated == 0` (manual eng-archive row survives), no team memberships, manual row intact.
- `test_run_ldap_sync_does_not_deactivate_plain_fab_user`: change run to `[ORG_DN]` — gate closed for a never-provisioned user with no memberships to revoke → `deactivated == 0`. Assertions unchanged.
- `test_run_ldap_sync_deactivates_user_with_revoked_ldap_memberships`: first run `[ORG_DN, EDITOR_DN]`, second run `[ORG_DN]` → `revoked == 2`, `deactivated == 1`, user inactive, `user.deactivated` audited.
- `test_run_ldap_sync_keeps_user_with_manual_membership_active`: run `[ORG_DN]`; `deactivated == 0`; user stays active.
- `test_run_ldap_sync_ignores_unmapped_group_dns`: run `[UNKNOWN_DN, ORG_DN, EDITOR_DN]`; `created == 2`.
- `test_run_ldap_sync_skips_missing_fab_user`: run `[ORG_DN, EDITOR_DN]`.
- `test_run_ldap_sync_dry_run_plans_without_writing`: run `[ORG_DN, EDITOR_DN]`; `created == 2`.
- `test_run_ldap_sync_reports_ldap_failure`: unchanged.
- `test_sync_user_on_login_syncs_one_user`: user `[ORG_DN, EDITOR_DN]`; `created == 2`.
- Add a gate-closed end-to-end test:

```python
def test_run_ldap_sync_denies_department_only_user(fab_app, clean, monkeypatch):
    """A user in the org group but no superset group is not provisioned."""
    from flask_appbuilder.security.sqla.models import User

    _seed()
    db = _session(fab_app)
    report = _run(monkeypatch, db, [LdapUser("alice", [ORG_DN])])
    assert report["created"] == 0 and report["revoked"] == 0
    db.expire_all()
    assert db.query(TeamMembership).count() == 0
    assert db.query(Membership).count() == 0
    assert not any(
        is_derived_role(r.name)
        for r in db.query(User).filter(User.username == "alice").one().roles
    )
```

- [ ] **Step 6: Run the sync tests, then the full suite**

From `superset-workspaces/backend`:
`$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests/test_ldap_sync.py -q`
Expected: all pass.
Then: `python -m pytest tests -q` — expected all green (count may differ from 314; note the new count).

- [ ] **Step 7: Commit**

```bash
git add superset-workspaces/backend/src/enterprise/workspaces/sync.py superset-workspaces/backend/src/enterprise/workspaces/api/teams.py superset-workspaces/backend/tests/test_ldap_sync.py
git commit -m "feat(ws): ldap sync gate + fixed superset vocabulary

desired_memberships: deny-by-default (no superset group -> no
memberships); department org groups scope; resolved superset role
applies to all department workspaces; team admin iff ws-admin held.
effective_role removed (superset_role replaces it)."
```

---
### Task 4: Dev fixtures + live verification against the smoke stack

**Files:**
- Rewrite: `superset-workspaces/dev/teams.yaml`
- Modify: `superset-workspaces/dev/ldap-3teams.ldif` (append superset groups + new hire; remove per-team role groups)
- Modify: `superset-workspaces/README.md` §2.8
- Modify: `docs/superpowers/specs/2026-08-07-workspace-ldap-fixed-groups-design.md` (status → Implemented)
- Modify: `docs/superpowers/plans/2026-08-05-workspace-teams-ldap-implementation.md` (add a Log entry pointing to this plan)

**Interfaces:**
- Consumes: Tasks 1-3 code (manifest v2, global superset rows, `superset_role`); live LDAP at `host.docker.internal:389` from `superset-ws-smoke` (base `dc=hhhh,dc=com`, bind `cn=admin,dc=hhhh,dc=com`/`123456`); `go-ldap-admin-openldap` container holds the directory.

- [ ] **Step 1: Rewrite `dev/teams.yaml` to v2**

Replace the whole file with:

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
  starrocks:
    title: StarRocks
    description: StarRocks department
    ldap_org_group: cn=starrocks,ou=groups,dc=hhhh,dc=com
    workspaces:
      - starrocks-main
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

- [ ] **Step 2: Update `dev/ldap-3teams.ldif`**

Append the three superset groups with members and a new hire (department-only):

```ldif
dn: cn=superset-viewer,ou=groups,dc=hhhh,dc=com
objectClass: groupOfUniqueNames
objectClass: top
cn: superset-viewer
uniqueMember: uid=hrviewer,ou=people,dc=hhhh,dc=com
uniqueMember: uid=finviewer,ou=people,dc=hhhh,dc=com
uniqueMember: uid=retailviewer,ou=people,dc=hhhh,dc=com
uniqueMember: uid=test2,ou=people,dc=hhhh,dc=com

dn: cn=superset-editor,ou=groups,dc=hhhh,dc=com
objectClass: groupOfUniqueNames
objectClass: top
cn: superset-editor
uniqueMember: uid=hreditor,ou=people,dc=hhhh,dc=com
uniqueMember: uid=fineditor,ou=people,dc=hhhh,dc=com
uniqueMember: uid=retaileditor,ou=people,dc=hhhh,dc=com
uniqueMember: uid=test1,ou=people,dc=hhhh,dc=com
uniqueMember: uid=test3,ou=people,dc=hhhh,dc=com

dn: cn=superset-ws-admin,ou=groups,dc=hhhh,dc=com
objectClass: groupOfUniqueNames
objectClass: top
cn: superset-ws-admin
uniqueMember: uid=finadmin,ou=people,dc=hhhh,dc=com

dn: uid=newhire,ou=people,dc=hhhh,dc=com
objectClass: inetOrgPerson
objectClass: organizationalPerson
objectClass: person
objectClass: top
uid: newhire
cn: New Hire
sn: Hire
mail: newhire@hhhh.com
userPassword: 123456

dn: cn=hr,ou=groups,dc=hhhh,dc=com
changetype: modify
add: uniqueMember
uniqueMember: uid=newhire,ou=people,dc=hhhh,dc=com
```

Add a `delete:` section listing the v1 groups to remove (role groups + override):

```ldif
dn: cn=starrocks-viewer,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=starrocks-editor,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=hr-viewer,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=hr-editor,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=ws-hr-selfservice-admin,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=finance-viewer,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=finance-editor,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=finance-admin,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=retail-viewer,ou=groups,dc=hhhh,dc=com
changetype: delete

dn: cn=retail-editor,ou=groups,dc=hhhh,dc=com
changetype: delete
```

- [ ] **Step 3: Apply the LDAP changes in the live directory**

Copy the LDIF into the openldap container and apply (the file is at `dev/ldap-3teams.ldif`; split as needed: one file for adds/changes, one for deletions):

```powershell
docker cp dev/ldap-3teams.ldif go-ldap-admin-openldap:/tmp/v2-groups.ldif
docker cp dev/ldap-3teams-delete.ldif go-ldap-admin-openldap:/tmp/v1-delete.ldif
docker exec go-ldap-admin-openldap ldapadd -x -D "cn=admin,dc=hhhh,dc=com" -w 123456 -f /tmp/v2-groups.ldif
docker exec go-ldap-admin-openldap ldapmodify -x -D "cn=admin,dc=hhhh,dc=com" -w 123456 -f /tmp/v1-delete.ldif
docker exec go-ldap-admin-openldap ldapsearch -x -b "ou=groups,dc=hhhh,dc=com" "(|(cn=superset-viewer)(cn=superset-editor)(cn=superset-ws-admin))" cn uniqueMember
```

Expected: 3 groups with the members above; old role groups gone; newhire present in `cn=hr` only.

- [ ] **Step 4: Deploy the new backend bundle and apply the manifest**

From `superset-workspaces\`: remove the zip, bundle, copy `workspaces-0.1.0.supx` to `dev\extensions\`, `docker restart superset-ws-smoke`, wait for `http://localhost:8089/health` to return 200 (PowerShell: `(Invoke-WebRequest -UseBasicParsing http://localhost:8089/health).StatusCode`).

Then copy the v2 manifest and a small apply runner into the container (the runner mirrors the proven `/tmp/run-sync-only.py` pattern — the extension's `superset_ws` CLI package is not installed inside the smoke image):

Create `C:\Users\squal\AppData\Local\Temp\opencode\run-apply.py` locally:

```python
import sys

sys.path.insert(0, "/app/superset_home/.local/lib/python3.10/site-packages")

from superset import db
from superset.app import create_app

app = create_app()
with app.app_context():
    from enterprise.workspaces.manifest import converge_teams, parse_manifest

    manifest = parse_manifest("/app/teams.yaml")
    records = converge_teams(manifest, session=db.session, dry_run=False)
    for record in records:
        print(record["action"], record["detail"])
```

```powershell
docker cp superset-workspaces/dev/teams.yaml superset-ws-smoke:/app/teams.yaml
docker cp "C:\Users\squal\AppData\Local\Temp\opencode\run-apply.py" superset-ws-smoke:/tmp/run-apply.py
docker exec superset-ws-smoke sh -c "cd /tmp && PYTHONPATH=/app/superset_home/.local/lib/python3.10/site-packages SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py python /tmp/run-apply.py"
```

Expected: no `created`/`updated` for teams (they exist); `mapping_upserted` for the 3 superset groups; `mapping_deleted` for all 10 v1 role/override groups.

- [ ] **Step 5: Re-sync and verify the matrix**

Run the sync (existing `/tmp/run-sync-only.py` in the container — or the CLI `ldap-sync` with `--db-url`):

```powershell
docker exec superset-ws-smoke sh -c "cd /tmp && PYTHONPATH=/app/superset_home/.local/lib/python3.10/site-packages SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py python /tmp/run-sync-only.py"
```

Expected report: `users_seen: 12` (11 + newhire), `created: ~17` (hreditor/hrviewer recreated from scratch since v1 rows were revoked), `user_missing: 1` (newhire has no FAB account; first-login auto-registration creates it), `errors: []`.

Then browser-verify (playwright, `Network.clearBrowserCache` first) the live matrix, logging in as each user (password `123456`):

| User | Groups held | Expected |
|---|---|---|
| hreditor | hr + superset-editor | hr-selfservice editor; dashboard POST 201 |
| hrviewer | hr + superset-viewer | hr-selfservice viewer; POST 403 |
| fineditor | finance + superset-editor | finance-reporting/ops editor; POST 201 |
| finviewer | finance + superset-viewer | viewer; POST 403 |
| finadmin | finance + superset-ws-admin | admin both ws; team workspace POST 201 |
| retaileditor | retail + superset-editor | retail-dashboards editor; POST 201 |
| retailviewer | retail + superset-viewer | viewer; POST 403 |
| newhire | hr only | no workspaces in picker; API read 403/empty |
| test1/test2/test3 | starrocks + superset-editor/viewer/editor | starrocks-main roles re-provisioned |

Also verify: picker shows departments grouped for fineditor; first login as newhire auto-registers (Gamma) and the next sync provisions nothing for it.

- [ ] **Step 6: Update docs and commit**

- Flip the spec status to Implemented (top of `docs/superpowers/specs/2026-08-07-workspace-ldap-fixed-groups-design.md`).
- Add a Log entry to `docs/superpowers/plans/2026-08-05-workspace-teams-ldap-implementation.md` (implemented 2026-08-07 via `docs/superpowers/plans/2026-08-07-workspace-ldap-fixed-groups-implementation.md`).
- Rewrite README §2.8: group model (department groups scope, `superset-viewer`/`superset-editor`/`superset-ws-admin` vocabulary with precedence admin > editor > viewer, deny-by-default gate), manifest v2 example, migration note (v1 per-team role groups retired).
- Record the live verification results in the plan Log file `docs/superpowers/plans/2026-08-07-workspace-ldap-fixed-groups-implementation.md` (create it with the results table).

```bash
git add superset-workspaces/dev/teams.yaml superset-workspaces/dev/ldap-3teams.ldif superset-workspaces/README.md docs/superpowers/specs/2026-08-07-workspace-ldap-fixed-groups-design.md docs/superpowers/plans/2026-08-05-workspace-teams-ldap-implementation.md docs/superpowers/plans/2026-08-07-workspace-ldap-fixed-groups-implementation.md
git commit -m "test(ws): v2 fixtures - superset groups + live verification

dev/teams.yaml v2 (superset_groups vocabulary), LDIF updates (3
superset groups, newhire department-only user, v1 groups removed).
Live matrix verified: viewer/editor/ws-admin/denied + picker.
Spec 2026-08-07 marked Implemented; README 2.8 rewritten."
```

---

## Log

Implemented 2026-08-07 (tasks 1-4; tasks 1-3 unit-tested in their commits, task 4 live-verified against the smoke stack). Live verification results below.

### Task 4 live verification (2026-08-07)

LDAP migration applied to go-ldap-admin-openldap: 3 superset groups added with exact members, newhire added (cn=hr only), 10 v1 role/override groups deleted (ldapsearch-confirmed). Bundle workspaces-0.1.0.supx rebuilt and redeployed to superset-ws-smoke (health 200).

Manifest apply (un-apply.py): mapping_upserted x3 (superset-viewer/editor/ws-admin), mapping_deleted x10 (all v1 rows); teams field-normalized (v2 drops default_workspace_role); no team created/retired.

Sync run 1 (/tmp/run-sync-only.py): {"users_seen": 12, "created": 2, "updated": 1, "revoked": 2, "deactivated": 0, "user_missing": 1, "errors": ["FAB user for LDAP uid 'newhire' not found; skipped (AUTH_USER_REGISTRATION auto-provisioning is out of scope)"]}. created: 2 deviates from the plan's ~17 estimate: the diff engine only created what was missing (test1 team + workspace rows); existing v1 rows converged in place (hreditor admin->editor update, admin's rows revoked - no deactivation because manual smoke-p2 membership exists). The newhire user_missing record is the designed representation of the skip, so errors carries exactly that one expected message.

Browser matrix (password 123456, cache cleared before each login):

| User | Groups held | Expected | Actual |
|---|---|---|---|
| hreditor | hr + superset-editor | hr-selfservice editor; POST 201 | PASS read 200 / create 201 / team POST 403 |
| hrviewer | hr + superset-viewer | viewer; POST 403 | PASS read 200 / create 403 / team 403 |
| fineditor | finance + superset-editor | both finance ws editor; POST 201 | PASS picker "Finance" section, finance-ops + finance-reporting as editor; read 200 / create 201 x2 / team 403 |
| finviewer | finance + superset-viewer | viewer; POST 403 | PASS read 200 / create 403 / team 403 |
| finadmin | finance + superset-ws-admin | admin both ws; team workspace POST 201 | PASS read 200 / create 201 / team workspace 201 (tmp-ws-1 created, deleted after) |
| retaileditor | retail + superset-editor | retail-dashboards editor; POST 201 | PASS read 200 / create 201 / team 403 |
| retailviewer | retail + superset-viewer | viewer; POST 403 | PASS read 200 / create 403 / team 403 |
| newhire | hr only | no workspaces; API read denied | PASS first login auto-registered (Gamma), picker "No workspaces yet", /me empty, read empty, create 403; next sync provisions nothing |
| test1 | starrocks + superset-editor | starrocks-main editor | PASS read 200 / create 201 / team 403 |
| test2 | starrocks + superset-viewer | starrocks-main viewer | PASS read 200 / create 403 / team 403 |
| test3 | starrocks + superset-editor | starrocks-main editor | PASS read 200 / create 201 / team 403 |

Sync run 2 (after newhire registration + tmp-ws-1 creation): created 3 = finance members auto-provisioned into the verification workspace tmp-ws-1 (correct v2 team-workspace behavior). Sync run 3 (after tmp-ws-1 deletion as admin): {"users_seen": 12, "created": 0, "updated": 0, "revoked": 0, "deactivated": 0, "user_missing": 0, "errors": []} - steady state.

Deviations / environment fixes (all documented in task-4-report.md):

- cn=starrocks held only test2 + admin live (plan assumed test1,test2,test3); test1/test3 were restored to the group during the migration so the starrocks matrix rows could be verified.
- test1's FAB account was inactive (leftover of the v1-era offboard test; the sync engine only deactivates, never re-activates); reactivated via DB before login verification.
- The login-hook sync logs "No module named 'ldap3'" in the smoke image (pre-existing; python-ldap only). Swallowed by design; the full sync path used by the task works.
- Commit does not include dev/ldap-3teams-migration.ldif (one-shot artifact, per the brief's commit list).