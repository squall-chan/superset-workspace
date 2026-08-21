# Workspace Containers (Phase 1.5) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make workspaces the container — hard-scoped Dashboards/Charts/Datasets/Databases/Saved Queries/SQL Lab behind a per-browser workspace context, auto-linked assets on create, cross-workspace sharing, and a standalone console at `/workspaces/`.

**Architecture:** A load-time enforcement layer in the extension (`scoping.py`) intercepts the host's existing access-filter chokepoints (`base_filters` on each resource API) plus request lifecycle hooks (write guard, auto-link) driven by a resolved context (`X-Workspace` header → `g.workspace`; Global = FAB Admin role; no header = picker mode). A separate `nav.py` wraps FAB's `Menu.get_data` so picker mode shows only "Workspaces". A new standalone React/antd webpack entry is served by an extension Flask route `GET /workspaces/`.

**Tech Stack:** Python 3.10+, Flask-AppBuilder 5.2.2+ (host 6.1.0), SQLAlchemy 1.4+, marshmallow, pytest (backend); React 17, antd 5, webpack 5, TypeScript 5 (console frontend).

## Global Constraints

- Host pinned to Superset 6.1.0 internals; never fork the host or change host config files. All host hooks fail-soft: catch `Exception`, `traceback.print_exc()`, never break host boot (same pattern as `register_top_level_nav`).
- Enforcement endpoints (host `base_filters`/access-filter classes): `superset/dashboards/filters.py:DashboardAccessFilter`, `superset/charts/filters.py:ChartFilter`, `superset/views/base.py:DatasourceFilter`, `superset/databases/filters.py:DatabaseFilter`, `superset/queries/saved_queries/filters.py:SavedQueryFilter`. SQL Lab datasources come from `superset/sqllab/utils.py:bootstrap_sqllab_data(user_id)`; execution is `POST /api/v1/sqllab/execute/` with JSON field `database_id`.
- Context model: `localStorage ws.current` → `X-Workspace` header → `g.workspace`; value `"__global__"` (constant `GLOBAL_SLUG`) means Global and the fetch interceptor sends **no** header; `null` = picker mode. Server-side: workspace header → workspace mode; no header + FAB role "Admin" → Global mode; no header + other → picker mode.
- Nav context comes from a `ws_current` cookie (page loads do not send the `X-Workspace` header); written by the frontend `setCurrentWorkspace`.
- Write semantics: viewer role → 403 on any write; editor/admin → writes to assets linked to the active workspace; picker mode (non-global) → 403 on any create/write; Global → unrestricted. Creates in workspace mode auto-link via `ws_workspace_assets`.
- Windows/PowerShell host: no heredocs — write probe/test scripts with the `write` tool; run backend tests with `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest`.
- Test suite must stay green and grow: currently **91 passing** (86 backend + 5 CLI). New tests live in `superset-workspaces/backend/tests/`.
- Repo root is `C:\Users\squal\Documents\Projects` (a giant super-repo, current branch `feature/bigquery-dual-auth`, many unrelated dirty files). Commit ONLY the exact paths below, e.g. `git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py"`.
- Deploy loop: run `superset-extensions.exe bundle` from `superset-workspaces\` → copy `workspaces-0.1.0.supx` to `superset-workspaces\dev\extensions\` → `docker restart superset-ws-smoke` → wait ~45s.
- Docs: update `docs/architecture.md` §18 at the end.
- Spec: `docs/superpowers/specs/2026-08-03-workspace-containers-design.md` (approved, commit `73d3f48`).

---

### Task 1: Core context + scoping primitives (`scoping.py`, pure logic)

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/daos.py` (add `WorkspaceAssetDAO`)
- Create: `superset-workspaces/backend/tests/test_scoping.py`

**Interfaces:**
- Consumes: `enterprise.workspaces.daos` (`get_session`, `MembershipDAO`, `WorkspaceDAO`), `enterprise.workspaces.context` (`TTLCache`), `enterprise.workspaces.models` (`Workspace`, `WorkspaceAsset`, `AssetType`).
- Produces (used by every later task):
  - `GLOBAL_SLUG = "__global__"`, `ADMIN_ROLE_NAME = "Admin"`
  - `RESOURCES: dict[str, tuple[str, str]]` — asset_type → (host module, filter class name) for `dashboard`, `chart`, `dataset`, `database`, `saved_query`
  - `membership_role(workspace_id: int, user_id: int) -> str | None` (TTL-cached, 60s)
  - `invalidate_role_cache(workspace_id: int, user_id: int) -> None`
  - `is_global_user(user) -> bool`
  - `resolve_context() -> dict` — `{"mode": "workspace"|"global"|"picker", "workspace": Workspace | None, "role": str | None}`
  - `linked_asset_ids(workspace_id: int, asset_type: str) -> set[int]`
  - `apply_workspace_scoping(query, model, asset_type: str, ctx: dict) -> query` — `None` passthrough for global, `in_([])` for picker, `in_(linked)` for workspace
  - `WorkspaceAssetDAO` methods: `get(workspace_id, asset_type, asset_id)`, `link(workspace_id, asset_type, asset_id) -> WorkspaceAsset | None`, `unlink(workspace_id, asset_type, asset_id) -> bool`, `list_for_workspace(workspace_id, asset_type=None) -> list[WorkspaceAsset]`

- [ ] **Step 1: Write the failing tests**

`superset-workspaces/backend/tests/test_scoping.py`:

```python
"""Tests for context resolution and scoping primitives."""

from __future__ import annotations

from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import sessionmaker

from flask_appbuilder.models.sqla import Base as FABBase

from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO, set_session_factory
from enterprise.workspaces.models import MembershipRole, WorkspaceAsset
from enterprise.workspaces.scoping import (
    ADMIN_ROLE_NAME,
    GLOBAL_SLUG,
    apply_workspace_scoping,
    invalidate_role_cache,
    is_global_user,
    linked_asset_ids,
    membership_role,
    resolve_context,
)


class _FakeRole:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeUser:
    def __init__(self, roles: list[_FakeRole]) -> None:
        self.roles = roles
        self.is_authenticated = True


def test_membership_role_cached_and_invalidated(session):
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    assert membership_role(ws.id, 7) == MembershipRole.EDITOR
    invalidate_role_cache(ws.id, 7)
    assert membership_role(ws.id, 9) is None


def test_is_global_user_checks_admin_role():
    assert is_global_user(_FakeUser([_FakeRole(ADMIN_ROLE_NAME)])) is True
    assert is_global_user(_FakeUser([_FakeRole("Gamma")])) is False


def test_resolve_context_workspace_and_picker(session):
    ws = WorkspaceDAO.create(slug="beta", title="Beta")
    ctx = resolve_context(workspace=ws, user=_FakeUser([_FakeRole("Gamma")]))
    assert ctx == {"mode": "workspace", "workspace": ws, "role": None}


def test_resolve_context_global_vs_picker(session):
    admin = _FakeUser([_FakeRole(ADMIN_ROLE_NAME)])
    user = _FakeUser([_FakeRole("Gamma")])
    assert resolve_context(workspace=None, user=admin)["mode"] == "global"
    assert resolve_context(workspace=None, user=user)["mode"] == "picker"


def test_linked_asset_ids(session):
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    ws2 = WorkspaceDAO.create(slug="globex", title="Globex")
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="dashboard", asset_id=11))
    session.add(WorkspaceAsset(workspace_id=ws2.id, asset_type="dashboard", asset_id=22))
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="chart", asset_id=33))
    session.commit()
    assert linked_asset_ids(ws.id, "dashboard") == {11}
    assert linked_asset_ids(ws.id, "chart") == {33}
    assert linked_asset_ids(ws.id, "database") == set()


def test_apply_workspace_scoping(session, engine):
    class FakeAsset(FABBase):
        __tablename__ = "ws_test_fake_asset"
        id = Column(Integer, primary_key=True)
        name = Column(String(64))

    FABBase.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    set_session_factory(lambda: s)
    s.add_all([FakeAsset(id=1, name="a"), FakeAsset(id=2, name="b"), FakeAsset(id=3, name="c")])
    s.commit()

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="fake", asset_id=2))
    session.commit()

    ctx = {"mode": "global", "workspace": None}
    assert {r.id for r in s.query(FakeAsset).all()} == {1, 2, 3}
    scoped = apply_workspace_scoping(s.query(FakeAsset), FakeAsset, "fake", ctx)
    assert {r.id for r in scoped.all()} == {1, 2, 3}

    ctx = {"mode": "picker", "workspace": None}
    scoped = apply_workspace_scoping(s.query(FakeAsset), FakeAsset, "fake", ctx)
    assert scoped.all() == []

    ctx = {"mode": "workspace", "workspace": ws}
    scoped = apply_workspace_scoping(s.query(FakeAsset), FakeAsset, "fake", ctx)
    assert [r.id for r in scoped.all()] == [2]

    set_session_factory(None)
```

Note: `resolve_context(workspace=..., user=...)` needs keyword arguments. Design it as `resolve_context(workspace=None, user=None)` where both default to `g` when None:

```python
def resolve_context(workspace: Workspace | None = None, user=None) -> dict:
    if workspace is None:
        from flask import g
        workspace = getattr(g, "workspace", None)
    if user is None:
        from flask import g
        user = getattr(g, "user", None)
    ...
```

- [ ] **Step 2: Run tests to verify they fail**

Run (workdir `superset-workspaces\backend`): `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests/test_scoping.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'enterprise.workspaces.scoping'` and `AttributeError: WorkspaceAssetDAO` (in daos).

- [ ] **Step 3: Add `WorkspaceAssetDAO` to `daos.py`**

Append to `superset-workspaces/backend/src/enterprise/workspaces/daos.py` (import `WorkspaceAsset` in the existing models import block at the top, which currently lists `AuditLog, Membership, Workspace, WorkspaceStatus`):

```python
class WorkspaceAssetDAO:
    """Links core assets to workspaces (association table CRUD)."""

    @staticmethod
    def get(workspace_id: int, asset_type: str, asset_id: int) -> WorkspaceAsset | None:
        return (
            get_session()
            .query(WorkspaceAsset)
            .filter(
                WorkspaceAsset.workspace_id == workspace_id,
                WorkspaceAsset.asset_type == asset_type,
                WorkspaceAsset.asset_id == asset_id,
            )
            .first()
        )

    @staticmethod
    def link(workspace_id: int, asset_type: str, asset_id: int) -> WorkspaceAsset | None:
        """Insert a link row. Returns None if the link already exists."""
        if WorkspaceAssetDAO.get(workspace_id, asset_type, asset_id) is not None:
            return None
        session = get_session()
        row = WorkspaceAsset(
            workspace_id=workspace_id, asset_type=asset_type, asset_id=asset_id
        )
        session.add(row)
        session.commit()
        return row

    @staticmethod
    def unlink(workspace_id: int, asset_type: str, asset_id: int) -> bool:
        row = WorkspaceAssetDAO.get(workspace_id, asset_type, asset_id)
        if row is None:
            return False
        session = get_session()
        session.delete(row)
        session.commit()
        return True

    @staticmethod
    def list_for_workspace(
        workspace_id: int, asset_type: str | None = None
    ) -> list[WorkspaceAsset]:
        query = get_session().query(WorkspaceAsset).filter(
            WorkspaceAsset.workspace_id == workspace_id
        )
        if asset_type is not None:
            query = query.filter(WorkspaceAsset.asset_type == asset_type)
        return query.order_by(WorkspaceAsset.asset_type, WorkspaceAsset.asset_id).all()
```

