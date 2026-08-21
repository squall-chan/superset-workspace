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

"""
Derived FAB role sync (ADR-004).

FAB roles are *derived* from ``ws_memberships``: each membership maps to the
role ``[WS:<slug>]:<role>`` (e.g. ``[WS:prod-finance]:editor``). This module
keeps the FAB ``ab_role``/``ab_user_role`` tables consistent with the
membership table:

* ``sync_user(user_id)``   — reconcile one user (called after membership writes)
* ``sync_workspace(slug)`` — reconcile every member of a workspace
* ``sync_all()``           — full reconciliation (idempotent, safe to run on a
                             schedule / after bulk imports)

Non-derived roles (``Admin``, ``Alpha``, ``Gamma``, custom roles, ...) are
never touched. The ``[WS:`` prefix is reserved for this extension: only
derived roles are added/removed/replaced.

Derived roles also carry *capability* permission sets (``_canonical_permissions``):
editor/admin roles get SQL Lab + write access, viewer roles get read-only
pairs. The per-workspace hard-scoping still confines everything to the active
workspace.

The FAB security models are resolved through a replaceable hook so the module
stays importable outside the host (tests inject an in-memory harness).
"""

from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from enterprise.workspaces.daos import get_session
from enterprise.workspaces.models import Membership, Workspace

#: Reserved prefix for derived workspace roles.
ROLE_PREFIX = "[WS:"
#: Separator between slug and level inside the derived role name.
ROLE_SEP = "]:"

#: (action, view menu) pairs granted to derived editor/admin roles.
WRITE_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_write", "Dashboard"),
    ("can_write", "Chart"),
    ("can_write", "Dataset"),
    ("can_write", "Database"),
    ("can_write", "SavedQuery"),
)

#: SQL Lab access pairs. Mirrors Superset's ``SQLLAB_ONLY_PERMISSIONS``
#: (security/manager.py) so derived editor/admin roles can actually reach
#: SQL Lab: the nav item (``menu_access``), the SQLLab REST API, saved
#: queries and query-state views.
SQL_LAB_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_read", "SavedQuery"),
    ("can_export", "SavedQuery"),
    ("can_read", "Query"),
    ("can_export_csv", "Query"),
    ("can_get_results", "SQLLab"),
    ("can_execute_sql_query", "SQLLab"),
    ("can_estimate_query_cost", "SQLLab"),
    ("can_format_sql", "SQLLab"),
    ("can_export_csv", "SQLLab"),
    ("can_read", "SQLLab"),
    ("can_sqllab_history", "Superset"),
    ("can_sqllab", "Superset"),
    ("can_activate", "TabStateView"),
    ("can_get", "TabStateView"),
    ("can_delete_query", "TabStateView"),
    ("can_post", "TabStateView"),
    ("can_delete", "TabStateView"),
    ("can_put", "TabStateView"),
    ("can_migrate_query", "TabStateView"),
    ("menu_access", "SQL Lab"),
    ("menu_access", "SQL Editor"),
    ("menu_access", "Saved Queries"),
    ("menu_access", "Query Search"),
    ("can_read", "SqlLabPermalinkRestApi"),
    ("can_write", "SqlLabPermalinkRestApi"),
    ("can_post", "TableSchemaView"),
    ("can_expanded", "TableSchemaView"),
    ("can_delete", "TableSchemaView"),
)

#: RLS management pairs granted to derived admin roles. Scope is enforced by
#: ``rls.install_rls_scoping`` — the permission itself is inert outside a
#: workspace context (picker mode stays host-admin-only via the backstop in
#: ``scoping._write_guard``).
RLS_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_read", "Row Level Security"),
    ("can_write", "Row Level Security"),
    ("menu_access", "Row Level Security"),
)

#: Settings management pairs for derived editor/admin roles (workspace-scoped
#: by ``settings.install_settings_scoping``).
SETTINGS_WRITE_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_read", "CssTemplate"),
    ("can_write", "CssTemplate"),
    ("menu_access", "CSS Templates"),
    ("can_read", "Theme"),
    ("can_write", "Theme"),
    ("menu_access", "Themes"),
    ("can_read", "Annotation"),
    ("can_write", "Annotation"),
    ("menu_access", "Annotation Layers"),
    ("menu_access", "Databases"),
    ("menu_access", "Data"),
    ("menu_access", "Manage"),
)

#: Read-only pairs for derived viewer roles (chart annotation rendering).
SETTINGS_READ_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_read", "CssTemplate"),
    ("can_read", "Theme"),
    ("can_read", "Annotation"),
)

#: Read-only additions for derived viewer roles.
VIEWER_PAIRS: tuple[tuple[str, str], ...] = (
    ("can_read", "Dashboard"),
    ("can_read", "Chart"),
    ("can_read", "Dataset"),
    ("can_read", "Database"),
    ("can_read", "SavedQuery"),
)

def derived_role_name(slug: str, role: str) -> str:
    """Compute the FAB role name for a membership, e.g. ``[WS:acme]:editor``."""
    return f"{ROLE_PREFIX}{slug}{ROLE_SEP}{role}"


def is_derived_role(name: str) -> bool:
    """True if the role name was generated by this extension."""
    return name.startswith(ROLE_PREFIX)


# ---------------------------------------------------------------------------
# Replaceable security-manager hook (host session + FAB models)
# ---------------------------------------------------------------------------


def _resolve_models():
    """Import FAB security models lazily (host has them; tests may stub)."""
    from flask_appbuilder.security.sqla.models import Role, User

    return Role, User


