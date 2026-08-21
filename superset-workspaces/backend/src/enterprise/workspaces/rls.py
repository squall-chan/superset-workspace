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

The host's ``RLSRestApi`` (``/api/v1/rowlevelsecurity/``) manages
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

import functools
import json
import traceback
from typing import Any

from enterprise.workspaces.daos import WorkspaceAssetDAO, get_session
from enterprise.workspaces.models import Workspace
from enterprise.workspaces.scoping import is_admin_user, resolve_context
from enterprise.workspaces.security import derived_role_name, is_derived_role

RLS_VIEW_MENU = "Row Level Security"
RLS_PATH_PREFIX = "api/v1/rowlevelsecurity"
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


def rule_owned_by_id(pk: Any, workspace: Workspace) -> bool:
    """True when rule ``pk`` exists and is owned by ``workspace`` (DB-backed).

    The host list serializer does not reliably include ``roles`` in every
    column shape, so ownership is resolved from the stored rule instead of
    the response payload.
    """
    if pk is None:
        return False
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        return False
    rule = get_rule(pk)
    return rule is not None and rule_owned_by(rule, workspace)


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
    def wrapped(*args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        resp = original(*args, **kwargs)
        if ctx["mode"] == "workspace" and resp.status_code == 200:
            payload = resp.get_json()
            if isinstance(payload, dict):
                result = payload.get("result") or []
                owned = [
                    item
                    for item in result
                    if rule_owned_by_id(item.get("id"), ctx["workspace"])
                ]
                payload = dict(payload)
                payload["result"] = owned
                payload["count"] = len(owned)
                resp.set_data(json.dumps(payload))
        return resp

    return wrapped


def _wrap_rls_get(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            if not rule_owned_by_id(kwargs.get("pk"), ctx["workspace"]):
                return _deny("Row level security rule not found", 404)
        return original(*args, **kwargs)

    return wrapped


def _wrap_rls_post(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context, request

        if not has_request_context():
            return original(*args, **kwargs)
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
        return original(*args, **kwargs)

    return wrapped


def _wrap_rls_put(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context, request

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            if not rule_owned_by_id(kwargs.get("pk"), ctx["workspace"]):
                return _deny("Row level security rule not found", 404)
            payload = request.json or {}
            if "roles" not in payload or "tables" not in payload:
                return _deny(
                    "roles and tables are required (PUT replaces them)", 422
                )
            errors = validate_rls_payload(
                payload, ctx["workspace"], require_required=False
            )
            if errors:
                return _deny("; ".join(errors), 422)
            if payload.get("name") is not None:
                payload["name"] = prefixed_rule_name(
                    ctx["workspace"].slug, payload["name"]
                )
        return original(*args, **kwargs)

    return wrapped


def _wrap_rls_bulk_delete(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            for rid in kwargs.get("rison") or []:
                if not rule_owned_by_id(rid, ctx["workspace"]):
                    return _deny(
                        f"Rule {rid} is not part of workspace "
                        f"{ctx['workspace'].slug}"
                    )
        return original(*args, **kwargs)

    return wrapped


def _wrap_rls_delete(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        if ctx["mode"] == "workspace":
            if not rule_owned_by_id(kwargs.get("pk"), ctx["workspace"]):
                return _deny("Row level security rule not found", 404)
        return original(*args, **kwargs)

    return wrapped


def _wrap_rls_info(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        return original(*args, **kwargs)

    return wrapped


def _wrap_rls_related(original):
    @functools.wraps(original)
    def wrapped(*args, **kwargs):
        from flask import has_request_context

        if not has_request_context():
            return original(*args, **kwargs)
        ctx = resolve_context()
        allowed, message = decide_rls_access(ctx, _current_user())
        if not allowed:
            return _deny(message)
        resp = original(*args, **kwargs)
        if ctx["mode"] == "workspace" and resp.status_code == 200:
            payload = resp.get_json()
            if not isinstance(payload, dict):
                return resp
            resource = kwargs.get("related_resource") or kwargs.get("column_name")
            result = payload.get("result") or []
            if resource == "roles":
                allowed_names = rls_role_names(ctx["workspace"].slug)
                allowed_ids = _derived_role_ids(ctx["workspace"])
                filtered = [
                    item
                    for item in result
                    if item.get("text") in allowed_names
                    or item.get("value") in allowed_ids
                    or item.get("name") in allowed_names
                    or item.get("id") in allowed_ids
                ]
            elif resource == "tables":
                linked = {
                    row.asset_id
                    for row in WorkspaceAssetDAO.list_for_workspace(
                        ctx["workspace"].id, "dataset"
                    )
                }
                filtered = [
                    item
                    for item in result
                    if item.get("value") in linked or item.get("id") in linked
                ]
            else:
                return resp
            payload = dict(payload)
            payload["result"] = filtered
            resp.set_data(json.dumps(payload))
        return resp

    return wrapped


_RLS_SCOPING_INSTALLED = False


def install_rls_scoping(app=None) -> bool:
    """Wrap the host ``RLSRestApi`` methods AND its routed view functions
    (idempotent, fail-soft).

    FAB captures bound-method view functions when the API is registered, so
    wrapping the class alone never affects live requests — the routed
    ``app.view_functions["RLSRestApi.<method>"]`` entries are re-wrapped
    here instead. Failures are per-method (report + continue): a host
    upgrade drift must not silently leave the granted permission unscoped.
    Returns False when any wrap failed (callers should log loudly).
    """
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
        ("delete", _wrap_rls_delete),
        ("info", _wrap_rls_info),
        ("related", _wrap_rls_related),
    )
    ok = True
    for name, wrapper in wrappers:
        try:
            original = getattr(RLSRestApi, name)
            setattr(RLSRestApi, name, wrapper(original))
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"[workspaces] rls-scoping: cannot wrap method {name}: {exc}")
            traceback.print_exc()
    if app is None:
        try:
            from flask import current_app

            app = current_app._get_current_object()
        except Exception:  # noqa: BLE001 - no app context (unit tests)
            app = None
    if app is not None:
        for endpoint in list(app.view_functions):
            if not endpoint.startswith("RLSRestApi."):
                continue
            name = endpoint.rsplit(".", 1)[-1]
            factory = dict(wrappers).get(name)
            if factory is None:
                continue
            try:
                app.view_functions[endpoint] = factory(
                    app.view_functions[endpoint]
                )
            except Exception as exc:  # noqa: BLE001
                ok = False
                print(
                    f"[workspaces] rls-scoping: cannot wrap endpoint "
                    f"{endpoint}: {exc}"
                )
                traceback.print_exc()
    _RLS_SCOPING_INSTALLED = True
    return ok


__all__ = [
    "RLS_PATH_PREFIX",
    "RLS_VIEW_MENU",
    "decide_rls_access",
    "get_rule",
    "has_global_rls_write",
    "install_rls_scoping",
    "prefixed_rule_name",
    "rule_owned_by",
    "rule_owned_by_id",
    "rls_role_names",
    "validate_rls_payload",
]