Also add `WorkspaceAssetDAO` to the module `__all__` list.

- [ ] **Step 4: Create `scoping.py`**

`superset-workspaces/backend/src/enterprise/workspaces/scoping.py`:

```python
"""Workspace context resolution + hard-scoping primitives (Phase 1.5).

This module contains only pure, host-independent logic; the Flask/host hooks
that use it live in the same file below (``register_scoping``) and fail soft.
"""

from __future__ import annotations

import traceback
from typing import Any

from enterprise.workspaces.context import TTLCache
from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO, get_session
from enterprise.workspaces.models import Workspace, WorkspaceAsset

GLOBAL_SLUG = "__global__"
ADMIN_ROLE_NAME = "Admin"

#: asset_type -> (host module, access-filter class name) on Superset 6.1.0.
RESOURCES: dict[str, tuple[str, str]] = {
    "dashboard": ("superset.dashboards.filters", "DashboardAccessFilter"),
    "chart": ("superset.charts.filters", "ChartFilter"),
    "dataset": ("superset.views.base", "DatasourceFilter"),
    "database": ("superset.databases.filters", "DatabaseFilter"),
    "saved_query": ("superset.queries.saved_queries.filters", "SavedQueryFilter"),
}

_role_cache = TTLCache(default_ttl=60)


def membership_role(workspace_id: int, user_id: int) -> str | None:
    """Cached membership role for (workspace, user); None when not a member."""
    key = f"ws:role:{workspace_id}:{user_id}"
    cached = _role_cache.get(key)
    if cached is not None:
        return cached or None
    role = None
    membership = MembershipDAO.get(workspace_id, user_id)
    if membership is not None:
        role = membership.role
    _role_cache.set(key, role or "")
    return role


def invalidate_role_cache(workspace_id: int, user_id: int) -> None:
    _role_cache.delete(f"ws:role:{workspace_id}:{user_id}")


def is_global_user(user: Any) -> bool:
    """Global context = the user holds the FAB ``Admin`` role (constant)."""
    roles = getattr(user, "roles", None) or []
    return any(getattr(role, "name", None) == ADMIN_ROLE_NAME for role in roles)


def resolve_context(workspace: Workspace | None = None, user: Any = None) -> dict:
    """Resolve the request context into one of three modes.

    workspace context:  ``X-Workspace`` header resolved by the resolver.
    global context:     no header + FAB Admin role.
    picker mode:        no header + not global.
    """
    from flask import g

    if workspace is None:
        workspace = getattr(g, "workspace", None)
    if user is None:
        user = getattr(g, "user", None)

    if workspace is not None:
        role = None
        if user is not None and getattr(user, "is_authenticated", False):
            role = membership_role(workspace.id, user.id)
        return {"mode": "workspace", "workspace": workspace, "role": role}

    global_user = bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and is_global_user(user)
    )
    if global_user:
        return {"mode": "global", "workspace": None, "role": "admin"}
    return {"mode": "picker", "workspace": None, "role": None}


def linked_asset_ids(workspace_id: int, asset_type: str) -> set[int]:
    rows = (
        get_session()
        .query(WorkspaceAsset.asset_id)
        .filter(
            WorkspaceAsset.workspace_id == workspace_id,
            WorkspaceAsset.asset_type == asset_type,
        )
        .all()
    )
    return {row[0] for row in rows}


def apply_workspace_scoping(query: Any, model: Any, asset_type: str, ctx: dict):
    """Intersect a list/detail query with workspace-linked asset ids.

    ``in_([])`` renders as ``IN (NULL)`` — an empty result set.
    """
    if ctx["mode"] == "global":
        return query
    if ctx["mode"] == "workspace":
        allowed = linked_asset_ids(ctx["workspace"].id, asset_type)
    else:
        allowed = set()
    return query.filter(model.id.in_(allowed))
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests/test_scoping.py -q`
Expected: PASS (6 tests).

- [ ] **Step 6: Run the full backend suite**

Run: `$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $env:PYTHONPATH="$PWD\src"; python -m pytest tests -q`
Expected: PASS, 92 tests (91 + 1 new file's suite count).

- [ ] **Step 7: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/daos.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_scoping.py"
git commit -m "feat(ws): add context resolution and scoping primitives"
```

---

### Task 2: Read scoping — access-filter wraps

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py` (add `install_read_scoping`)
- Modify: `superset-workspaces/backend/tests/test_scoping.py` (add tests)

**Interfaces:**
- Consumes: Task 1 (`RESOURCES`, `resolve_context`, `apply_workspace_scoping`).
- Produces: `install_read_scoping() -> bool` — monkeypatches `apply` on the five host filter classes; idempotent via module flag `_READ_SCOPING_INSTALLED`; per-class failure → `traceback.print_exc()` and continue; returns True only if all five wrapped.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_scoping.py`:

```python
def test_install_read_scoping_wraps_apply(monkeypatch):
    from enterprise.workspaces import scoping

    wrapped = {}

    class FakeFilter:
        @classmethod
        def apply(cls, query, value):
            return query

    # A custom resource map so no host import is attempted.
    monkeypatch.setattr(scoping, "RESOURCES", {"fake": ("no.such.module", "FakeFilter")})
    monkeypatch.setattr("enterprise.workspaces.scoping.importlib.import_module", lambda name: __import__(__name__))

    import importlib as real_importlib

    def fake_import(name):
        class Module:
            FakeFilter = FakeFilter

        return Module()

    monkeypatch.setattr(scoping, "importlib", type("M", (), {"import_module": staticmethod(fake_import)})())

    from enterprise.workspaces.scoping import install_read_scoping

    # Reinstall after forcing the flag off so the wrap really happens here.
    scoping._READ_SCOPING_INSTALLED = False
    assert install_read_scoping() is True
    assert isinstance(FakeFilter.apply.__wrapped__, type(FakeFilter.apply)) or hasattr(
        FakeFilter.apply, "__func__"
    )
```

If the wrapper is written with `functools.wraps`, the original is reachable at `FakeFilter.apply.__wrapped__`. The assertion above is deliberately lenient; the real behavioral test follows:

```python
def test_read_scoping_wrap_behavior(monkeypatch, session, engine):
    from sqlalchemy import Column, Integer, String
    from sqlalchemy.orm import sessionmaker

    from flask_appbuilder.models.sqla import Base as FABBase

    from enterprise.workspaces import scoping
    from enterprise.workspaces.daos import WorkspaceDAO, set_session_factory
    from enterprise.workspaces.models import WorkspaceAsset

    class FakeAsset(FABBase):
        __tablename__ = "ws_test_fake_asset2"
        id = Column(Integer, primary_key=True)
        name = Column(String(64))

    FABBase.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    set_session_factory(lambda: s)
    s.add_all([FakeAsset(id=1, name="a"), FakeAsset(id=2, name="b"), FakeAsset(id=3, name="c")])
    s.commit()
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="fake", asset_id=2))
    session.commit()

    captured = {}

    class FakeFilter:
        @staticmethod
        def apply(query, value):
            captured["value"] = value
            return query

    def fake_import(name):
        class Module:
            FakeFilter = FakeFilter

        return Module()

    monkeypatch.setattr(scoping, "RESOURCES", {"fake": ("no.such.module", "FakeFilter")})
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.importlib",
        type("M", (), {"import_module": staticmethod(fake_import)})(),
    )
    scoping._READ_SCOPING_INSTALLED = False
    assert scoping.install_read_scoping() is True

    # workspace mode -> only linked ids
    ws_ctx = {"mode": "workspace", "workspace": ws, "role": "editor"}
    with monkeypatch.context() as m:
        m.setattr("enterprise.workspaces.scoping.resolve_context", lambda: ws_ctx)
        result = FakeFilter.apply(s.query(FakeAsset), "x")
    assert [r.id for r in result.all()] == [2]
    assert captured["value"] == "x"

    # picker mode -> empty
    picker_ctx = {"mode": "picker", "workspace": None, "role": None}
    with monkeypatch.context() as m:
        m.setattr("enterprise.workspaces.scoping.resolve_context", lambda: picker_ctx)
        result = FakeFilter.apply(s.query(FakeAsset), "x")
    assert result.all() == []

    # global mode -> passthrough
    global_ctx = {"mode": "global", "workspace": None, "role": "admin"}
    with monkeypatch.context() as m:
        m.setattr("enterprise.workspaces.scoping.resolve_context", lambda: global_ctx)
        result = FakeFilter.apply(s.query(FakeAsset), "x")
    assert {r.id for r in result.all()} == {1, 2, 3}

    set_session_factory(None)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_scoping.py -q` (env vars as Task 1)
Expected: FAIL — `AttributeError: module 'enterprise.workspaces.scoping' has no attribute 'install_read_scoping'` and `_READ_SCOPING_INSTALLED`.

- [ ] **Step 3: Implement `install_read_scoping`**

Add to `scoping.py` (imports: `import importlib`, `import functools`):

```python
_READ_SCOPING_INSTALLED = False


def install_read_scoping() -> bool:
    """Wrap ``apply`` on the host access-filter classes (idempotent).

    The wrapper runs the original filter first, then intersects the query
    with workspace-linked asset ids. Outside a Flask request context the
    original filter result is returned untouched.
    """
    global _READ_SCOPING_INSTALLED
    if _READ_SCOPING_INSTALLED:
        return True

    from flask import has_request_context

    all_ok = True
    for asset_type, (module_name, filter_name) in RESOURCES.items():
        try:
            module = importlib.import_module(module_name)
            filter_cls = getattr(module, filter_name)
            original = filter_cls.apply
        except (ImportError, AttributeError) as exc:
            print(f"[workspaces] read-scoping: cannot wrap {module_name}.{filter_name}: {exc}")
            traceback.print_exc()
            all_ok = False
            continue

        @functools.wraps(original)
        def wrapped(self, query, value, *, _original=original, _asset_type=asset_type):
            try:
                if not has_request_context():
                    return _original(self, query, value)
                query = _original(self, query, value)
                ctx = resolve_context()
                if ctx["mode"] != "global":
                    query = apply_workspace_scoping(query, self.model, _asset_type, ctx)
            except Exception:  # noqa: BLE001 - fail soft, never break host reads
                traceback.print_exc()
            return query

        filter_cls.apply = wrapped
    _READ_SCOPING_INSTALLED = True
    return all_ok