def _canonical_permissions(role_level: str, session: Session) -> list:
    """Existing PermissionView rows matching the role-level pair matrix."""
    if role_level == "admin":
        pairs = (
            WRITE_PAIRS
            + SQL_LAB_PAIRS
            + RLS_PAIRS
            + SETTINGS_WRITE_PAIRS
            + (("menu_access", "Security"),)
        )
    elif role_level == "editor":
        pairs = WRITE_PAIRS + SQL_LAB_PAIRS + SETTINGS_WRITE_PAIRS
    else:
        pairs = VIEWER_PAIRS + SETTINGS_READ_PAIRS
    pairs = tuple(dict.fromkeys(pairs))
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
            .filter(
                PermissionView.permission.has(Permission.name == action),
                PermissionView.view_menu.has(ViewMenu.name == view_menu),
            )
            .first()
        )
        if pv is not None:
            pvs.append(pv)
    return pvs


def _get_security_session() -> Session:
    """Session for FAB security tables (host scoped session by default)."""
    return get_session()


def resolve_user_id(
    username: str, *, session: Session | None = None
) -> int | None:
    """Look up a host user by ``ab_user.username`` (case-insensitive)."""
    _role_model, user_model = _resolve_models()
    session = session if session is not None else _get_security_session()
    user = (
        session.query(user_model)
        .filter(user_model.username.ilike(username))
        .first()
    )
    return user.id if user is not None else None


def get_user_info(
    user_id: int, *, session: Session | None = None
) -> dict[str, str] | None:
    """Best-effort ``{username, email}`` for a host user id."""
    _role_model, user_model = _resolve_models()
    session = session if session is not None else _get_security_session()
    user = session.query(user_model).get(user_id)
    if user is None:
        return None
    info: dict[str, str] = {"username": user.username}
    email = getattr(user, "email", None)
    if email:
        info["email"] = email
    return info


def sync_user(
    user_id: int,
    *,
    session: Session | None = None,
    role_model: type | None = None,
    user_model: type | None = None,
    membership_model: type = Membership,
) -> bool:
    """Reconcile the derived FAB roles of one user with ``ws_memberships``.

    Returns True when the user's roles changed.

    ``role_model``/``user_model`` are injectable for tests; they default to
    FAB's security models imported lazily.
    """
    if role_model is None or user_model is None:
        role_model, user_model = _resolve_models()
    session = session if session is not None else _get_security_session()

    user = session.query(user_model).get(user_id)
    if user is None:
        return False

    memberships = (
        session.query(membership_model)
        .filter(membership_model.user_id == user_id)
        .all()
    )
    desired = {
        derived_role_name(m.workspace.slug, m.role)
        for m in memberships
        if m.workspace is not None
    }

    current_derived = {
        r.name for r in user.roles if is_derived_role(r.name)
    }
    roles_changed = current_derived != desired

    by_name = {r.name: r for r in session.query(role_model).all()}
    new_roles = []
    for name in desired:
        role = by_name.get(name)
        if role is None:
            role = role_model(name=name)
            session.add(role)
            by_name[name] = role
        level = name.rsplit(ROLE_SEP, 1)[-1]
        canonical = _canonical_permissions(level, session)
        if set(role.permissions) != set(canonical):
            role.permissions = canonical
        new_roles.append(role)

    # Keep every non-derived role, replace the derived subset wholesale.
    if roles_changed:
        user.roles = [r for r in user.roles if not is_derived_role(r.name)] + new_roles
    session.commit()
    return roles_changed


def sync_workspace(
    slug: str,
    *,
    session: Session | None = None,
    workspace_model: type = Workspace,
    membership_model: type = Membership,
) -> int:
    """Reconcile every member of a workspace. Returns the number of users touched."""
    session = session if session is not None else _get_security_session()
    workspace = (
        session.query(workspace_model)
        .filter(workspace_model.slug == slug)
        .first()
    )
    if workspace is None:
        return 0
    user_ids = {
        m.user_id
        for m in session.query(membership_model)
        .filter(membership_model.workspace_id == workspace.id)
        .all()
    }
    for uid in user_ids:
        sync_user(uid, session=session, membership_model=membership_model)
    return len(user_ids)


def sync_all(
    *,
    session: Session | None = None,
    membership_model: type = Membership,
) -> int:
    """Reconcile all users that have (or had) derived roles. Returns users touched."""
    session = session if session is not None else _get_security_session()

    # Every user referenced by a membership.
    user_ids = {
        m.user_id for m in session.query(membership_model).all()
    }

    # Plus users that still hold a derived role but have no membership
    # (deleted memberships that were never re-synced).
    role_model, user_model = _resolve_models()
    derived = (
        session.query(user_model)
        .filter(user_model.roles.any(
            role_model.name.like(f"{ROLE_PREFIX}%")
        ))
        .all()
    )
    user_ids.update(u.id for u in derived)

    for uid in user_ids:
        sync_user(uid, session=session, membership_model=membership_model)
    return len(user_ids)


__all__ = [
    "ROLE_PREFIX",
    "ROLE_SEP",
    "RLS_PAIRS",
    "SETTINGS_READ_PAIRS",
    "SETTINGS_WRITE_PAIRS",
    "derived_role_name",
    "get_user_info",
    "is_derived_role",
    "resolve_user_id",
    "sync_all",
    "sync_user",
    "sync_workspace",
]
