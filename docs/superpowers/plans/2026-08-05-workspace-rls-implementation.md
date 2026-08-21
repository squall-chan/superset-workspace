# Workspace-Scoped Row Level Security Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a workspace admin manage the RLS rules that apply inside their workspace through the existing host Security → Row Level Security page, with everything scoped to the active workspace and global RLS remaining host-admin-only.

**Architecture:** Implicit ownership via role-set — a rule belongs to workspace W iff every attached role is one of W's three derived roles (`[WS:<slug>]:viewer|editor|admin`). The derived admin role is granted scoped FAB permission pairs; a new module `enterprise/workspaces/rls.py` wraps the host `RLSRestApi` methods to filter/validate per workspace context; `scoping._write_guard` gains a backstop that denies RLS writes in picker mode to callers whose access derives only from `[WS:*]` roles. Host RLS evaluation is untouched.

**Tech Stack:** Python 3.10+, Flask, Flask-AppBuilder 5.x, SQLAlchemy, pytest (existing harness: `superset_core` stub + `fab_app` fixture with SQLite FAB tables).

## Global Constraints

- Test command (from `superset-workspaces/backend`): `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests -q`
- Commit from repo root `C:\Users\squal\Documents\Projects\superset-with-workspace-ds4v` (branch `feature/bigquery-dual-auth`); stage only the extension's files.
- Ownership predicate: `rule_owned_by(rule, ws)` = rule has ≥1 roles AND every role name ∈ `{[WS:<slug>]:viewer, [WS:<slug>]:editor, [WS:<slug>]:admin}`.
- Names stored as `[WS:<slug>]: <name>` (host `name` column unique; prefix ≤ 255 chars).
- Access: workspace mode → RLS API requires workspace role `admin`; picker mode → allowed only for FAB `Admin` or a non-derived role holding `can_write` on "Row Level Security".
- Spec: `docs/superpowers/specs/2026-08-05-workspace-rls-design.md` (decisions D1–D4).

---

### Task 1: Grant derived admin roles the RLS permission pairs

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/security.py` (add `RLS_PAIRS` after the `SQL_LAB_PAIRS` block, i.e. before `VIEWER_PAIRS`; change `_canonical_permissions`; add `"RLS_PAIRS"` to `__all__`)
- Test: `superset-workspaces/backend/tests/test_security.py` (append two tests at the end of the "Derived-role capability injection" section)

**Interfaces:**
- Consumes: existing `WRITE_PAIRS`, `SQL_LAB_PAIRS`, `VIEWER_PAIRS`, `_canonical_permissions(role_level, session)`, `sync_user(user_id)`.
- Produces: `RLS_PAIRS: tuple[tuple[str, str], ...]` — `(("can_read", "Row Level Security"), ("can_write", "Row Level Security"), ("menu_access", "Row Level Security"))`. Admin derived roles get `WRITE_PAIRS + SQL_LAB_PAIRS + RLS_PAIRS`; editor gets `WRITE_PAIRS + SQL_LAB_PAIRS`; viewer gets `VIEWER_PAIRS`. Used by Task 3's `decide_rls_access` via `has_global_rls_write` (which reads the *permission* rows, not this constant).

- [ ] **Step 1: Write the failing tests**

Append to `superset-workspaces/backend/tests/test_security.py` (after `test_derived_role_skips_missing_permission_rows`, line ~375):

```python
def test_derived_admin_gets_rls_perms(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "Row Level Security"),
        ("can_write", "Row Level Security"),
        ("menu_access", "Row Level Security"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "admin")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:admin")
    assert ("can_read", "Row Level Security") in pairs
    assert ("can_write", "Row Level Security") in pairs
    assert ("menu_access", "Row Level Security") in pairs