```

Note: the second behavioral test calls `FakeFilter.apply(s.query(...), "x")` — a classmethod-style call on the patched class works because `wrapped` is a plain function assigned to the class; calling `FakeFilter.apply(query, value)` passes `query` as `self`. To keep both the host usage (`self.model`) and the test call working, in the test call the first argument (the query) lands in `self` — so `self.model` must not be needed. Guard with `getattr(self, "model", None)`:

```python
        @functools.wraps(original)
        def wrapped(self, query, value, *, _original=original, _asset_type=asset_type):
            try:
                if not has_request_context():
                    return _original(self, query, value)
                query = _original(self, query, value)
                model = getattr(self, "model", None)
                if model is None:
                    return query
                ctx = resolve_context()
                if ctx["mode"] != "global":
                    query = apply_workspace_scoping(query, model, _asset_type, ctx)
            except Exception:  # noqa: BLE001 - fail soft, never break host reads
                traceback.print_exc()
            return query
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_scoping.py -q`
Expected: PASS.

- [ ] **Step 5: Run the full suite, then commit**

Run: `python -m pytest tests -q` → PASS.
```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_scoping.py"
git commit -m "feat(ws): scope host list/detail reads to workspace-linked assets"
```

---

### Task 3: Write guard (creates, PATCH, DELETE, SQL Lab execute)

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py` (add decision functions + `_write_guard` + `install_write_guard`)
- Modify: `superset-workspaces/backend/tests/test_scoping.py`

**Interfaces:**
- Consumes: Task 1 (`resolve_context`, `linked_asset_ids`).
- Produces:
  - `decide_write(resource: str, method: str, pk: int | None, ctx: dict, linked: set[int]) -> bool`
  - `decide_execute(db_id: int | None, ctx: dict, linked: set[int]) -> bool`
  - `match_resource(path: str) -> tuple[str | None, int | None]`
  - `install_write_guard(app) -> bool` — registers `app.before_request(_write_guard)` after the context resolver's `before_request` (callers must register the resolver first; `register_scoping` in Task 6 handles ordering).
  - `_write_guard() -> flask.Response | None`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_scoping.py`:

```python
from enterprise.workspaces.scoping import (
    decide_execute,
    decide_write,
    match_resource,
    install_write_guard,
)


def test_match_resource():
    assert match_resource("/api/v1/dashboard/42") == ("dashboard", 42)
    assert match_resource("/api/v1/dashboard/") == ("dashboard", None)
    assert match_resource("/api/v1/chart/7") == ("chart", 7)
    assert match_resource("/api/v1/sqllab/execute/") == (None, None)
    assert match_resource("/api/v1/not-a-resource/1") == (None, None)
    assert match_resource("/extensions/enterprise/workspaces/") == (None, None)


def test_decide_write_matrix():
    editor = {"mode": "workspace", "workspace": None, "role": "editor"}
    viewer = {"mode": "workspace", "workspace": None, "role": "viewer"}
    admin = {"mode": "global", "workspace": None, "role": "admin"}
    picker = {"mode": "picker", "workspace": None, "role": None}

    assert decide_write("dashboard", "POST", None, admin, set()) is True
    assert decide_write("dashboard", "PATCH", 42, admin, set()) is True
    assert decide_write("dashboard", "POST", None, picker, set()) is False
    assert decide_write("dashboard", "POST", None, viewer, {1}) is False
    assert decide_write("dashboard", "POST", None, editor, set()) is True
    assert decide_write("dashboard", "PATCH", 42, editor, {1}) is False
    assert decide_write("dashboard", "PATCH", 42, editor, {42}) is True
    assert decide_write("dashboard", "DELETE", 42, editor, {42}) is True
    assert decide_write("dashboard", "PATCH", None, editor, {42}) is False


def test_decide_execute():
    editor = {"mode": "workspace", "workspace": None, "role": "editor"}
    viewer = {"mode": "workspace", "workspace": None, "role": "viewer"}
    admin = {"mode": "global", "workspace": None, "role": "admin"}
    picker = {"mode": "picker", "workspace": None, "role": None}

    assert decide_execute(7, admin, {7}) is True
    assert decide_execute(7, editor, {7}) is True
    assert decide_execute(7, editor, {1}) is False
    assert decide_execute(None, editor, {7}) is False
    assert decide_execute(7, viewer, {7}) is False
    assert decide_execute(7, picker, {7}) is False


def test_install_write_guard_registers_hook():
    from flask import Flask

    app = Flask(__name__)
    assert install_write_guard(app) is True
    assert install_write_guard(app) is True  # idempotent
    funcs = list(app.before_request_funcs.get(None, []))
    assert len(funcs) == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — `cannot import name 'decide_write'` / `decide_execute` / `match_resource` / `install_write_guard`.

- [ ] **Step 3: Implement**

Add to `scoping.py`:

```python
_WRITE_GUARD_INSTALLED = False

_HOST_WRITE_RESOURCES = (
    "dashboard",
    "chart",
    "dataset",
    "database",
    "saved_query",
)


def match_resource(path: str) -> tuple[str | None, int | None]:
    """Return (resource, pk) for host ModelRestApi write routes.

    ``/api/v1/<resource>/<pk>`` -> (resource, pk); ``/api/v1/<resource>/``
    -> (resource, None). Anything else -> (None, None).
    """
    parts = path.strip("/").split("/")
    if len(parts) >= 3 and parts[0] == "api" and parts[1] == "v1" and parts[2] in _HOST_WRITE_RESOURCES:
        pk: int | None = None
        if len(parts) > 3 and parts[3].isdigit():
            pk = int(parts[3])
        return parts[2], pk
    return None, None


def decide_write(resource: str, method: str, pk: int | None, ctx: dict, linked: set[int]) -> bool:
    """True = allow the write."""
    if ctx["mode"] == "global":
        return True
    if ctx["mode"] == "picker":
        return False
    if ctx["role"] in (None, "viewer"):
        return False
    if method == "POST":
        return True
    return pk is not None and pk in linked


def decide_execute(db_id: int | None, ctx: dict, linked: set[int]) -> bool:
    """True = allow SQL Lab execution against ``db_id``."""
    if ctx["mode"] == "global":
        return True
    if ctx["mode"] == "picker" or ctx["role"] in (None, "viewer"):
        return False
    return db_id is not None and db_id in linked


def _write_guard():
    """Flask ``before_request``: 403 for disallowed writes/creates."""
    from flask import jsonify, request

    if request.method not in ("POST", "PATCH", "DELETE"):
        return None

    path = request.path.strip("/")
    if path == "api/v1/sqllab/execute/":
        if request.method != "POST":
            return None
        try:
            ctx = resolve_context()
            linked = (
                linked_asset_ids(ctx["workspace"].id, "database")
                if ctx["mode"] == "workspace"
                else set()
            )
            if not decide_execute((request.json or {}).get("database_id"), ctx, linked):
                return jsonify({"message": "Database is not part of the active workspace"}), 403
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        return None

    resource, pk = match_resource(request.path)
    if resource is None:
        return None
    try:
        ctx = resolve_context()
        linked = (
            linked_asset_ids(ctx["workspace"].id, resource)
            if ctx["mode"] == "workspace"
            else set()
        )
        if not decide_write(resource, request.method, pk, ctx, linked):
            return (
                jsonify({"message": "Workspace context is required for this operation"}),
                403,
            )
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return None


def install_write_guard(app) -> bool:
    global _WRITE_GUARD_INSTALLED
    if _WRITE_GUARD_INSTALLED:
        return True
    try:
        app.before_request(_write_guard)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _WRITE_GUARD_INSTALLED = True
    return True
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_scoping.py -q` → PASS.

- [ ] **Step 5: Run the full suite, then commit**

Run: `python -m pytest tests -q` → PASS.
```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_scoping.py"
git commit -m "feat(ws): guard writes and SQL Lab execution by workspace context"
```

---

### Task 4: SQL Lab datasource scoping

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py` (add `filter_sqllab_databases`, `install_sqllab_scoping`)
- Modify: `superset-workspaces/backend/tests/test_scoping.py`

**Interfaces:**
- Consumes: Task 1 primitives.
- Produces: `filter_sqllab_databases(databases: dict[int, Any], ctx: dict, linked: set[int]) -> dict[int, Any]`; `install_sqllab_scoping() -> bool` (idempotent; wraps `superset.sqllab.utils.bootstrap_sqllab_data`).

- [ ] **Step 1: Write the failing tests**

```python
from enterprise.workspaces.scoping import filter_sqllab_databases


def test_filter_sqllab_databases():
    dbs = {1: {"id": 1}, 2: {"id": 2}, 3: {"id": 3}}
    admin = {"mode": "global", "workspace": None, "role": "admin"}
    editor = {"mode": "workspace", "workspace": None, "role": "editor"}
    picker = {"mode": "picker", "workspace": None, "role": None}

    assert filter_sqllab_databases(dbs, admin, {1}) == dbs
    assert filter_sqllab_databases(dbs, editor, {1, 3}) == {1: {"id": 1}, 3: {"id": 3}}
    assert filter_sqllab_databases(dbs, picker, set()) == {}
    assert filter_sqllab_databases(dbs, editor, set()) == {}


def test_install_sqllab_scoping_idempotent(monkeypatch):
    from enterprise.workspaces import scoping

    calls = []

    def fake_import(name):
        class Module:
            def bootstrap_sqllab_data(user_id):
                calls.append(user_id)
                return {1: {"id": 1}}

        return Module()

    monkeypatch.setattr(
        "enterprise.workspaces.scoping.importlib",
        type("M", (), {"import_module": staticmethod(fake_import)})(),
    )
    scoping._SQLLAB_SCOPING_INSTALLED = False
    assert scoping.install_sqllab_scoping() is True
    assert scoping.install_sqllab_scoping() is True
    from enterprise.workspaces import scoping as s2

    mod = fake_import("x")
    result = mod.bootstrap_sqllab_data(7)
    assert result == {1: {"id": 1}}
    assert calls == [7]  # wrapped exactly once
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — import errors for the two new names.

- [ ] **Step 3: Implement**

Add to `scoping.py`:

```python
_SQLLAB_SCOPING_INSTALLED = False


def filter_sqllab_databases(
    databases: dict[int, Any], ctx: dict, linked: set[int]
) -> dict[int, Any]:
    if ctx["mode"] == "global":
        return databases
    allowed = linked if ctx["mode"] == "workspace" else set()
    return {db_id: data for db_id, data in databases.items() if db_id in allowed}


def install_sqllab_scoping() -> bool:
    """Wrap ``bootstrap_sqllab_data`` so SQL Lab only lists linked databases."""
    global _SQLLAB_SCOPING_INSTALLED
    if _SQLLAB_SCOPING_INSTALLED:
        return True
    try:
        module = importlib.import_module("superset.sqllab.utils")
        original = module.bootstrap_sqllab_data

        def wrapped(user_id, *, _original=original):
            try:
                result = _original(user_id)
                from flask import has_request_context

                if not has_request_context():
                    return result
                ctx = resolve_context()
                linked = (
                    linked_asset_ids(ctx["workspace"].id, "database")
                    if ctx["mode"] == "workspace"
                    else set()
                )
                return filter_sqllab_databases(result.get("databases", {}), ctx, linked)
            except Exception:  # noqa: BLE001 - fail soft
                traceback.print_exc()
                return _original(user_id)

        module.bootstrap_sqllab_data = wrapped
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _SQLLAB_SCOPING_INSTALLED = True
    return True
```

Note: `bootstrap_sqllab_data` returns `{"databases": {...}, ...}` — wrap the whole dict and replace the `databases` key:

```python
        def wrapped(user_id, *, _original=original):
            try:
                result = _original(user_id)
                from flask import has_request_context

                if not has_request_context():
                    return result
                ctx = resolve_context()
                linked = (
                    linked_asset_ids(ctx["workspace"].id, "database")
                    if ctx["mode"] == "workspace"
                    else set()
                )
                result["databases"] = filter_sqllab_databases(
                    result.get("databases", {}), ctx, linked
                )
                return result
            except Exception:  # noqa: BLE001 - fail soft
                traceback.print_exc()
                return _original(user_id)
```

Use THIS final version (it mutates and returns the bootstrap dict, preserving the other keys).

- [ ] **Step 4: Run tests to verify they pass**

Update the test's expectation: the fake module's function receives no user_id in `install_sqllab_scoping` test — adjust: `result = mod.bootstrap_sqllab_data(7)` triggers `wrapped(7)` → `_original(7)` → `calls == [7]`, and `result == {1: {"id": 1}}` (no `databases` key → `get("databases", {})` → `{}` in picker/workspace... wait, `has_request_context()` is False in pytest → returns `_original(7)` untouched). Expected result `{1: {"id": 1}}` ✓.

Run: `python -m pytest tests/test_scoping.py -q` → PASS.

- [ ] **Step 5: Run the full suite, then commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_scoping.py"
git commit -m "feat(ws): scope SQL Lab datasources by workspace linkage"
```

---

### Task 5: Create auto-link (after_request)

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py` (add `parse_created_id`, `_auto_link`, `install_auto_link`)
- Modify: `superset-workspaces/backend/tests/test_scoping.py`

**Interfaces:**
- Produces: `parse_created_id(body: dict | None) -> int | None`; `install_auto_link(app) -> bool` (idempotent, registers `app.after_request(_auto_link)`); `_auto_link(response) -> response`.

- [ ] **Step 1: Write the failing tests**

```python
from enterprise.workspaces.scoping import parse_created_id, install_auto_link


def test_parse_created_id():
    assert parse_created_id({"id": 42}) == 42
    assert parse_created_id({"result": {"id": 43}}) == 43
    assert parse_created_id({"id": "42"}) is None
    assert parse_created_id({}) is None
    assert parse_created_id(None) is None


def test_install_auto_link_registers_hook():
    from flask import Flask

    app = Flask(__name__)
    assert install_auto_link(app) is True
    assert install_auto_link(app) is True
    assert len(list(app.after_request_funcs.get(None, []))) == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — import errors.

- [ ] **Step 3: Implement**

Add to `scoping.py`:

```python
_AUTO_LINK_INSTALLED = False


def parse_created_id(body: dict | None) -> int | None:
    """Best-effort created-id extraction from a ModelRestApi POST response."""
    if not isinstance(body, dict):
        return None
    if isinstance(body.get("id"), int):
        return body["id"]
    result = body.get("result")
    if isinstance(result, dict) and isinstance(result.get("id"), int):
        return result["id"]
    return None


def _auto_link(response):
    """``after_request``: link freshly created assets into the active workspace."""
    from flask import request

    if request.method != "POST":
        return response
    resource, _pk = match_resource(request.path)
    if resource is None:
        return response
    if response.status_code not in (200, 201):
        return response
    try:
        ctx = resolve_context()
        if ctx["mode"] != "workspace":
            return response
        asset_id = parse_created_id(response.get_json())
        if asset_id is None:
            return response
        from enterprise.workspaces.daos import WorkspaceAssetDAO

        WorkspaceAssetDAO.link(ctx["workspace"].id, resource, asset_id)
    except Exception:  # noqa: BLE001 - never break the host response
        traceback.print_exc()
    return response


def install_auto_link(app) -> bool:
    global _AUTO_LINK_INSTALLED
    if _AUTO_LINK_INSTALLED:
        return True
    try:
        app.after_request(_auto_link)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _AUTO_LINK_INSTALLED = True
    return True
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_scoping.py -q` → PASS.

- [ ] **Step 5: Add one integration test with a plain Flask app**

```python
def test_auto_link_end_to_end(session):
    from flask import Flask, jsonify, request

    from enterprise.workspaces.daos import WorkspaceDAO
    from enterprise.workspaces.models import WorkspaceAsset

    app = Flask(__name__)
    install_write_guard(app)
    install_auto_link(app)

    ws = WorkspaceDAO.create(slug="acme", title="Acme")

    @app.route("/api/v1/dashboard/", methods=("POST",))
    def fake_create():
        return jsonify({"id": 77}), 201

    client = app.test_client()

    with app.app_context():
        # simulate the resolver having run: seed g.workspace via the app's
        # before_request (registered order: resolver must come first in prod;
        # here we push the workspace directly).
        from flask import g

        with client:
            g.workspace = ws
            resp = client.post("/api/v1/dashboard/")
            assert resp.status_code == 201

    row = (
        session.query(WorkspaceAsset)
        .filter(
            WorkspaceAsset.workspace_id == ws.id,
            WorkspaceAsset.asset_type == "dashboard",
            WorkspaceAsset.asset_id == 77,
        )
        .first()
    )
    assert row is not None
```

Run: `python -m pytest tests/test_scoping.py -q` → PASS.
Full suite: `python -m pytest tests -q` → PASS.
Commit:
```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_scoping.py"
git commit -m "feat(ws): auto-link assets to the active workspace on create"
```

---

### Task 6: Registration plumbing + entrypoint wiring + role-cache invalidation

**Files:**
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/scoping.py` (add `register_scoping`)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py` (call `register_scoping()`, keep `register_context_hook`)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/api/members.py` (invalidate role cache on membership writes)
- Create: `superset-workspaces/backend/tests/test_entrypoint_scoping.py`

**Interfaces:**
- Produces: `register_scoping(app=None) -> bool` — resolves the Flask app (param, else `superset.extensions.appbuilder.app`), registers resolver `before_request`, then `install_write_guard`, `install_auto_link`, `install_read_scoping`, `install_sqllab_scoping`. Idempotent per process.

- [ ] **Step 1: Write the failing tests**

`superset-workspaces/backend/tests/test_entrypoint_scoping.py`:

```python
"""Tests for scoping registration wiring."""

from __future__ import annotations

from flask import Flask

from enterprise.workspaces.scoping import register_scoping


def test_register_scoping_on_plain_flask_app():
    app = Flask(__name__)
    assert register_scoping(app) is True
    assert register_scoping(app) is True  # idempotent
    before = list(app.before_request_funcs.get(None, []))
    after = list(app.after_request_funcs.get(None, []))
    # resolver + write guard
    assert len(before) == 2
    assert len(after) == 1


def test_register_scoping_failure_is_soft(monkeypatch):
    app = Flask(__name__)

    def boom(*args, **kwargs):
        raise RuntimeError("host API changed")

    monkeypatch.setattr("enterprise.workspaces.scoping.install_read_scoping", boom)
    # read-scoping failures must not raise out of register_scoping
    assert register_scoping(app) in (True, False)
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — `cannot import name 'register_scoping'`.

- [ ] **Step 3: Implement `register_scoping`**

Add to `scoping.py`:

```python
_SCOPING_REGISTERED = False


def register_scoping(app=None) -> bool:
    """Wire the full enforcement layer onto the Flask app (idempotent).

    Called from the entrypoint at extension load; may also be passed an app
    explicitly (tests). The context resolver is registered before the write
    guard so ``g.workspace`` is populated first.
    """
    global _SCOPING_REGISTERED
    if _SCOPING_REGISTERED and app is None:
        return True
    try:
        if app is None:
            from superset.extensions import appbuilder

            app = appbuilder.app  # deprecated accessor; functional in 6.1.0
        from enterprise.workspaces.context import resolver

        app.before_request(resolver.before_request)
        install_write_guard(app)
        install_auto_link(app)
        install_read_scoping()
        install_sqllab_scoping()
    except Exception:  # noqa: BLE001 - never break host boot
        traceback.print_exc()
        return False
    _SCOPING_REGISTERED = True
    return True
```

- [ ] **Step 4: Wire into `entrypoint.py`**

In `superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py`, after the existing imports and before `register_top_level_nav()` call, add:

```python
from enterprise.workspaces.nav import install_nav_wrapper  # noqa: F401  (Task 8)
from enterprise.workspaces.scoping import register_scoping
```

Wait — `nav.py` is Task 8; keep this import out until Task 8. For now only:

```python
from enterprise.workspaces.scoping import register_scoping
```

and after `_ensure_ws_tables()` / before `register_top_level_nav()`:

```python
register_scoping()
```

Also import the API modules so their classes register (already done). Update the module docstring note about `register_context_hook`: it is now auto-wired by `register_scoping()`; the external function remains for backward compatibility.

- [ ] **Step 5: Invalidate the role cache in `members.py`**

In `superset-workspaces/backend/src/enterprise/workspaces/api/members.py`, add import `from enterprise.workspaces.scoping import invalidate_role_cache` and call `invalidate_role_cache(workspace_id, user_id)` after each membership create/update/delete (find the `MembershipDAO.upsert` / `MembershipDAO.delete` call sites — one in the POST handler, one in PATCH, one in DELETE — using the membership's `workspace_id` and `user_id`).

- [ ] **Step 6: Run tests to verify they pass**

Run: `python -m pytest tests/test_entrypoint_scoping.py tests/test_scoping.py -q` → PASS.
Full suite: `python -m pytest tests -q` → PASS (members tests still green).

- [ ] **Step 7: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/scoping.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/api/members.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_entrypoint_scoping.py"
git commit -m "feat(ws): wire enforcement layer at extension load"
```

---

### Task 7: Assets API + `me` endpoint

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/api/assets.py`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/schemas.py` (add `AssetLinkSchema`)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/api/workspaces.py` (add `GET /me`)
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/models.py` (add `SAVED_QUERY` to `AssetType`)
- Create: `superset-workspaces/backend/tests/test_assets_api.py`