def test_derived_editor_and_viewer_exclude_rls_perms(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "Row Level Security"),
        ("can_write", "Row Level Security"),
        ("menu_access", "Row Level Security"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    editor_id = resolve_user_id("u1")
    viewer_id = resolve_user_id("u2")
    MembershipDAO.upsert(ws.id, editor_id, "editor")
    MembershipDAO.upsert(ws.id, viewer_id, "viewer")
    assert sync_user(editor_id) is True
    assert sync_user(viewer_id) is True

    editor_pairs = _derived_role_perms(fab_app, "[WS:prod]:editor")
    viewer_pairs = _derived_role_perms(fab_app, "[WS:prod]:viewer")
    assert ("can_read", "Row Level Security") not in editor_pairs
    assert ("can_write", "Row Level Security") not in editor_pairs
    assert ("can_read", "Row Level Security") not in viewer_pairs
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `python -m pytest tests/test_security.py -q -k "rls_perms"` (from `superset-workspaces/backend` with the env vars from Global Constraints)
Expected: 2 failed — `("can_read", "Row Level Security") not in pairs` (the admin role currently gets only `WRITE_PAIRS + SQL_LAB_PAIRS`).

- [ ] **Step 3: Implement**

In `superset-workspaces/backend/src/enterprise/workspaces/security.py`, insert after the `SQL_LAB_PAIRS` tuple (after line 100, before the `VIEWER_PAIRS` comment at line 102):

```python
#: RLS management pairs granted to derived admin roles. Scope is enforced by
#: ``rls.install_rls_scoping`` — the permission itself is inert outside a
#: workspace context (picker mode stays host-admin-only via the backstop in
#: ``scoping._write_guard``).
RLS_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_read", "Row Level Security"),
    ("can_write", "Row Level Security"),
    ("menu_access", "Row Level Security"),
)
```

Replace `_canonical_permissions`'s pair selection (lines 135-140):

```python
    pairs = (
        WRITE_PAIRS + SQL_LAB_PAIRS
        if role_level in ("editor", "admin")
        else VIEWER_PAIRS
    )
```

with:

```python
    if role_level == "admin":
        pairs = WRITE_PAIRS + SQL_LAB_PAIRS + RLS_PAIRS
    elif role_level == "editor":
        pairs = WRITE_PAIRS + SQL_LAB_PAIRS
    else:
        pairs = VIEWER_PAIRS
```

Add `"RLS_PAIRS"` to the module `__all__` list (after `"ROLE_SEP"`).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_security.py -q -k "rls_perms"`
Expected: 2 passed.

- [ ] **Step 5: Run the full security module suite (regression)**

Run: `python -m pytest tests/test_security.py -q`
Expected: all pass (existing admin/editor/viewer pair tests still hold — `test_derived_admin_gets_same_capabilities_as_editor` only asserts membership of seeded pairs, no `len()`).

- [ ] **Step 6: Commit**

```bash
git add superset-workspaces/backend/src/enterprise/workspaces/security.py superset-workspaces/backend/tests/test_security.py
git commit -m "feat(ws): grant derived admin roles scoped RLS permissions"
```

---

### Task 2: RLS module — pure predicates, access decision, payload validation

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/rls.py` (constants + pure functions; ends with a marker comment `# --- Task 3: RLSRestApi method wrappers + installer ---` that Task 3 replaces)
- Create: `superset-workspaces/backend/tests/test_rls.py` (module-scoped `fab_app` fixture + `clean` fixture + pure-function tests)

**Interfaces:**
- Consumes: `WorkspaceAssetDAO`, `get_session` (daos.py); `Workspace` (models.py); `is_admin_user`, `resolve_context` (scoping.py); `derived_role_name`, `is_derived_role` (security.py).
- Produces (used by Task 3 and the wrappers):
  - `prefixed_rule_name(slug: str, name: str) -> str`
  - `rls_role_names(slug: str) -> set[str]`
  - `rule_owned_by(rule: Any, workspace: Workspace) -> bool`
  - `has_global_rls_write(user: Any) -> bool`
  - `decide_rls_access(ctx: dict, user: Any) -> tuple[bool, str | None]`
  - `validate_rls_payload(payload: dict, workspace: Workspace, *, require_required: bool = True) -> list[str]`
  - `filter_rls_list_payload(payload: dict, workspace: Workspace) -> dict`
  - `rule_dict_owned(item: dict | None, workspace: Workspace) -> bool`

- [ ] **Step 1: Write the failing tests**

Create `superset-workspaces/backend/tests/test_rls.py`:

```python
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""RLS scoping tests (spec 2026-08-05): ownership predicates, access
decision, payload validation, and the RLSRestApi wrappers."""

from __future__ import annotations

import sys
import types

import pytest

from enterprise.workspaces.daos import (
    MembershipDAO,
    WorkspaceAssetDAO,
    WorkspaceDAO,
    set_session_factory,
)


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    db_path = tmp_path_factory.mktemp("rls") / "security.db"
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="test-secret",
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{db_path}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        WTF_CSRF_ENABLED=False,
    )
    db = SQLA(app)
    with app.app_context():
        AppBuilder(app, db.session)
        FABBase.metadata.create_all(db.engine)
        set_session_factory(lambda: db.session)
    yield app
    with app.app_context():
        set_session_factory(None)


@pytest.fixture()
def clean(fab_app):
    """Wipe extension tables, derived roles, and permission rows between
    tests; keeps the application context open for the duration."""
    from flask_appbuilder.security.sqla.models import (
        Permission,
        PermissionView,
        Role,
        User,
        ViewMenu,
    )

    from enterprise.workspaces.models import (
        AuditLog,
        Membership,
        Team,
        Workspace,
        WorkspaceAsset,
    )
    from enterprise.workspaces.security import ROLE_PREFIX

    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        db.query(AuditLog).delete()
        db.query(WorkspaceAsset).delete()
        db.query(Membership).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        for user in db.query(User).all():
            user.roles = [r for r in user.roles if not r.name.startswith(ROLE_PREFIX)]
        db.query(Role).filter(Role.name.like(f"{ROLE_PREFIX}%")).delete()
        db.query(PermissionView).delete()
        db.query(Permission).delete()
        db.query(ViewMenu).delete()
        db.commit()
        yield


def _add_derived_roles(fab_app, slug: str) -> dict[str, int]:
    """Create the three derived FAB roles; return {level: role_id}."""
    from flask_appbuilder.security.sqla.models import Role

    db = fab_app.extensions["sqlalchemy"].session
    roles = {}
    for level in ("viewer", "editor", "admin"):
        name = f"[WS:{slug}]:{level}"
        role = db.query(Role).filter(Role.name == name).first()
        if role is None:
            role = Role(name=name)
            db.add(role)
        roles[level] = role
    db.flush()
    result = {level: role.id for level, role in roles.items()}
    db.commit()
    return result


class _FakeName:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakePv:
    def __init__(self, permission: str, view_menu: str) -> None:
        self.permission = _FakeName(permission)
        self.view_menu = _FakeName(view_menu)


class _FakeRole:
    def __init__(self, name: str, permissions: list | None = None) -> None:
        self.name = name
        self.permissions = permissions if permissions is not None else []


class _FakeUser:
    def __init__(self, roles: list) -> None:
        self.roles = roles
        self.is_authenticated = True


class _FakeRule:
    def __init__(self, role_names: list[str]) -> None:
        self.roles = [_FakeRole(n) for n in role_names]


# ---------------------------------------------------------------------------
# Pure predicates
# ---------------------------------------------------------------------------


def test_prefixed_rule_name():
    from enterprise.workspaces.rls import prefixed_rule_name

    assert prefixed_rule_name("acme", "finance") == "[WS:acme]: finance"
    assert prefixed_rule_name("acme", "  finance  ") == "[WS:acme]: finance"
    assert prefixed_rule_name("acme", "[WS:acme]: finance") == "[WS:acme]: finance"
    assert prefixed_rule_name("acme", "") == "[WS:acme]: "


def test_rls_role_names():
    from enterprise.workspaces.rls import rls_role_names

    assert rls_role_names("acme") == {
        "[WS:acme]:viewer",
        "[WS:acme]:editor",
        "[WS:acme]:admin",
    }


def test_rule_owned_by(fab_app, clean):
    from enterprise.workspaces.rls import rule_owned_by

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    assert rule_owned_by(_FakeRule(["[WS:acme]:viewer"]), ws) is True
    assert rule_owned_by(
        _FakeRule(["[WS:acme]:viewer", "[WS:acme]:admin"]), ws
    ) is True
    assert rule_owned_by(_FakeRule(["[WS:acme]:viewer", "Gamma"]), ws) is False
    assert rule_owned_by(_FakeRule(["[WS:other]:viewer"]), ws) is False
    assert rule_owned_by(_FakeRule([]), ws) is False
    assert rule_owned_by(_FakeRule(["Gamma"]), ws) is False


def test_has_global_rls_write():
    from enterprise.workspaces.rls import has_global_rls_write

    derived = _FakeUser([_FakeRole("[WS:acme]:admin")])
    assert has_global_rls_write(derived) is False
    host = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_write", "Row Level Security")])]
    )
    assert has_global_rls_write(host) is True
    read_only = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_read", "Row Level Security")])]
    )
    assert has_global_rls_write(read_only) is False
    mixed = _FakeUser(
        [
            _FakeRole("[WS:acme]:admin"),
            _FakeRole("Analyst", permissions=[_FakePv("can_write", "Row Level Security")]),
        ]
    )
    assert has_global_rls_write(mixed) is True
    assert has_global_rls_write(None) is False


def test_decide_rls_access_matrix():
    from enterprise.workspaces.rls import decide_rls_access

    ws = object()
    assert decide_rls_access(
        {"mode": "workspace", "workspace": ws, "role": "admin"}, None
    ) == (True, None)
    for role in ("editor", "viewer", None):
        allowed, _ = decide_rls_access(
            {"mode": "workspace", "workspace": ws, "role": role}, None
        )
        assert allowed is False, role

    admin_user = _FakeUser([_FakeRole("Admin")])
    host_rls_user = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_write", "Row Level Security")])]
    )
    derived_user = _FakeUser([_FakeRole("[WS:acme]:admin")])
    picker = {"mode": "picker", "workspace": None, "role": None}
    assert decide_rls_access(picker, admin_user) == (True, None)
    assert decide_rls_access(picker, host_rls_user) == (True, None)
    allowed, msg = decide_rls_access(picker, derived_user)
    assert allowed is False and msg
    assert decide_rls_access(picker, None) == (
        False,
        "Enter a workspace to manage row level security",
    )


# ---------------------------------------------------------------------------
# Payload validation
# ---------------------------------------------------------------------------


def test_validate_rls_payload_ok(fab_app, clean):
    from enterprise.workspaces.rls import validate_rls_payload

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    payload = {
        "name": "finance",
        "roles": [roles["viewer"], roles["admin"]],
        "tables": [5],
        "filter_type": "Regular",
        "clause": "client_id = 9",
    }
    assert validate_rls_payload(payload, ws) == []


def test_validate_rls_payload_errors(fab_app, clean):
    from enterprise.workspaces.rls import validate_rls_payload

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    other = WorkspaceDAO.create(slug="other", title="Other")
    foreign_roles = _add_derived_roles(fab_app, "other")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)

    errors = validate_rls_payload(
        {"name": "x", "roles": [foreign_roles["viewer"]], "tables": [5]}, ws
    )
    assert any("not part of workspace acme" in e for e in errors)

    errors = validate_rls_payload(
        {"name": "x", "roles": [roles["viewer"]], "tables": [99]}, ws
    )
    assert any("not linked to workspace acme" in e for e in errors)

    errors = validate_rls_payload({"name": "x", "roles": [], "tables": [5]}, ws)
    assert "roles must not be empty" in errors

    errors = validate_rls_payload({"name": "x", "roles": [roles["viewer"]], "tables": []}, ws)
    assert "tables must not be empty" in errors

    errors = validate_rls_payload({"roles": [roles["viewer"]], "tables": [5]}, ws)
    assert "name is required" in errors

    errors = validate_rls_payload(
        {"name": "n" * 300, "roles": [roles["viewer"]], "tables": [5]}, ws
    )
    assert "name is too long" in errors

    # put mode: optional fields are not required, present ones still validated
    assert validate_rls_payload({}, ws, require_required=False) == []
    assert validate_rls_payload({"name": "  "}, ws, require_required=False) == [
        "name is required"
    ]


# ---------------------------------------------------------------------------
# JSON payload filtering (get_list / get)
# ---------------------------------------------------------------------------


def test_filter_rls_list_payload():
    from types import SimpleNamespace

    from enterprise.workspaces.rls import filter_rls_list_payload, rule_dict_owned

    ws = SimpleNamespace(slug="acme")
    payload = {
        "count": 3,
        "result": [
            {"id": 1, "roles": [{"id": 10, "name": "[WS:acme]:viewer"}]},
            {"id": 2, "roles": [{"id": 20, "name": "Gamma"}]},
            {"id": 3, "roles": []},
        ],
    }
    out = filter_rls_list_payload(payload, ws)
    assert [item["id"] for item in out["result"]] == [1]
    assert out["count"] == 1

    assert rule_dict_owned({"roles": [{"name": "[WS:acme]:admin"}]}, ws) is True
    assert rule_dict_owned({"roles": [{"name": "Gamma"}]}, ws) is False
    assert rule_dict_owned({"roles": []}, ws) is False
    assert rule_dict_owned(None, ws) is False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_rls.py -q`
Expected: collection error — `ModuleNotFoundError: No module named 'enterprise.workspaces.rls'`.

- [ ] **Step 3: Create `rls.py` with the pure logic**

Create `superset-workspaces/backend/src/enterprise/workspaces/rls.py`:

```python
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""Workspace-scoped Row Level Security (spec 2026-08-05).

The host's ``RLSRestApi`` (``/api/v1/security/rowlevelsecurity/``) manages
``RowLevelSecurityFilter`` rules globally; only the FAB ``Admin`` role reaches
it today. This module gives workspace admins scoped access to that surface:

* the derived ``[WS:<slug>]:admin`` role is granted ``can_read``/``can_write``/
  ``menu_access`` on "Row Level Security" (``security.RLS_PAIRS``);
* ``install_rls_scoping()`` (Task 3) wraps ``RLSRestApi`` so that inside a
  workspace only that workspace's rules are visible/editable, role/table picks
  are limited to the workspace's derived roles and linked datasets, and rule
  names are stored prefixed (``[WS:<slug>]: <name>``);
* ``scoping._write_guard`` has a backstop branch rejecting RLS writes when the
  caller's RLS access comes only from derived roles and there is no workspace
  context (picker mode) — the "granted perm escapes to global RLS" hole. Host
  admins in picker mode keep full control.

Ownership is implicit: a rule belongs to workspace W iff every attached role is
one of ``[WS:<slug>]:viewer|editor|admin`` (:func:`rule_owned_by`). Evaluation
is untouched — the host still applies clauses per held role.
"""

from __future__ import annotations

from typing import Any

from enterprise.workspaces.daos import WorkspaceAssetDAO, get_session
from enterprise.workspaces.models import Workspace
from enterprise.workspaces.scoping import is_admin_user, resolve_context
from enterprise.workspaces.security import derived_role_name, is_derived_role

RLS_VIEW_MENU = "Row Level Security"
RLS_PATH_PREFIX = "api/v1/security/rowlevelsecurity"
NAME_PREFIX_SEP = ": "
RLS_LEVELS = ("viewer", "editor", "admin")


def prefixed_rule_name(slug: str, name: str) -> str:
    """Store rule names as ``[WS:<slug>]: <name>`` (idempotent)."""
    name = (name or "").strip()
    prefix = f"[WS:{slug}]{NAME_PREFIX_SEP}"
    if name.startswith(prefix):
        return name
    return f"{prefix}{name}"


def rls_role_names(slug: str) -> set[str]:
    """The three derived role names of a workspace."""
    return {derived_role_name(slug, level) for level in RLS_LEVELS}


def rule_owned_by(rule: Any, workspace: Workspace) -> bool:
    """True when every role attached to ``rule`` belongs to ``workspace``.

    A rule with no roles, or with any host/foreign role, is not owned by any
    workspace (host-owned).
    """
    roles = getattr(rule, "roles", None) or []
    if not roles:
        return False
    allowed = rls_role_names(workspace.slug)
    return all(getattr(r, "name", None) in allowed for r in roles)


def has_global_rls_write(user: Any) -> bool:
    """True when a *non-derived* role of ``user`` grants RLS write access.

    The FAB ``Admin`` role is handled separately via ``is_admin_user`` (its
    access is implicit; no permission rows exist).
    """
    for role in getattr(user, "roles", None) or []:
        if is_derived_role(getattr(role, "name", "") or ""):
            continue
        for pv in getattr(role, "permissions", None) or []:
            perm = getattr(pv, "permission", None)
            vm = getattr(pv, "view_menu", None)
            if (
                getattr(perm, "name", None) == "can_write"
                and getattr(vm, "name", None) == RLS_VIEW_MENU
            ):
                return True
    return False


def decide_rls_access(ctx: dict, user: Any) -> tuple[bool, str | None]:
    """(allowed, message) for an RLS API call in the current context.

    workspace mode: only the workspace admin.
    picker mode:    only callers with global RLS access (FAB Admin or a
                    non-derived role holding ``can_write`` on RLS).
    """
    if ctx["mode"] == "workspace":
        if ctx["role"] == "admin":
            return True, None
        return False, "Admin role required in the active workspace"
    if is_admin_user(user) or has_global_rls_write(user):
        return True, None
    return False, "Enter a workspace to manage row level security"


def _derived_role_ids(workspace: Workspace) -> set[int]:
    """FAB role ids for the workspace's three derived roles."""
    from flask_appbuilder.security.sqla.models import Role

    allowed = rls_role_names(workspace.slug)
    return {
        r.id
        for r in get_session().query(Role).filter(Role.name.in_(allowed)).all()
    }


def _role_errors(role_ids: list[int], workspace: Workspace) -> list[str]:
    """Error strings for role ids that are not derived roles of ``workspace``."""
    allowed_ids = _derived_role_ids(workspace)
    errors = []
    for rid in role_ids:
        if not isinstance(rid, int) or rid not in allowed_ids:
            errors.append(
                f"role id {rid!r} is not part of workspace {workspace.slug}"
            )
    return errors


def _table_errors(table_ids: list[int], workspace: Workspace) -> list[str]:
    """Error strings for table ids not linked to ``workspace``."""
    errors = []
    for tid in table_ids:
        if not isinstance(tid, int) or WorkspaceAssetDAO.get(
            workspace.id, "dataset", tid
        ) is None:
            errors.append(
                f"dataset {tid!r} is not linked to workspace {workspace.slug}"
            )
    return errors


def validate_rls_payload(
    payload: dict, workspace: Workspace, *, require_required: bool = True
) -> list[str]:
    """Scoped payload validation for RLS create (required) / update.

    Roles must be non-empty and derived from ``workspace``; tables must be
    non-empty and linked to ``workspace``; names are stored prefixed and must
    fit the host's 255-char unique column.
    """
    errors: list[str] = []
    if "name" in payload or require_required:
        name = (payload.get("name") or "").strip()
        if not name:
            errors.append("name is required")
        elif len(prefixed_rule_name(workspace.slug, name)) > 255:
            errors.append("name is too long")
    if "roles" in payload or require_required:
        role_ids = payload.get("roles")
        if not isinstance(role_ids, list) or not role_ids:
            errors.append("roles must not be empty")
        else:
            errors.extend(_role_errors(role_ids, workspace))
    if "tables" in payload or require_required:
        table_ids = payload.get("tables")
        if not isinstance(table_ids, list) or not table_ids:
            errors.append("tables must not be empty")
        else:
            errors.extend(_table_errors(table_ids, workspace))
    return errors


def _item_owned_by(item: dict, allowed: set[str]) -> bool:
    """JSON item (roles: [{id, name}]) fully inside ``allowed`` role names."""
    roles = item.get("roles") or []
    return bool(roles) and all(r.get("name") in allowed for r in roles)


def filter_rls_list_payload(payload: dict, workspace: Workspace) -> dict:
    """Keep only workspace-owned rules in a get_list response payload."""
    allowed = rls_role_names(workspace.slug)
    result = payload.get("result") or []
    owned = [item for item in result if _item_owned_by(item, allowed)]
    payload = dict(payload)
    payload["result"] = owned
    payload["count"] = len(owned)
    return payload


def rule_dict_owned(item: dict | None, workspace: Workspace) -> bool:
    """JSON rule item (roles: [{id, name}]) owned by ``workspace``."""
    if not isinstance(item, dict):
        return False
    return _item_owned_by(item, rls_role_names(workspace.slug))


# --- Task 3: RLSRestApi method wrappers + installer ---
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_rls.py -q`
Expected: 8 passed (`test_prefixed_rule_name`, `test_rls_role_names`, `test_rule_owned_by`, `test_has_global_rls_write`, `test_decide_rls_access_matrix`, `test_validate_rls_payload_ok`, `test_validate_rls_payload_errors`, `test_filter_rls_list_payload`).

- [ ] **Step 5: Commit**

```bash
git add superset-workspaces/backend/src/enterprise/workspaces/rls.py superset-workspaces/backend/tests/test_rls.py
git commit -m "feat(ws): RLS scoping primitives (ownership, access, validation)"
```

---

### Task 3: RLSRestApi method wrappers, installer, and write-guard backstop

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/rls.py` (replace the `# --- Task 3: ...` marker with the wrapper section + `__all__`)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py` (`_write_guard` gains an RLS backstop branch; `register_scoping` calls `install_rls_scoping()`)
- Modify: `superset-workspaces/backend/tests/test_rls.py` (append wrapper/installer/backstop tests)
- Modify: `superset-workspaces/backend/tests/test_entrypoint_scoping.py` (stub `install_rls_scoping` so the plain-Flask test stays quiet)

**Interfaces:**
- Consumes (from Task 2): `decide_rls_access`, `filter_rls_list_payload`, `prefixed_rule_name`, `rule_dict_owned`, `rule_owned_by`, `rls_role_names`, `validate_rls_payload`, `_derived_role_ids`, `RLS_PATH_PREFIX`.
- Produces:
  - `get_rule(pk: int) -> Any | None` — host RLS rule by id (test seam).
  - `install_rls_scoping() -> bool` — wraps `RLSRestApi.get_list/get/post/put/bulk_delete/related` (idempotent, fail-soft).
  - Backstop: `_write_guard` 403s `POST/PUT/DELETE` on `api/v1/security/rowlevelsecurity*` unless `decide_rls_access` allows.

- [ ] **Step 1: Write the failing tests**

Append to `superset-workspaces/backend/tests/test_rls.py`:

```python
# ---------------------------------------------------------------------------
# RLSRestApi method wrappers
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self._data = None
        self.status_code = status

    def get_json(self):
        return self._payload

    def set_data(self, data):
        self._data = data

    def decoded(self):
        import json

        return json.loads(self._data) if self._data is not None else self._payload


def _workspace_ctx(ws, role):
    return {"mode": "workspace", "workspace": ws, "role": role}


def test_wrap_rls_get_list_workspace_filters(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    original = lambda self, *a, **k: _FakeResponse(
        {
            "count": 2,
            "result": [
                {"id": 1, "roles": [{"id": 10, "name": "[WS:acme]:viewer"}]},
                {"id": 2, "roles": [{"id": 20, "name": "Gamma"}]},
            ],
        }
    )
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    with fab_app.test_request_context("/api/v1/security/rowlevelsecurity/"):
        resp = wrapped(None)
    assert resp.status_code == 200
    assert resp.decoded()["count"] == 1
    assert resp.decoded()["result"][0]["id"] == 1


def test_wrap_rls_get_list_denies_workspace_non_admin(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    original = lambda self, *a, **k: _FakeResponse({"count": 0, "result": []})
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "viewer")
    )
    with fab_app.test_request_context("/"):
        resp = wrapped(None)
    assert resp[1] == 403
    assert "Admin role" in resp[0].json["message"]


def test_wrap_rls_get_list_picker_derived_only_denied(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    original = lambda self, *a, **k: _FakeResponse({"count": 0, "result": []})
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod,
        "resolve_context",
        lambda: {"mode": "picker", "workspace": None, "role": None},
    )
    user = _FakeUser([_FakeRole("[WS:acme]:admin")])
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = user
        resp = wrapped(None)
    assert resp[1] == 403
    assert "workspace" in resp[0].json["message"]


def test_wrap_rls_get_list_picker_host_admin_passes(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    original = lambda self, *a, **k: _FakeResponse(
        {"count": 1, "result": [{"id": 9, "roles": [{"id": 1, "name": "Gamma"}]}]}
    )
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod,
        "resolve_context",
        lambda: {"mode": "picker", "workspace": None, "role": None},
    )
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = _FakeUser([_FakeRole("Admin")])
        resp = wrapped(None)
    assert resp.status_code == 200
    assert resp.decoded()["count"] == 1


def test_wrap_rls_get_hides_foreign_rule(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    original = lambda self, *a, **k: _FakeResponse(
        {"id": 7, "result": {"id": 7, "roles": [{"id": 1, "name": "Gamma"}]}}
    )
    wrapped = rls_mod._wrap_rls_get(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    with fab_app.test_request_context("/"):
        resp = wrapped(None, pk=7)
    assert resp[1] == 404


def test_wrap_rls_post_prefixes_and_validates(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    calls = []

    def original(self, *a, **k):
        calls.append("called")
        return _FakeResponse({"id": 1}, 201)

    wrapped = rls_mod._wrap_rls_post(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    body = {
        "name": "finance",
        "filter_type": "Regular",
        "clause": "x = 1",
        "roles": [roles["viewer"]],
        "tables": [5],
    }
    with fab_app.test_request_context("/", method="POST", json=body):
        resp = wrapped(None)
        from flask import request

        assert request.json["name"] == "[WS:acme]: finance"
    assert calls == ["called"]


def test_wrap_rls_post_rejects_foreign_roles(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    other = WorkspaceDAO.create(slug="other", title="Other")
    foreign_roles = _add_derived_roles(fab_app, "other")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)

    def original(self, *a, **k):
        raise AssertionError("must not reach original")

    wrapped = rls_mod._wrap_rls_post(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    body = {
        "name": "finance",
        "filter_type": "Regular",
        "clause": "x = 1",
        "roles": [foreign_roles["viewer"]],
        "tables": [5],
    }
    with fab_app.test_request_context("/", method="POST", json=body):
        resp = wrapped(None)
    assert resp[1] == 422
    assert "not part of workspace acme" in resp[0].json["message"]


def test_wrap_rls_put_scope_checks_rule_ownership(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    foreign = _FakeRule(["[WS:other]:viewer"])

    def original(self, *a, **k):
        raise AssertionError("must not reach original")

    wrapped = rls_mod._wrap_rls_put(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(rls_mod, "get_rule", lambda pk: foreign)
    with fab_app.test_request_context("/", method="PUT", json={}):
        resp = wrapped(None, pk=7)
    assert resp[1] == 404


def test_wrap_rls_put_no_double_prefix(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    owned = _FakeRule(["[WS:acme]:admin"])
    calls = []

    def original(self, *a, **k):
        calls.append("called")
        return _FakeResponse({"id": 7}, 200)

    wrapped = rls_mod._wrap_rls_put(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(rls_mod, "get_rule", lambda pk: owned)
    body = {"name": "[WS:acme]: finance", "roles": [roles["admin"]]}
    with fab_app.test_request_context("/", method="PUT", json=body):
        resp = wrapped(None, pk=7)
        from flask import request

        assert request.json["name"] == "[WS:acme]: finance"
    assert calls == ["called"]


def test_wrap_rls_bulk_delete_scoped(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    owned = _FakeRule(["[WS:acme]:viewer"])

    def original(self, *a, **k):
        return _FakeResponse({"message": "Deleted 1 rules"}, 200)

    wrapped = rls_mod._wrap_rls_bulk_delete(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(
        rls_mod, "get_rule", lambda pk: owned if pk == 7 else _FakeRule(["Gamma"])
    )
    with fab_app.test_request_context("/", method="DELETE"):
        ok = wrapped(None, rison=[7])
    assert ok.status_code == 200
    with fab_app.test_request_context("/", method="DELETE"):
        denied = wrapped(None, rison=[7, 8])
    assert denied[1] == 403


def test_wrap_rls_related_filters_options(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )

    def original_roles(self, *a, **k):
        return _FakeResponse(
            {
                "result": [
                    {"id": roles["viewer"], "name": "[WS:acme]:viewer"},
                    {"id": roles["admin"], "name": "[WS:acme]:admin"},
                    {"id": 999, "name": "Gamma"},
                ]
            }
        )

    wrapped = rls_mod._wrap_rls_related(original_roles)
    with fab_app.test_request_context("/"):
        resp = wrapped(None, related_resource="roles")
    assert [item["name"] for item in resp.decoded()["result"]] == [
        "[WS:acme]:viewer",
        "[WS:acme]:admin",
    ]

    def original_tables(self, *a, **k):
        return _FakeResponse(
            {"result": [{"id": 5, "name": "t"}, {"id": 6, "name": "u"}]}
        )

    wrapped_t = rls_mod._wrap_rls_related(original_tables)
    with fab_app.test_request_context("/"):
        resp = wrapped_t(None, related_resource="tables")
    assert [item["id"] for item in resp.decoded()["result"]] == [5]

    def original_other(self, *a, **k):
        return _FakeResponse({"result": [{"id": 1}]})

    wrapped_o = rls_mod._wrap_rls_related(original_other)
    with fab_app.test_request_context("/"):
        resp = wrapped_o(None, related_resource="created_by")
    assert resp.decoded()["result"] == [{"id": 1}]


# ---------------------------------------------------------------------------
# Installer + write-guard backstop
# ---------------------------------------------------------------------------


def test_install_rls_scoping_wraps_methods(monkeypatch):
    from enterprise.workspaces import rls as rls_mod

    class FakeRLSRestApi:
        def get_list(self, *a, **k):
            return None

        def get(self, *a, **k):
            return None

        def post(self, *a, **k):
            return None

        def put(self, *a, **k):
            return None

        def bulk_delete(self, *a, **k):
            return None

        def related(self, *a, **k):
            return None

    module = types.ModuleType("superset.row_level_security.api")
    module.RLSRestApi = FakeRLSRestApi
    monkeypatch.setitem(sys.modules, "superset.row_level_security.api", module)
    rls_mod._RLS_SCOPING_INSTALLED = False
    assert rls_mod.install_rls_scoping() is True
    assert rls_mod.install_rls_scoping() is True  # idempotent
    assert FakeRLSRestApi.get_list.__wrapped__ is not None
    assert FakeRLSRestApi.post.__wrapped__ is not None
    assert FakeRLSRestApi.related.__wrapped__ is not None
    rls_mod._RLS_SCOPING_INSTALLED = False


def test_write_guard_rls_backstop(fab_app, clean):
    from flask import Flask, g

    from enterprise.workspaces.scoping import invalidate_role_cache, install_write_guard

    app = Flask(__name__)
    install_write_guard(app)
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, "admin")
    invalidate_role_cache(ws.id, 7)

    @app.route("/api/v1/security/rowlevelsecurity/", methods=("POST",))
    def fake_post():
        return "ok"

    @app.route("/api/v1/security/rowlevelsecurity/<int:pk>", methods=("PUT",))
    def fake_put(pk):
        return "ok"

    class FakeUser:
        is_authenticated = True
        id = 7

    client = app.test_client()

    # workspace admin -> passes the backstop (method wrappers do the scoping)
    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            assert client.post("/api/v1/security/rowlevelsecurity/").status_code == 200
            assert client.put("/api/v1/security/rowlevelsecurity/1").status_code == 200

    # workspace viewer -> 403
    MembershipDAO.upsert(ws.id, 7, "viewer")
    invalidate_role_cache(ws.id, 7)
    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            assert client.post("/api/v1/security/rowlevelsecurity/").status_code == 403

    # picker + derived-only access -> 403
    class DerivedOnlyUser:
        is_authenticated = True
        id = 9
        roles = [_FakeRole("[WS:acme]:admin")]

    with app.app_context():
        with client:
            g.workspace = None
            g.user = DerivedOnlyUser()
            assert client.post("/api/v1/security/rowlevelsecurity/").status_code == 403

    # picker + FAB Admin -> passes
    class AdminUser:
        is_authenticated = True
        id = 9
        roles = [_FakeRole("Admin")]

    with app.app_context():
        with client:
            g.workspace = None
            g.user = AdminUser()
            assert client.post("/api/v1/security/rowlevelsecurity/").status_code == 200
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `python -m pytest tests/test_rls.py -q -k "wrap or install or backstop"`
Expected: errors — `AttributeError: module 'enterprise.workspaces.rls' has no attribute '_wrap_rls_get_list'`.

- [ ] **Step 3: Implement the wrapper section in `rls.py`**

In `superset-workspaces/backend/src/enterprise/workspaces/rls.py`, replace the marker line

```python
# --- Task 3: RLSRestApi method wrappers + installer ---
```

with:

```python
# ---------------------------------------------------------------------------
# RLSRestApi method wrappers + installer
# ---------------------------------------------------------------------------


def _current_user():
    from flask import g

    return getattr(g, "user", None)


def _deny(message: str, status: int = 403):
    from flask import jsonify

    return jsonify({"message": message}), status


def get_rule(pk: int) -> Any | None:
    """Load a host RLS rule by id (test seam: monkeypatch in unit tests)."""
    from superset.connectors.sqla.models import RowLevelSecurityFilter

    return get_session().query(RowLevelSecurityFilter).get(pk)


def _wrap_rls_get_list(original):
    @functools.wraps(original)
    def wrapped(self, *args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(self, *args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        resp = original(self, *args, **kwargs)
        if ctx["mode"] == "workspace" and resp.status_code == 200:
            payload = resp.get_json()
            if isinstance(payload, dict):
                payload = filter_rls_list_payload(payload, ctx["workspace"])
                resp.set_data(json.dumps(payload))
        return resp

    return wrapped


def _wrap_rls_get(original):
    @functools.wraps(original)
    def wrapped(self, *args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(self, *args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        resp = original(self, *args, **kwargs)
        if ctx["mode"] == "workspace" and resp.status_code == 200:
            payload = resp.get_json()
            item = payload.get("result") if isinstance(payload, dict) else None
            if item is None and isinstance(payload, dict):
                item = payload
            if not rule_dict_owned(item, ctx["workspace"]):
                return _deny("Row level security rule not found", 404)
        return resp

    return wrapped


def _wrap_rls_post(original):
    @functools.wraps(original)
    def wrapped(self, *args, **kwargs):
        from flask import has_request_context, request

        if not has_request_context():
            return original(self, *args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            payload = request.json or {}
            errors = validate_rls_payload(payload, ctx["workspace"])
            if errors:
                return _deny("; ".join(errors), 422)
            payload["name"] = prefixed_rule_name(
                ctx["workspace"].slug, payload.get("name") or ""
            )
        return original(self, *args, **kwargs)

    return wrapped


def _wrap_rls_put(original):
    @functools.wraps(original)
    def wrapped(self, *args, **kwargs):
        from flask import has_request_context, request

        if not has_request_context():
            return original(self, *args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            pk = kwargs.get("pk")
            rule = get_rule(pk) if pk is not None else None
            if rule is None or not rule_owned_by(rule, ctx["workspace"]):
                return _deny("Row level security rule not found", 404)
            payload = request.json or {}
            errors = validate_rls_payload(
                payload, ctx["workspace"], require_required=False
            )
            if errors:
                return _deny("; ".join(errors), 422)
            if payload.get("name") is not None:
                payload["name"] = prefixed_rule_name(
                    ctx["workspace"].slug, payload["name"]
                )
        return original(self, *args, **kwargs)

    return wrapped


def _wrap_rls_bulk_delete(original):
    @functools.wraps(original)
    def wrapped(self, *args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(self, *args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            for rid in kwargs.get("rison") or []:
                rule = get_rule(rid)
                if rule is None or not rule_owned_by(rule, ctx["workspace"]):
                    return _deny(
                        f"Rule {rid} is not part of workspace "
                        f"{ctx['workspace'].slug}"
                    )
        return original(self, *args, **kwargs)

    return wrapped


def _wrap_rls_related(original):
    @functools.wraps(original)
    def wrapped(self, *args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(self, *args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        resp = original(self, *args, **kwargs)
        if ctx["mode"] == "workspace" and resp.status_code == 200:
            payload = resp.get_json()
            if not isinstance(payload, dict):
                return resp
            resource = kwargs.get("related_resource")
            result = payload.get("result") or []
            if resource == "roles":
                allowed_names = rls_role_names(ctx["workspace"].slug)
                allowed_ids = _derived_role_ids(ctx["workspace"])
                filtered = [
                    item
                    for item in result
                    if item.get("name") in allowed_names
                    or item.get("id") in allowed_ids
                ]
            elif resource == "tables":
                linked = {
                    row.asset_id
                    for row in WorkspaceAssetDAO.list_for_workspace(
                        ctx["workspace"].id, "dataset"
                    )
                }
                filtered = [item for item in result if item.get("id") in linked]
            else:
                return resp
            payload = dict(payload)
            payload["result"] = filtered
            resp.set_data(json.dumps(payload))
        return resp

    return wrapped


_RLS_SCOPING_INSTALLED = False


def install_rls_scoping() -> bool:
    """Wrap the host ``RLSRestApi`` methods (idempotent, fail-soft)."""
    global _RLS_SCOPING_INSTALLED
    if _RLS_SCOPING_INSTALLED:
        return True
    try:
        from superset.row_level_security.api import RLSRestApi
    except Exception as exc:  # noqa: BLE001
        print(f"[workspaces] rls-scoping: cannot import RLSRestApi: {exc}")
        traceback.print_exc()
        return False
    wrappers = (
        ("get_list", _wrap_rls_get_list),
        ("get", _wrap_rls_get),
        ("post", _wrap_rls_post),
        ("put", _wrap_rls_put),
        ("bulk_delete", _wrap_rls_bulk_delete),
        ("related", _wrap_rls_related),
    )
    for name, wrapper in wrappers:
        try:
            original = getattr(RLSRestApi, name)
            setattr(RLSRestApi, name, wrapper(original))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return False
    _RLS_SCOPING_INSTALLED = True
    return True


__all__ = [
    "RLS_PATH_PREFIX",
    "RLS_VIEW_MENU",
    "decide_rls_access",
    "filter_rls_list_payload",
    "get_rule",
    "has_global_rls_write",
    "install_rls_scoping",
    "prefixed_rule_name",
    "rule_dict_owned",
    "rule_owned_by",
    "rls_role_names",
    "validate_rls_payload",
]
```

Also update the module imports at the top of `rls.py` — replace:

```python
from __future__ import annotations

from typing import Any

from enterprise.workspaces.daos import WorkspaceAssetDAO, get_session
```

with:

```python
from __future__ import annotations

import functools
import json
import traceback
from typing import Any

from enterprise.workspaces.daos import WorkspaceAssetDAO, get_session
```

- [ ] **Step 4: Wire the backstop + registration in `scoping.py`**

In `superset-workspaces/backend/src/enterprise/workspaces/scoping.py`, replace the top of `_write_guard` (lines 258-270):

```python
def _write_guard():
    """Flask ``before_request``: 403 for disallowed writes/creates."""
    from flask import jsonify, request

    if request.method not in ("POST", "PATCH", "DELETE"):
        return None

    # ``request.path`` never carries the trailing slash (Flask normalizes it),
    # so compare against the slash-less form.
    path = request.path.strip("/")
```

with:

```python
def _write_guard():
    """Flask ``before_request``: 403 for disallowed writes/creates."""
    from flask import jsonify, request

    # ``request.path`` never carries the trailing slash (Flask normalizes it),
    # so compare against the slash-less form.
    path = request.path.strip("/")
    if path.startswith(RLS_PATH_PREFIX):
        if request.method not in ("POST", "PUT", "DELETE"):
            return None
        try:
            from flask import g

            from enterprise.workspaces.rls import RLS_PATH_PREFIX, decide_rls_access

            ctx = resolve_context()
            allowed, _ = decide_rls_access(ctx, getattr(g, "user", None))
            if not allowed:
                return (
                    jsonify(
                        {"message": "Admin role required to manage row level security"}
                    ),
                    403,
                )
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        return None

    if request.method not in ("POST", "PATCH", "DELETE"):
        return None
```

In the same file, at the end of `register_scoping`'s try block (after `install_sqllab_scoping()`, line 690), add:

```python
        from enterprise.workspaces.rls import install_rls_scoping

        install_rls_scoping()
```

- [ ] **Step 5: Update `test_entrypoint_scoping.py`**

Replace the two `monkeypatch.setattr` stubs in `test_register_scoping_on_plain_flask_app` (lines 14-21) with three:

```python
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.install_read_scoping",
        lambda: True,
    )
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.install_sqllab_scoping",
        lambda: True,
    )
    monkeypatch.setattr(
        "enterprise.workspaces.rls.install_rls_scoping",
        lambda: True,
    )
```

(No hook-count change: `install_rls_scoping` registers no before/after hooks — it wraps classes.)

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_rls.py tests/test_entrypoint_scoping.py -q`
Expected: all pass (wrapper/installer/backstop tests + entrypoint wiring).

- [ ] **Step 7: Run the full suite (regression)**

Run: `python -m pytest tests -q`
Expected: 146 previous tests + 23 new (Task 1: 2, Task 2: 8, Task 3: 13) = **169 passed**.

- [ ] **Step 8: Commit**

```bash
git add superset-workspaces/backend/src/enterprise/workspaces/rls.py superset-workspaces/backend/src/enterprise/workspaces/scoping.py superset-workspaces/backend/tests/test_rls.py superset-workspaces/backend/tests/test_entrypoint_scoping.py
git commit -m "feat(ws): scope the host row level security API per workspace"
```

---

### Task 4: Documentation

**Files:**
- Modify: `superset-workspaces/README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/superpowers/plans/2026-08-03-workspace-instance-model.md` (plan Log row; fill `HASH` from `git log` after the commits)

- [ ] **Step 1: README — add §2.6 after the §2.5 table**

In `superset-workspaces/README.md`, insert after line 109 (the Settings tab row of the §2.5 table, before the blank line + `**Live smoke users**`):

```markdown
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

Semantics: evaluation is Superset's own (Regular filters apply to the listed
roles; Base filters to everyone except the listed roles). Because rules attach
to workspace-derived roles, they only ever affect that workspace's members, and
rules from multiple workspaces only ever restrict data further, never widen it.
As in Superset/Preset, RLS is not applied to raw SQL Lab queries.
```

- [ ] **Step 2: architecture.md — replace §6.5 and add ADR-009**

In `docs/architecture.md`, replace the §6.5 paragraph (lines 324-326):

```markdown
### 6.5 Workspace-scoped RLS (F12)

Extension ships admin UI + API to create `RowLevelSecurity` policies tagged with `ws_workspace_assets` (dataset-level) so RLS filters apply only inside the workspace context. Core RLS evaluation is untouched.
```

with:

```markdown
### 6.5 Workspace-scoped RLS (F12) — implemented (2026-08-05)

Workspace admins manage RLS through the existing host page (Security → Row Level
Security, `RLSRestApi`). The derived `[WS:<slug>]:admin` role carries
`can_read`/`can_write`/`menu_access` on "Row Level Security" (ADR-004 matrix);
`enterprise/workspaces/rls.py` wraps `RLSRestApi` so inside a workspace only
rules owned by that workspace (role-set ⊆ its derived roles) are visible and
editable, role/table pickers are restricted to the workspace's derived roles and
linked datasets, and rule names are stored `[WS:<slug>]: <name>` (globally-unique
column). A `_write_guard` backstop denies RLS writes in picker mode to callers
whose access derives only from `[WS:*]` roles — host admins keep full control.
Core RLS evaluation is untouched (clauses apply per held role; raw SQL Lab
remains RLS-free, matching Preset).
```

In the ADR section, after ADR-008 (line ~485), add:

```markdown
### ADR-009: Implicit RLS ownership via derived-role set (F12)

Rule ↔ workspace ownership is derived, not stored: a rule belongs to workspace W
iff every attached role is one of W's derived roles
(`[WS:<slug>]:viewer|editor|admin`). No mapping table or migration; host
evaluation is untouched because derived roles are the only connective tissue.
Cost: a host admin attaching a derived role to a global rule makes it
workspace-visible (documented); rules with mixed/empty role sets are host-owned
and invisible in workspace mode. Spec:
`docs/superpowers/specs/2026-08-05-workspace-rls-design.md`.
```

- [ ] **Step 3: Plan Log — append the RLS row**

In `docs/superpowers/plans/2026-08-03-workspace-instance-model.md`, append a row to the Log table (replace `HASH` with the short hash of the Task 3 commit, from `git log --oneline -5`):

```markdown
| `HASH` | **Workspace-scoped RLS** | derived admin role gets scoped RLS perms (Task 1); `rls.py` wraps `RLSRestApi` — workspace-owned rules only, `[WS:slug]:` name prefix, role/table pickers restricted, picker-mode backstop keeps global RLS host-admin-only (Tasks 2-3) | spec `docs/superpowers/specs/2026-08-05-workspace-rls-design.md` |
```

- [ ] **Step 4: Commit**

```bash
git add superset-workspaces/README.md docs/architecture.md docs/superpowers/plans/2026-08-03-workspace-instance-model.md
git commit -m "docs(ws): workspace-scoped RLS (README 2.6, architecture 6.5 + ADR-009)"
```

---

### Task 5: Full verification, deploy, live smoke

**Files:** none (verification only)

- [ ] **Step 1: Full backend suite**

From `superset-workspaces/backend`, run: `python -m pytest tests -q`
Expected: 169 passed.

- [ ] **Step 2: Bundle + deploy to the smoke container**

From `superset-workspaces/`:

```powershell
if (Test-Path "workspaces-0.1.0.supx") { Remove-Item "workspaces-0.1.0.supx" -Force }
python -c "from superset_extensions_cli.cli import app; app.main(['bundle'])"
Copy-Item "workspaces-0.1.0.supx" "dev\extensions\" -Force
docker restart superset-ws-smoke
```

Wait for health: `Invoke-WebRequest -Uri "http://localhost:8089/health" -UseBasicParsing` → 200.

- [ ] **Step 3: Sync existing memberships so wsdemo's derived role picks up RLS pairs**

Run in the container (a `sync_all` refreshes permission sets of existing derived roles — RLS pairs only arrive when the role is re-synced):

```bash
docker exec superset-ws-smoke sh -c "export SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py; python - <<'PY'
from superset.app import create_app
app = create_app()
with app.app_context():
    from enterprise.workspaces.security import sync_all
    print('synced users:', sync_all())
PY" 2>&1 | Select-String "synced users"
```

Expected: `synced users: N` (N ≥ 1). Verify wsdemo's role now has the pairs:

```bash
docker exec superset-ws-smoke sh -c "export SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py; python - <<'PY'
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    from flask_appbuilder.security.sqla.models import Role
    role = db.session.query(Role).filter(Role.name == '[WS:demo]:admin').one()
    print(sorted({(pv.permission.name, pv.view_menu.name) for pv in role.permissions if 'Row Level' in (pv.view_menu.name or '')}))
PY" 2>&1 | Select-String "Row Level"
```

Expected: `[('can_read', 'Row Level Security'), ('can_write', 'Row Level Security'), ('menu_access', 'Row Level Security')]`.

- [ ] **Step 4: Live smoke (browser)**

Use the Playwright browser at `http://localhost:8089`:

1. Login `wsdemo`/`wsdemo`, select workspace demo, then run in page context (fetch with CSRF token, `X-Workspace: demo` header):
   - `GET /api/v1/security/rowlevelsecurity/` → 200 (empty or owned rules only).
   - `POST` a rule `{name: "smoke", filter_type: "Regular", clause: "1=0", roles: [<[WS:demo]:viewer role id>], tables: [<a dataset id linked to demo>]}` → 201.
   - `GET` list again → the new rule appears with name `[WS:demo]: smoke`.
2. Logout, login `wseditor`/`wseditor` (beta workspace): `GET /api/v1/security/rowlevelsecurity/` with `X-Workspace: beta` → 403.
3. As wsdemo without the `X-Workspace` header (picker mode) → 403.
4. As `admin`/`admin` without header (picker mode) → 200 (host admin keeps global access).
5. Cleanup: delete the smoke rule via DELETE (as wsdemo in demo) so the smoke DB stays clean.

- [ ] **Step 5: Record hashes**

Run `git log --oneline -8`. Update the plan Log row (Task 4 Step 3) if `HASH` was wrong, then commit the correction:

```bash
git add docs/superpowers/plans/2026-08-03-workspace-instance-model.md
git commit -m "docs(ws): plan Log RLS hashes"
```