**Interfaces:**
- Consumes: Task 1 (`resolve_context`, `membership_role`), `WorkspaceAssetDAO`, `WorkspaceDAO`, `MembershipDAO`.
- Produces (full extension paths, host-mounted under `/extensions/enterprise/workspaces/`):
  - `GET /extensions/enterprise/workspaces/me` → `{"result": {"is_global": bool, "workspaces": [{"slug", "title", "role"}]}}` (on `WorkspacesAPI`)
  - `GET /extensions/enterprise/workspaces/<slug>/assets?type=` → inventory (member+)
  - `GET /extensions/enterprise/workspaces/<slug>/assets/available?type=&q=` → global asset search (admin)
  - `POST /extensions/enterprise/workspaces/<slug>/assets/link` body `{type, id}` (admin)
  - `DELETE /extensions/enterprise/workspaces/<slug>/assets/link?type=&id=` (admin)
- `WorkspaceAssetDAO.search_core_assets(asset_type, q, limit) -> list[dict]` — queries core tables lazily.

- [ ] **Step 1: Write the failing tests**

`superset-workspaces/backend/tests/test_assets_api.py`:

```python
"""Tests for the workspace assets API."""

from __future__ import annotations

from enterprise.workspaces.daos import WorkspaceAssetDAO, WorkspaceDAO, set_session_factory
from enterprise.workspaces.models import Membership, MembershipRole, WorkspaceAsset


def _session_fixture(session):
    set_session_factory(lambda: session)


def test_dao_link_unlink_list(session):
    _session_fixture(session)
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    assert WorkspaceAssetDAO.link(ws.id, "dashboard", 11) is not None
    assert WorkspaceAssetDAO.link(ws.id, "dashboard", 11) is None  # dup
    WorkspaceAssetDAO.link(ws.id, "chart", 22)
    rows = WorkspaceAssetDAO.list_for_workspace(ws.id)
    assert [(r.asset_type, r.asset_id) for r in rows] == [("chart", 22), ("dashboard", 11)]
    assert WorkspaceAssetDAO.unlink(ws.id, "dashboard", 11) is True
    assert WorkspaceAssetDAO.unlink(ws.id, "dashboard", 11) is False
    set_session_factory(None)


def test_dao_search_core_assets(session):
    """search_core_assets must fail soft when host models are absent."""
    _session_fixture(session)
    assert WorkspaceAssetDAO.search_core_assets("dashboard", q="x") == []
    set_session_factory(None)


def test_me_endpoint_serialization(session):
    _session_fixture(session)
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    session.add(Membership(workspace_id=ws.id, user_id=7, role=MembershipRole.ADMIN))
    session.commit()

    from enterprise.workspaces.api.workspaces import _serialize_me

    payload = _serialize_me(user_id=7, is_global=False)
    assert payload == {
        "is_global": False,
        "workspaces": [{"slug": "acme", "title": "Acme", "role": "admin"}],
    }
    set_session_factory(None)
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — `WorkspaceAssetDAO.search_core_assets` missing, `_serialize_me` missing, `Membership` import issue (it exists in models).

- [ ] **Step 3: Add `search_core_assets` to `daos.py`**

```python
    #: asset_type -> (host module, model name, search column) on Superset 6.1.0.
    CORE_MODELS: dict[str, tuple[str, str, str]] = {
        "dashboard": ("superset.models.dashboard", "Dashboard", "name"),
        "chart": ("superset.models.slice", "Slice", "slice_name"),
        "dataset": ("superset.connectors.sqla.models", "SqlaTable", "table_name"),
        "database": ("superset.models.core", "Database", "database_name"),
        "saved_query": ("superset.models.sql_lab", "SavedQuery", "label"),
    }

    @staticmethod
    def search_core_assets(
        asset_type: str, q: str | None = None, limit: int = 20
    ) -> list[dict]:
        """Search core tables for linkable assets (fail-soft, host 6.1.0)."""
        mapping = WorkspaceAssetDAO.CORE_MODELS.get(asset_type)
        if mapping is None:
            return []
        module_name, model_name, name_col = mapping
        try:
            import importlib

            model = getattr(importlib.import_module(module_name), model_name)
            column = getattr(model, name_col)
            query = get_session().query(model.id, column)
            if q:
                query = query.filter(column.ilike(f"%{q}%"))
            rows = query.order_by(column.asc()).limit(limit).all()
            return [{"id": row[0], "name": row[1]} for row in rows]
        except Exception:  # noqa: BLE001 - host module may be unavailable
            import traceback

            traceback.print_exc()
            return []
```

- [ ] **Step 4: Add `SAVED_QUERY` to `models.py`**

In `AssetType`:

```python
    SAVED_QUERY = "saved_query"
    ALL = (DASHBOARD, CHART, DATASET, DATABASE, SAVED_QUERY)
```

- [ ] **Step 5: Add `AssetLinkSchema` to `schemas.py`**

Append a small schema (follow the existing schema file's style; it imports marshmallow already):

```python
class AssetLinkSchema(Schema):
    type = fields.String(
        required=True, validate=validate.OneOf(AssetType.ALL)
    )
    id = fields.Integer(required=True, validate=validate.Range(min=1))
```

(Add `from marshmallow import fields, validate` if not already imported; check the file and extend the existing imports.)

- [ ] **Step 6: Create `api/assets.py`**

Model it on `members.py` exactly (same `resource_name = "workspaces"`, `class_permission_name`, `_current_user_id` helper):

```python
"""Workspace asset inventory + sharing REST API (Phase 1.5)."""

from __future__ import annotations

from flask import Response, g, request
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api

from enterprise.workspaces.context import resolver
from enterprise.workspaces.daos import (
    AuditLogDAO,
    MembershipDAO,
    WorkspaceAssetDAO,
    WorkspaceDAO,
)
from enterprise.workspaces.models import MembershipRole
from enterprise.workspaces.schemas import AssetLinkSchema
from enterprise.workspaces.scoping import membership_role


def _current_user_id() -> int | None:
    user = getattr(g, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "id", None)


def _workspace_or_404(slug: str):
    workspace = WorkspaceDAO.get_by_slug(slug)
    if workspace is None:
        return None, self_response_404()
    return workspace, None
```

Note: implement the 404 inline per handler (same as `workspaces.py` — `self.response(404, message=...)`). Full class:

```python
@api(
    id="enterprise.workspaces.assets",
    name="Workspace Assets API",
    description="Workspace asset inventory and cross-workspace sharing",
)
class WorkspaceAssetsAPI(RestApi):
    """Asset inventory + link/unlink (sharing). Admin-gated mutations."""

    openapi_spec_tag = "Workspace Assets"
    resource_name = "workspaces"
    class_permission_name = "WorkspaceAssets"

    def _require_admin(self, workspace) -> tuple[bool, Response | None]:
        user_id = _current_user_id()
        if user_id is None:
            return False, self.response(401, message="Authentication required")
        role = membership_role(workspace.id, user_id)
        if role != MembershipRole.ADMIN:
            return False, self.response(403, message="Admin role required")
        return True, None

    @expose("/<slug>/assets", methods=("GET",))
    @protect()
    @safe
    def get_list(self, slug: str) -> Response:
        """List assets linked to a workspace (any member)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        user_id = _current_user_id()
        if user_id is None or membership_role(workspace.id, user_id) is None:
            return self.response(403, message="Not a member of this workspace")
        asset_type = request.args.get("type")
        if asset_type and asset_type not in WorkspaceAssetDAO.CORE_MODELS:
            return self.response(400, message=f"Unknown asset type: {asset_type}")
        rows = WorkspaceAssetDAO.list_for_workspace(workspace.id, asset_type)
        return self.response(
            200,
            result=[
                {"type": r.asset_type, "id": r.asset_id, "created_on": r.created_on.isoformat()}
                for r in rows
            ],
        )

    @expose("/<slug>/assets/available", methods=("GET",))
    @protect()
    @safe
    def available(self, slug: str) -> Response:
        """Search global assets to link (admin only)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        asset_type = request.args.get("type") or "dashboard"
        if asset_type not in WorkspaceAssetDAO.CORE_MODELS:
            return self.response(400, message=f"Unknown asset type: {asset_type}")
        q = request.args.get("q")
        return self.response(
            200,
            result=WorkspaceAssetDAO.search_core_assets(asset_type, q=q),
        )

    @expose("/<slug>/assets/link", methods=("POST",))
    @protect()
    @safe
    def link(self, slug: str) -> Response:
        """Link an existing global asset into the workspace (share)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        try:
            payload = AssetLinkSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        row = WorkspaceAssetDAO.link(workspace.id, payload["type"], payload["id"])
        if row is None:
            return self.response(200, message="Asset already linked")
        AuditLogDAO.record(
            "asset.link",
            actor_user_id=_current_user_id(),
            workspace_slug=slug,
            entity_type=payload["type"],
            entity_id=payload["id"],
        )
        return self.response(201, result={"type": row.asset_type, "id": row.asset_id})

    @expose("/<slug>/assets/link", methods=("DELETE",))
    @protect()
    @safe
    def unlink(self, slug: str) -> Response:
        """Unlink an asset (stops being visible in this workspace)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        asset_type = request.args.get("type")
        asset_id = request.args.get("id", type=int)
        if not asset_type or asset_id is None:
            return self.response_400(message="type and id are required")
        if WorkspaceAssetDAO.unlink(workspace.id, asset_type, asset_id):
            AuditLogDAO.record(
                "asset.unlink",
                actor_user_id=_current_user_id(),
                workspace_slug=slug,
                entity_type=asset_type,
                entity_id=asset_id,
            )
            return self.response(200, message="Asset unlinked")
        return self.response(404, message="Asset not linked to this workspace")
```

Note: `created_on.isoformat()` requires `created_on` not None — it has `default=utcnow` so it is set on insert.

- [ ] **Step 7: Add the `me` endpoint to `workspaces.py`**

Add a module-level helper and endpoint. In `api/workspaces.py`:

```python
def _serialize_me(user_id: int, is_global: bool) -> dict:
    memberships = MembershipDAO.list_for_user(user_id)
    workspaces = []
    for membership in memberships:
        workspace = WorkspaceDAO.get(membership.workspace_id)
        if workspace is not None:
            workspaces.append(
                {
                    "slug": workspace.slug,
                    "title": workspace.title,
                    "role": membership.role,
                }
            )
    workspaces.sort(key=lambda w: w["slug"])
    return {"is_global": is_global, "workspaces": workspaces}
```

(Import `MembershipDAO` in `workspaces.py`.) And in the `WorkspacesAPI` class:

```python
    @expose("/me", methods=("GET",))
    @protect()
    @safe
    def me(self) -> Response:
        """Return the current user's workspace memberships + global flag."""
        from enterprise.workspaces.scoping import is_global_user

        user = getattr(g, "user", None)
        user_id = _current_user_id()
        is_global = bool(user is not None and is_global_user(user))
        return self.response(200, result=_serialize_me(user_id or 0, is_global))
```

- [ ] **Step 8: Register the API in `entrypoint.py`**

Add `from enterprise.workspaces.api.assets import WorkspaceAssetsAPI  # noqa: F401`.

- [ ] **Step 9: Run tests to verify they pass**

Run: `python -m pytest tests/test_assets_api.py -q` → PASS.
Full suite: `python -m pytest tests -q` → PASS.

- [ ] **Step 10: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/api/assets.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/api/workspaces.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/schemas.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/models.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/daos.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_assets_api.py"
git commit -m "feat(ws): asset inventory, sharing API and /me endpoint"
```

---

### Task 8: Nav wrapper + retarget top-level nav item

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/nav.py`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py` (call `install_nav_wrapper()`; change nav href to `/workspaces/`)
- Modify: `superset-workspaces/backend/tests/test_entrypoint_nav.py` (href assertion → `/workspaces/`)
- Create: `superset-workspaces/backend/tests/test_nav.py`

**Interfaces:**
- Consumes: `resolve_context` (Task 1), FAB `flask_appbuilder.menu.Menu`.
- Produces: `HOST_CATEGORIES: tuple[str, ...] = ("Dashboards", "Charts", "Datasets", "SQL Lab")`; `install_nav_wrapper() -> bool` (idempotent; monkeypatches `Menu.get_data`; hides host categories in picker mode only; cookie `ws_current` overrides: any non-empty value = workspace context → show all).

- [ ] **Step 1: Write the failing tests**

`superset-workspaces/backend/tests/test_nav.py`:

```python
"""Tests for the navigation wrapper."""

from __future__ import annotations

from enterprise.workspaces.nav import HOST_CATEGORIES, install_nav_wrapper


MENU = [
    {"name": "Workspaces", "childs": [], "url": "/workspaces/"},
    {"name": "Dashboards", "childs": [], "url": "/superset/dashboard/"},
    {"name": "Charts", "childs": [], "url": "/explore/"},
    {"name": "Datasets", "childs": [], "url": "/tablemodelview/list/"},
    {"name": "SQL Lab", "childs": [], "url": "/superset/sqllab/"},
    {"name": "Manage", "childs": [], "url": "/users/list/"},
]


def test_host_categories_constant():
    assert HOST_CATEGORIES == ("Dashboards", "Charts", "Datasets", "SQL Lab")


def test_wrapper_hides_categories_in_picker_mode(monkeypatch):
    from flask import Flask, request

    from enterprise.workspaces import nav as nav_module

    app = Flask(__name__)

    def fake_get_data(self, *args, **kwargs):
        return list(MENU)

    monkeypatch.setattr("flask_appbuilder.menu.Menu.get_data", fake_get_data)
    nav_module._NAV_WRAPPED = False
    assert install_nav_wrapper() is True

    import flask_appbuilder.menu as menu_module

    wrapped = menu_module.Menu.get_data
    with app.test_request_context("/", headers={"Cookie": "ws_current="}):
        from flask import g

        g.user = type("U", (), {"is_authenticated": True, "roles": []})()
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert "Workspaces" in names
    assert "Dashboards" not in names
    assert "Manage" in names


def test_wrapper_shows_all_with_workspace_cookie(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import nav as nav_module

    app = Flask(__name__)

    def fake_get_data(self, *args, **kwargs):
        return list(MENU)

    monkeypatch.setattr("flask_appbuilder.menu.Menu.get_data", fake_get_data)
    nav_module._NAV_WRAPPED = False
    install_nav_wrapper()

    import flask_appbuilder.menu as menu_module

    wrapped = menu_module.Menu.get_data
    with app.test_request_context("/", headers={"Cookie": "ws_current=acme"}):
        result = wrapped(None)
    assert [item["name"] for item in result] == [item["name"] for item in MENU]


def test_wrapper_shows_all_for_global_user(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import nav as nav_module
    from enterprise.workspaces.scoping import ADMIN_ROLE_NAME

    app = Flask(__name__)

    def fake_get_data(self, *args, **kwargs):
        return list(MENU)

    monkeypatch.setattr("flask_appbuilder.menu.Menu.get_data", fake_get_data)
    nav_module._NAV_WRAPPED = False
    install_nav_wrapper()

    import flask_appbuilder.menu as menu_module

    wrapped = menu_module.Menu.get_data

    class Role:
        name = ADMIN_ROLE_NAME

    with app.test_request_context("/", headers={"Cookie": "ws_current="}):
        from flask import g

        g.user = type("U", (), {"is_authenticated": True, "roles": [Role()]})()
        result = wrapped(None)
    assert [item["name"] for item in result] == [item["name"] for item in MENU]
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — `ModuleNotFoundError: No module named 'enterprise.workspaces.nav'`.

- [ ] **Step 3: Implement `nav.py`**

```python
"""Server-side navigation wrapping (Phase 1.5).

In picker mode (no active workspace) the host's server-driven categories
(Dashboards/Charts/Datasets/SQL Lab) are hidden so the nav shows only
Workspaces. With an active workspace (cookie ``ws_current`` non-empty) or
Global context, everything is shown — the lists themselves are scoped
server-side by the read-scoping layer.

The page-level context lives in ``localStorage ws.current``; page loads do
not send the ``X-Workspace`` header, so the frontend mirrors the value into a
``ws_current`` cookie on every context switch.
"""

from __future__ import annotations

import traceback

HOST_CATEGORIES: tuple[str, ...] = ("Dashboards", "Charts", "Datasets", "SQL Lab")

_NAV_WRAPPED = False


def install_nav_wrapper() -> bool:
    """Wrap ``flask_appbuilder.menu.Menu.get_data`` once (idempotent)."""
    global _NAV_WRAPPED
    if _NAV_WRAPPED:
        return True
    try:
        from flask_appbuilder.menu import Menu

        original = Menu.get_data

        def wrapped(self, *args, **kwargs):
            data = original(self, *args, **kwargs)
            try:
                from flask import has_request_context, request

                if not has_request_context():
                    return data
                # Cookie wins: any non-empty value means an active workspace.
                if request.cookies.get("ws_current"):
                    return data
                from enterprise.workspaces.scoping import resolve_context

                if resolve_context()["mode"] != "picker":
                    return data
                return [
                    item
                    for item in data
                    if not (
                        isinstance(item, dict)
                        and item.get("name") in HOST_CATEGORIES
                    )
                ]
            except Exception:  # noqa: BLE001 - fail soft
                traceback.print_exc()
                return data

        Menu.get_data = wrapped
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _NAV_WRAPPED = True
    return True
```

- [ ] **Step 4: Retarget the top-level nav item**

In `entrypoint.py` `register_top_level_nav`, change `href="/sqllab/"` → `href="/workspaces/"` (and the docstring reference). Update `tests/test_entrypoint_nav.py` line 51 assertion to `link.href == "/workspaces/"`.

- [ ] **Step 5: Wire into `entrypoint.py`**

Add `from enterprise.workspaces.nav import install_nav_wrapper` and call `install_nav_wrapper()` next to `register_scoping()`.

- [ ] **Step 6: Run tests to verify they pass**

Run: `python -m pytest tests/test_nav.py tests/test_entrypoint_nav.py -q` → PASS.
Full suite: `python -m pytest tests -q` → PASS.

- [ ] **Step 7: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/nav.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_nav.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_entrypoint_nav.py"
git commit -m "feat(ws): hide host nav categories in picker mode, point Workspaces at console"
```

---

### Task 9: Console backend route

**Files:**
- Create: `superset-workspaces/backend/src/enterprise/workspaces/console.py`
- Modify: `superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py` (call `register_console()`)
- Create: `superset-workspaces/backend/tests/test_console.py`

**Interfaces:**
- Produces: `register_console(app=None) -> bool` (idempotent; registers `GET /workspaces/` with `login_required`, serving the console HTML; `GET /workspaces/<anything>` → 404 by Flask default).

- [ ] **Step 1: Write the failing tests**

`superset-workspaces/backend/tests/test_console.py`:

```python
"""Tests for the console page route."""

from __future__ import annotations

from flask import Flask

from enterprise.workspaces.console import CONSOLE_ASSET_URL, register_console


def test_console_asset_url_points_at_extension_static():
    assert CONSOLE_ASSET_URL == "/api/v1/extensions/enterprise/workspaces/console.js"


def test_register_console_idempotent_and_served():
    from flask_appbuilder.security.decorators import login_required

    app = Flask(__name__)

    # The real FAB login_required would 302 to /login on the test client,
    # which is fine — we assert the route exists and is protected.
    assert register_console(app) is True
    assert register_console(app) is True

    client = app.test_client()
    resp = client.get("/workspaces/")
    # Not registered as a plain function: protected by login_required ->
    # FAB redirects anonymous users; assert we got *a* response, not 404.
    assert resp.status_code != 404

    urls = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/workspaces/" in urls
```

- [ ] **Step 2: Run tests to verify they fail**

Expected: FAIL — `ModuleNotFoundError: No module named 'enterprise.workspaces.console'`.

- [ ] **Step 3: Implement `console.py`**

```python
"""Full-page Workspaces console (Phase 1.5).

Serves a standalone HTML shell at ``GET /workspaces/``; the React bundle is
served by the host's extension static endpoint (``console.js`` inside the
.supx frontend dist). No host SPA, no Module Federation, no ``window.superset``.
"""

from __future__ import annotations

import traceback

CONSOLE_ASSET_URL = "/api/v1/extensions/enterprise/workspaces/console.js"

_CONSOLE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Workspaces</title>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<style>
  html, body { margin: 0; padding: 0; background: #f5f5f5; }
  #root { min-height: 100vh; }
</style>
</head>
<body>
<div id="root"></div>
<script src="/api/v1/extensions/enterprise/workspaces/console.js"></script>
</body>
</html>
"""

_CONSOLE_REGISTERED = False


def register_console(app=None) -> bool:
    """Register ``GET /workspaces/`` on the Flask app (idempotent, fail-soft)."""
    global _CONSOLE_REGISTERED
    if _CONSOLE_REGISTERED and app is None:
        return True
    try:
        if app is None:
            from superset.extensions import appbuilder

            app = appbuilder.app

        from flask_appbuilder.security.decorators import login_required

        def _page():
            from flask import Response

            return Response(_CONSOLE_HTML, mimetype="text/html")

        app.add_url_rule(
            "/workspaces/",
            "enterprise_workspaces_console",
            login_required(_page),
            methods=("GET",),
        )
    except Exception:  # noqa: BLE001 - never break host boot
        traceback.print_exc()
        return False
    _CONSOLE_REGISTERED = True
    return True
```

- [ ] **Step 4: Wire into `entrypoint.py`**

Add `from enterprise.workspaces.console import register_console` and call `register_console()` after `register_scoping()`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m pytest tests/test_console.py -q` → PASS.
Full suite: `python -m pytest tests -q` → PASS.

- [ ] **Step 6: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/console.py" "superset-with-workspace-ds4v/superset-workspaces/backend/src/enterprise/workspaces/entrypoint.py" "superset-with-workspace-ds4v/superset-workspaces/backend/tests/test_console.py"
git commit -m "feat(ws): serve the Workspaces console at /workspaces/"
```

---

### Task 10: Console frontend — build config, entry, App shell, Picker

**Files:**
- Modify: `superset-workspaces/frontend/package.json` (add `dependencies`: `react@^17.0.2`, `react-dom@^17.0.2`, `antd@^5`)
- Modify: `superset-workspaces/frontend/webpack.config.js` (export an array: MF config + standalone console config)
- Create: `superset-workspaces/frontend/console/index.tsx`
- Create: `superset-workspaces/frontend/console/App.tsx`
- Create: `superset-workspaces/frontend/console/components/Picker.tsx`

**Interfaces:**
- Consumes: `../src/api.ts` (`listWorkspaces`, `createWorkspace`, `workspacesUrl`, `request`, `me` added in Task 11/13 — see note), `../src/store.ts` (`getCurrentWorkspace`, `setCurrentWorkspace`).
- Produces: `dist/console.js` — standalone bundle (own React/antd, no externals), mounted by the backend template into `#root`.

- [ ] **Step 1: Install dependencies and verify node**

Run (workdir `superset-workspaces\frontend`): `node --version; npm --version; npm install react@^17.0.2 react-dom@^17.0.2 antd@^5 --save`
Expected: install completes; `package.json` gains a `dependencies` block.

- [ ] **Step 2: Split `webpack.config.js` into two configs**

Replace the module exports with an array. The first config is the current one unchanged (MF remote, `entry: {}` in prod). The second:

```js
const consoleConfig = {
  name: "console",
  entry: "./console/index.tsx",
  mode: isProd ? "production" : "development",
  output: {
    clean: false,
    filename: "console.js",
    chunkFilename: "console.[contenthash].js",
    path: path.resolve(__dirname, "dist"),
    publicPath: `/api/v1/extensions/${extensionConfig.publisher}/${extensionConfig.name}/`,
  },
  resolve: {
    extensions: [".ts", ".tsx", ".js", ".jsx"],
  },
  module: {
    rules: [
      {
        test: /\.tsx?$/,
        use: "ts-loader",
        exclude: /node_modules/,
      },
    ],
  },
};

module.exports = [mfConfig, consoleConfig];
```

Note: `output.clean` must be `false` on the console config or webpack wipes the MF remote's output; the MF config keeps `clean: true` (webpack runs both configs in sequence; to be safe set `clean: true` only on the MF config — if the console config runs second with clean:false it preserves everything).

- [ ] **Step 3: Write the console entry and App shell**

`console/index.tsx`:

```tsx
import React from "react";
import ReactDOM from "react-dom";
import "antd/dist/reset.css";
import App from "./App";

ReactDOM.render(<App />, document.getElementById("root"));
```

`console/App.tsx`:

```tsx
import React, { useEffect, useState } from "react";
import { ConfigProvider, Layout, Select, Typography } from "antd";
import { me, GLOBAL_WORKSPACE, WorkspaceContext } from "../src/api";
import { getCurrentWorkspace, setCurrentWorkspace } from "../src/store";
import Picker from "./components/Picker";

const { Header, Content } = Layout;

export default function App() {
  const [ctx, setCtx] = useState<WorkspaceContext | null>(null);
  const [current, setCurrent] = useState<string | null>(getCurrentWorkspace());

  useEffect(() => {
    me().then((c) => setCtx(c)).catch(() => setCtx({ is_global: false, workspaces: [] }));
  }, []);

  const options = [
    ...(ctx?.workspaces ?? []).map((w) => ({ value: w.slug, label: `${w.title} (${w.slug})` })),
    ...(ctx?.is_global ? [{ value: GLOBAL_WORKSPACE, label: "Global (everything)" }] : []),
  ];

  const switchContext = (value: string | null) => {
    setCurrentWorkspace(value);
    window.location.reload();
  };

  return (
    <ConfigProvider>
      <Layout>
        <Header style={{ background: "#fff", display: "flex", alignItems: "center", gap: 16, borderBottom: "1px solid #f0f0f0" }}>
          <Typography.Title level={4} style={{ margin: 0 }}>
            Workspaces
          </Typography.Title>
          <Select
            style={{ width: 280 }}
            placeholder="Select a workspace"
            value={current ?? undefined}
            onChange={switchContext}
            options={options}
            allowClear
          />
        </Header>
        <Content style={{ padding: 24 }}>
          {current === null ? (
            <Picker ctx={ctx} onCreate={(slug, title) => switchContext(slug)} />
          ) : (
            <Typography.Text>
              Workspace <b>{current}</b> — Members / Assets / Settings tabs come in Tasks 11-13.
            </Typography.Text>
          )}
        </Content>
      </Layout>
    </ConfigProvider>
  );
}
```

`console/components/Picker.tsx`:

```tsx
import React, { useState } from "react";
import { Button, Card, Empty, Form, Input, List, Typography, message } from "antd";
import { createWorkspace, GLOBAL_WORKSPACE, WorkspaceContext } from "../../src/api";
import { setCurrentWorkspace } from "../../src/store";

interface PickerProps {
  ctx: WorkspaceContext | null;
  onCreate: (slug: string) => void;
}

export default function Picker({ ctx, onCreate }: PickerProps) {
  const [creating, setCreating] = useState(false);

  const handleCreate = async (values: { slug: string; title?: string }) => {
    setCreating(true);
    try {
      await createWorkspace(values.slug, values.title || values.slug);
      onCreate(values.slug);
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
      setCreating(false);
    }
  };

  return (
    <div style={{ maxWidth: 640, margin: "0 auto" }}>
      <Typography.Title level={4}>Your workspaces</Typography.Title>
      {ctx && ctx.workspaces.length === 0 && <Empty description="No workspaces yet" />}
      <List
        dataSource={ctx?.workspaces ?? []}
        renderItem={(w) => (
          <List.Item
            actions={[
              <Button key="open" type="primary" onClick={() => setCurrentWorkspace(w.slug) && window.location.reload()}>
                Open
              </Button>,
            ]}
          >
            <List.Item.Meta title={w.title} description={`${w.slug} · role: ${w.role}`} />
          </List.Item>
        )}
      />
      {ctx?.is_global && (
        <Card size="small" style={{ marginTop: 16 }}>
          <Typography.Text>Admins can browse everything:</Typography.Text>
          <Button style={{ marginLeft: 8 }} onClick={() => { setCurrentWorkspace(GLOBAL_WORKSPACE); window.location.reload(); }}>
            Enter Global
          </Button>
        </Card>
      )}
      <Card title="Create workspace" size="small" style={{ marginTop: 16 }}>
        <Form onFinish={handleCreate} layout="vertical">
          <Form.Item name="slug" label="Slug" rules={[{ required: true, pattern: /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/ }]}>
            <Input placeholder="prod-finance" />
          </Form.Item>
          <Form.Item name="title" label="Title">
            <Input placeholder="Production Finance" />
          </Form.Item>
          <Button htmlType="submit" type="primary" loading={creating}>
            Create and open
          </Button>
        </Form>
      </Card>
    </div>
  );
}
```

- [ ] **Step 4: Build**

Run (workdir `superset-workspaces\frontend`): `npm run build`
Expected: success; `dist/` contains `remoteEntry.<hash>.js` (from the MF config) AND `console.js` (from the console config).

- [ ] **Step 5: Verify the console bundle is standalone**

Grep `dist/console.js` for `superset` — it must NOT reference `window.superset` (no `@apache-superset/core` import in console code; api.ts and store.ts are dependency-free).
Run: `Select-String -Path "dist\console.js" -Pattern "window.superset" | Measure-Object | Select-Object -ExpandProperty Count` → expect 0.

- [ ] **Step 6: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/frontend/package.json" "superset-with-workspace-ds4v/superset-workspaces/frontend/package-lock.json" "superset-with-workspace-ds4v/superset-workspaces/frontend/webpack.config.js" "superset-with-workspace-ds4v/superset-workspaces/frontend/console"
git commit -m "feat(ws): standalone console bundle with picker and context switcher"
```

---

### Task 11: Console — Members tab

**Files:**
- Create: `superset-workspaces/frontend/console/components/Members.tsx`
- Modify: `superset-workspaces/frontend/console/App.tsx` (render tabs)

**Interfaces:**
- Consumes: `../src/api.ts` (`listMembers`, `addMember`, `patchMember`, `deleteMember`, `Member`).
- Produces: `Members({ slug }: { slug: string })` — ported from the Phase 1 SQL Lab panel: member list with role `Select`, add-user input, remove button. Uses `role` from the `me()` payload of the current user to hide add/edit/remove for viewers (role === "viewer" → read-only list).

- [ ] **Step 1: Implement `Members.tsx`**

Port the Phase 1 panel (`frontend/src/components/WorkspacesPanel.tsx`) — read that file first and reuse its exact rendering/state logic, replacing the context plumbing with the `slug` prop and the same API functions. Key behavior:
- `useEffect` → `listMembers(slug)` → `result` array of `Member`.
- Add: input for username + role Select (viewer/editor/admin) → `addMember(slug, username, role)` → refresh.
- Role change: `patchMember(id, role)` → refresh.
- Remove: confirm → `deleteMember(id)` → refresh.
- Current user's role from `me()`: if `viewer`, disable the add form and role/remove actions.

- [ ] **Step 2: Wire the Members tab into `App.tsx`**

Replace the placeholder content when a workspace is active:

```tsx
import { Tabs } from "antd";
import Members from "./components/Members";
...
<Content style={{ padding: 24 }}>
  {current === null || current === GLOBAL_WORKSPACE ? (
    <Picker ctx={ctx} onCreate={(slug) => switchContext(slug)} />
  ) : (
    <Tabs
      items={[
        { key: "members", label: "Members", children: <Members slug={current} /> },
      ]}
    />
  )}
</Content>
```

- [ ] **Step 3: Build**

Run: `npm run build` → success.

- [ ] **Step 4: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/frontend/console"
git commit -m "feat(ws): console Members tab"
```

---

### Task 12: Console — Assets tab

**Files:**
- Modify: `superset-workspaces/frontend/src/api.ts` (add `listAssets`, `listAvailableAssets`, `linkAsset`, `unlinkAsset`, `me`, `WorkspaceContext`, `Asset` types)
- Create: `superset-workspaces/frontend/console/components/Assets.tsx`
- Modify: `superset-workspaces/frontend/console/App.tsx` (add Assets tab)

**Interfaces:**
- Consumes: Task 7 backend endpoints.
- Produces API helpers (paths under `workspacesUrl()`):

```ts
export const GLOBAL_WORKSPACE = "__global__";

export interface WorkspaceContext {
  is_global: boolean;
  workspaces: { slug: string; title: string; role: string }[];
}

export interface Asset {
  type: string;
  id: number;
  created_on?: string;
}

export function me(): Promise<{ result: WorkspaceContext }> {
  return request(workspacesUrl("/me"));
}

export function listAssets(slug: string, type?: string): Promise<{ result: Asset[] }> {
  return request(workspacesUrl(`/${slug}/assets`), { query: { type } });
}

export function listAvailableAssets(slug: string, type: string, q?: string): Promise<{ result: { id: number; name: string }[] }> {
  return request(workspacesUrl(`/${slug}/assets/available`), { query: { type, q } });
}

export function linkAsset(slug: string, type: string, id: number): Promise<{ result: Asset }> {
  return request(workspacesUrl(`/${slug}/assets/link`), { method: "POST", body: { type, id } });
}

export function unlinkAsset(slug: string, type: string, id: number): Promise<{ message?: string }> {
  return request(workspacesUrl(`/${slug}/assets/link`), { method: "DELETE", query: { type, id } });
}
```

- [ ] **Step 1: Add the API helpers to `src/api.ts`** (exact code above).
- [ ] **Step 2: Implement `Assets.tsx`**

Behavior (admin-gated server-side; hide link/unlink for viewers client-side using `me().is_global`/role from the parent):
- Type `Select` (dashboard/chart/dataset/database/saved_query) → `listAssets(slug, type)` table with unlink buttons.
- "Link asset" section: `listAvailableAssets(slug, type, q)` search with a debounce-free search button; each row gets a Link button → `linkAsset` → refresh both lists.
- Unlink: confirm → `unlinkAsset` → refresh.
- Show the current user's role via the `role` prop passed from `App` (from `me()`), disable mutations when `role === "viewer"`.

- [ ] **Step 3: Wire the Assets tab into `App.tsx`** (add `{ key: "assets", label: "Assets", children: <Assets slug={current} role={myRole} /> }`).
- [ ] **Step 4: Build** — `npm run build` → success.
- [ ] **Step 5: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/frontend/src/api.ts" "superset-with-workspace-ds4v/superset-workspaces/frontend/console"
git commit -m "feat(ws): console Assets tab with cross-workspace sharing"
```

---

### Task 13: Console — Settings tab + host entry cleanup

**Files:**
- Create: `superset-workspaces/frontend/console/components/Settings.tsx`
- Modify: `superset-workspaces/frontend/console/App.tsx` (Settings tab)
- Modify: `superset-workspaces/frontend/src/api.ts` (interceptor: skip header for `GLOBAL_WORKSPACE`)
- Modify: `superset-workspaces/frontend/src/store.ts` (mirror `ws.current` into the `ws_current` cookie)
- Modify: `superset-workspaces/frontend/src/index.tsx` (remove the `sqllab.panels` view registration + `WorkspacesPanel` import; retarget the "open" command to `/workspaces/`)

**Interfaces:**
- Produces: `Settings({ slug, role })` — rename (title), description, hibernate/activate (`patchWorkspace`), delete (`deleteWorkspace` → reload to picker). Admin-only mutations; view-only for others.

- [ ] **Step 1: Implement `Settings.tsx`**

Uses `patchWorkspace(slug, { title, status })` and `deleteWorkspace(slug)` from `src/api.ts` (both exist). Delete then `setCurrentWorkspace(null); window.location.reload();`. Hibernate sets `status: "hibernated"` (note: the resolver 409s hibernated workspaces — switching to a hibernated workspace is blocked; after hibernating, switch to picker).

- [ ] **Step 2: Wire the Settings tab into `App.tsx`** (`{ key: "settings", label: "Settings", children: <Settings slug={current} role={myRole} /> }`).
- [ ] **Step 3: Update `src/api.ts` interceptor**

In `installFetchInterceptor`, change:

```ts
if (slug && resolved.startsWith(window.location.origin) && isApiUrl(resolved)) {
```
to:
```ts
if (
  slug &&
  slug !== GLOBAL_WORKSPACE &&
  resolved.startsWith(window.location.origin) &&
  isApiUrl(resolved)
) {
```

- [ ] **Step 4: Update `src/store.ts` to mirror the cookie**

```ts
const COOKIE_KEY = "ws_current";

function writeCookie(slug: string | null): void {
  if (slug) {
    document.cookie = `${COOKIE_KEY}=${encodeURIComponent(slug)}; path=/; SameSite=Lax`;
  } else {
    document.cookie = `${COOKIE_KEY}=; path=/; SameSite=Lax; Max-Age=0`;
  }
}
```

Call `writeCookie(slug)` inside `setCurrentWorkspace` (both branches).

- [ ] **Step 5: Update `src/index.tsx`**

- Remove `import WorkspacesPanel from "./components/WorkspacesPanel";` and the whole `views.registerView(...)` block.
- Keep `installFetchInterceptor();` and both commands.
- Retarget the "open" command body: `window.open("/workspaces/");`
- Remove the `PANEL_VIEW_ID` export comment if it references the panel (keep the export only if still referenced; otherwise drop it).
- `views` import can be removed if no longer used.

- [ ] **Step 6: Build + verify dist**

Run: `npm run build` → success; `dist/console.js` exists.
Run the full backend suite (unchanged, must stay green): `python -m pytest tests -q`.

- [ ] **Step 7: Commit**

```bash
git add "superset-with-workspace-ds4v/superset-workspaces/frontend"
git commit -m "feat(ws): console Settings tab, global-context interceptor, drop SQL Lab panel"
```

---

### Task 14: Bundle, deploy, live verification

**Files:**
- Modify: none (deployment + verification)

**Interfaces:**
- Consumes: everything above; smoke container `superset-ws-smoke` (`apache/superset:6.1.0`, port 8089, admin/admin), Chrome remote debugging on port 9222 with profile `%TEMP%\opencode\chrome-profile`.

- [ ] **Step 1: Bundle the extension**

Run (workdir `superset-workspaces`): `superset-extensions.exe bundle`
Expected: `workspaces-0.1.0.supx` regenerated at the repo root.

- [ ] **Step 2: Deploy into the smoke container**

```powershell
Copy-Item "superset-workspaces\workspaces-0.1.0.supx" "superset-workspaces\dev\extensions\workspaces-0.1.0.supx" -Force
docker restart superset-ws-smoke
Start-Sleep -Seconds 45
docker logs superset-ws-smoke 2>&1 | Select-String -Pattern "Traceback|workspaces" 
```

Expected: no traceback from the workspaces hooks; boot completes.

- [ ] **Step 3: Verify the console route and APIs (curl in container)**

```powershell
docker exec superset-ws-smoke sh -c 'curl -s -o /dev/null -w "%{http_code}" http://localhost:8088/workspaces/'
```

Login first (admin/admin) via the browser, then:
- `GET /workspaces/` → 200 HTML containing `console.js`
- `GET /api/v1/extensions/` lists `enterprise.workspaces`
- `GET /api/v1/extensions/enterprise/workspaces/console.js` → 200 JS

- [ ] **Step 4: Browser verification — context switcher + console**

Attach Playwright to `http://localhost:9222` (Chrome must be running with `--remote-debugging-port=9222 --user-data-dir=%TEMP%\opencode\chrome-profile`):
1. Navigate to `http://localhost:8089/login/`, log in as `admin/admin`.
2. Go to `/workspaces/` → picker shows "Create workspace" and "Enter Global".
3. Create workspace `acme` → auto-switches (reload) → Members/Assets/Settings tabs render.
4. Switch context to `__global__` → cookie `ws_current=__global__`; header absent on API calls (check via network tab that no request carries `X-Workspace`).

- [ ] **Step 5: Browser verification — isolation matrix**

Per spec §7, as `admin` in workspace `acme`:
1. `GET /api/v1/dashboard/` (with `X-Workspace: acme` header, via the interceptor) lists only acme-linked dashboards.
2. Create a dashboard in acme (`POST /api/v1/dashboard/` with the header) → verify `ws_workspace_assets` gained the row (docker exec sqlite/metadata query).
3. Without the header (picker), `GET /api/v1/dashboard/` → empty list (admin is global → unfiltered; verify admin sees all). Then log in as a non-admin user (create one via the Users page with a viewer membership in acme) → picker mode shows empty dashboard list and nav shows only "Workspaces".
4. PATCH a dashboard not linked to acme → 403.
5. `POST /api/v1/sqllab/execute/` with a `database_id` not linked → 403.
6. Nav: picker mode (non-admin) hides Dashboards/Charts/Datasets/SQL Lab; with cookie `ws_current=acme` everything shows.

Use `playwright_browser_run_code_unsafe` for header injection: `await page.request.fetch(...)` or `page.evaluate` with a `fetch` that sets `X-Workspace` explicitly; or drive the app UI (set localStorage `ws.current` via `page.evaluate` then reload).

- [ ] **Step 6: Verify Phase 1 features still work**

Members API, switcher flows, CLI `members` group (run `superset-ws members list --help` output) — no regressions.

- [ ] **Step 7: Commit any fixes**

If verification surfaced bugs, fix with new TDD tasks (follow the same pattern) and commit:
```bash
git add -A "superset-with-workspace-ds4v/superset-workspaces"
git commit -m "fix(ws): verification fixes"
```

---

### Task 15: Docs

**Files:**
- Modify: `docs/architecture.md` (§18 — F3 complete, workspace-container model, console, context, nav supersede the earlier nav-placement verdict)
- Modify: `docs/superpowers/specs/2026-08-03-workspace-containers-design.md` (Status: implemented)

- [ ] **Step 1: Update `docs/architecture.md` §18**

Read the existing §18 first. Update: F3 (workspace-scoped visibility) is complete via the enforcement layer; the workspace-as-container model replaces the sibling-nav-placement verdict (top-level "Workspaces" item now links to the console); document the context model (`localStorage ws.current` / `X-Workspace` / `g.workspace` / `__global__`), the `ws_current` cookie used by nav, the console at `/workspaces/`, and the asset link/unlink sharing semantics.

- [ ] **Step 2: Update the spec status**

Change `Status: Approved (design), pending implementation plan` → `Status: Implemented (Phase 1.5)`.

- [ ] **Step 3: Commit**

```bash
git add "superset-with-workspace-ds4v/docs/architecture.md" "superset-with-workspace-ds4v/docs/superpowers/specs/2026-08-03-workspace-containers-design.md"
git commit -m "docs(ws): Phase 1.5 workspace containers implemented"
```

- [ ] **Step 4: Final verification**

Run the full backend suite one last time (expect 91 + new tests, all green) and confirm `git log --oneline -20` shows the 15 commits in order.
