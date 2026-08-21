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

"""Workspace context resolution + hard-scoping primitives (Phase 1.5).

This module contains only pure, host-independent logic; the Flask/host hooks
that use it live in the same file below (``register_scoping``) and fail soft.
"""

from __future__ import annotations

import functools
import importlib
import traceback
from typing import Any

from enterprise.workspaces.context import TTLCache
from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO, get_session
from enterprise.workspaces.sync import sync_user_on_login
from enterprise.workspaces.models import (
    MembershipRole,
    Workspace,
    WorkspaceAsset,
)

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


def is_admin_user(user: Any) -> bool:
    """Workspace superuser = the user holds the FAB ``Admin`` role."""
    roles = getattr(user, "roles", None) or []
    return any(getattr(role, "name", None) == ADMIN_ROLE_NAME for role in roles)


def workspace_role(workspace: Workspace, user: Any) -> str | None:
    """Role of ``user`` inside ``workspace`` (membership wins; a FAB Admin
    without a membership row resolves to ``admin`` — superuser)."""
    if workspace is None or user is None:
        return None
    if not getattr(user, "is_authenticated", False):
        return None
    user_id = getattr(user, "id", None)
    if user_id is None:
        return None
    role = membership_role(workspace.id, user_id)
    if role is None and is_admin_user(user):
        return MembershipRole.ADMIN
    return role


def is_workspace_admin(workspace: Workspace, user: Any) -> bool:
    """True when ``user`` may administer ``workspace`` (membership admin or
    FAB Admin superuser)."""
    return workspace_role(workspace, user) == MembershipRole.ADMIN


def resolve_context(workspace: Workspace | None = None, user: Any = None) -> dict:
    """Resolve the request context into workspace or picker mode.

    workspace context: ``X-Workspace`` header resolved to a workspace the
    user may access (membership role, or ``admin`` for FAB Admin even
    without a membership row).
    picker mode:       no active workspace — every asset list is empty; the
                       console at ``/workspaces/`` is the only UI.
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
        return {
            "mode": "workspace",
            "workspace": workspace,
            "role": workspace_role(workspace, user),
        }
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
    """Scope a list/detail query to workspace-linked asset ids.

    workspace mode: linked assets only (replaces host owner-visibility).
    picker mode / non-member: empty — ``in_([])`` renders as ``IN (NULL)``,
    an empty result set.
    """
    workspace = ctx["workspace"]
    if workspace is None or ctx["role"] is None:
        return query.filter(model.id.in_(set()))
    allowed = linked_asset_ids(workspace.id, asset_type)
    return query.filter(model.id.in_(allowed))


_READ_SCOPING_INSTALLED = False


def install_read_scoping() -> bool:
    """Wrap ``apply`` on the host access-filter classes (idempotent).

    In workspace mode the wrapper scopes the query to workspace-linked asset
    ids only — the host owner-visibility filter is bypassed (membership
    replaces host visibility). Picker mode and non-members see nothing.
    Outside a Flask request context the original filter result is returned
    untouched.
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
            print(
                f"[workspaces] read-scoping: cannot wrap "
                f"{module_name}.{filter_name}: {exc}"
            )
            traceback.print_exc()
            all_ok = False
            continue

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
    _READ_SCOPING_INSTALLED = True
    return all_ok


_HOST_WRITE_RESOURCES = (
    "dashboard",
    "chart",
    "dataset",
    "database",
    "saved_query",
    "css_template",
    "theme",
    "annotation_layer",
)


def match_resource(path: str) -> tuple[str | None, int | None]:
    """Return (resource, pk) for host ModelRestApi write routes.

    ``/api/v1/<resource>/<pk>`` -> (resource, pk); ``/api/v1/<resource>/``
    -> (resource, None). Anything else -> (None, None). Nested sub-routes
    (annotation layers' annotations, theme system-flag routes) are excluded:
    they are scoped by their own view-function wrappers or are host-level.
    """
    parts = path.strip("/").split("/")
    if (
        len(parts) in (3, 4)
        and parts[0] == "api"
        and parts[1] == "v1"
        and parts[2] in _HOST_WRITE_RESOURCES
    ):
        pk: int | None = None
        if len(parts) == 4 and parts[3].isdigit():
            pk = int(parts[3])
        elif len(parts) == 4 and parts[2] in ("theme", "annotation_layer"):
            return None, None
        return parts[2], pk
    return None, None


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


def decide_execute(db_id: int | None, ctx: dict, linked: set[int]) -> bool:
    """True = allow SQL Lab execution against ``db_id``."""
    if ctx["workspace"] is None or ctx["role"] in (None, "viewer"):
        return False
    return db_id is not None and db_id in linked


def _write_guard():
    """Flask ``before_request``: 403 for disallowed writes/creates."""
    from flask import jsonify, request

    from enterprise.workspaces.rls import RLS_PATH_PREFIX, decide_rls_access
    from enterprise.workspaces.settings import SETTINGS_WRITE_RESOURCES

    # ``request.path`` never carries the trailing slash (Flask normalizes it),
    # so compare against the slash-less form.
    path = request.path.strip("/")
    if path.startswith(RLS_PATH_PREFIX):
        if request.method not in ("POST", "PUT", "DELETE"):
            return None
        try:
            from flask import g

            ctx = resolve_context()
            allowed, _ = decide_rls_access(ctx, getattr(g, "user", None))
            if not allowed:
                return (
                    jsonify(
                        {"message": "Admin role required to manage row level security"}
                    ),
                    403,
                )
        except Exception:  # noqa: BLE001 - fail closed for RLS writes
            traceback.print_exc()
            return (
                jsonify(
                    {"message": "Admin role required to manage row level security"}
                ),
                403,
            )
        return None

    if request.method not in ("POST", "PATCH", "DELETE"):
        return None
    if path == "api/v1/sqllab/execute":
        if request.method != "POST":
            return None
        try:
            ctx = resolve_context()
            linked = (
                linked_asset_ids(ctx["workspace"].id, "database")
                if ctx["workspace"] is not None
                else set()
            )
            if not decide_execute(
                (request.json or {}).get("database_id"), ctx, linked
            ):
                return (
                    jsonify(
                        {"message": "Database is not part of the active workspace"}
                    ),
                    403,
                )
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        return None

    resource, pk = match_resource(request.path)
    if resource is None:
        return None
    if resource in SETTINGS_WRITE_RESOURCES:
        # CSS Templates/Themes/Annotation Layers are scoped by the
        # view-function wrappers in settings.py (incl. the picker-mode
        # host-access gate) — the generic guard must not pre-empt them.
        return None
    try:
        ctx = resolve_context()
        linked = (
            linked_asset_ids(ctx["workspace"].id, resource)
            if ctx["workspace"] is not None
            else set()
        )
        if not decide_write(resource, request.method, pk, ctx, linked):
            return (
                jsonify(
                    {"message": "Workspace context is required for this operation"}
                ),
                403,
            )
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return None


def install_write_guard(app) -> bool:
    if app.extensions.get("ws_write_guard"):
        return True
    try:
        app.before_request(_write_guard)
        app.extensions["ws_write_guard"] = True
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    return True


_SQLLAB_SCOPING_INSTALLED = False


def filter_sqllab_databases(
    databases: dict[int, Any], ctx: dict, linked: set[int]
) -> dict[int, Any]:
    if ctx["workspace"] is None or ctx["role"] in (None, "viewer"):
        return {}
    return {db_id: data for db_id, data in databases.items() if db_id in linked}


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
                result["databases"] = filter_sqllab_databases(
                    result.get("databases", {}), ctx, linked
                )
                return result
            except Exception:  # noqa: BLE001 - fail soft
                traceback.print_exc()
                return _original(user_id)

        module.bootstrap_sqllab_data = wrapped
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _SQLLAB_SCOPING_INSTALLED = True
    return True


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
        if ctx["workspace"] is None:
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
    if app.extensions.get("ws_auto_link"):
        return True
    try:
        app.after_request(_auto_link)
        app.extensions["ws_auto_link"] = True
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    return True


_SERVER_SIDE_LINK_INSTALLED = False


def link_from_redirect_location(
    location: str, workspace: Workspace, user: Any
) -> bool:
    """Link a dashboard created by a server-side view into the workspace.

    The host's ``/dashboard/new/`` view creates the dashboard outside the REST
    API (where the after-request auto-link hook runs), then redirects to its
    edit page. Editors/admins in the active workspace get the new dashboard
    linked; viewers and non-members do not.
    """
    import re as _re

    match = _re.search(r"/superset/dashboard/(\d+)/?", location or "")
    if match is None:
        return False
    role = workspace_role(workspace, user)
    if role not in (MembershipRole.EDITOR, MembershipRole.ADMIN):
        return False
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    return (
        WorkspaceAssetDAO.link(workspace.id, "dashboard", int(match.group(1)))
        is not None
    )


def _server_create_link_after_request(response):
    """Link dashboards created by server-side views.

    The host's ``/dashboard/new/`` view (and similar server-side create
    flows) creates the dashboard outside the REST API — where the
    after-request auto-link hook runs — and answers with a redirect to the
    new dashboard's edit page. Any 3xx whose ``Location`` points at a
    dashboard edit URL is treated as such a creation when a workspace is
    active.
    """
    try:
        from flask import g, has_request_context, request

        if not has_request_context():
            return response
        if response.status_code not in (301, 302):
            return response
        slug = request.cookies.get("ws_current")
        if not slug:
            return response
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return response
        link_from_redirect_location(
            response.headers.get("Location", ""),
            workspace,
            getattr(g, "user", None),
        )
    except Exception:  # noqa: BLE001 - never break the host response
        traceback.print_exc()
    return response


def install_server_side_create_link(app) -> bool:
    """After-request hook: link UI-created dashboards into the workspace
    (idempotent)."""
    global _SERVER_SIDE_LINK_INSTALLED
    if _SERVER_SIDE_LINK_INSTALLED:
        return True
    try:
        app.after_request(_server_create_link_after_request)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _SERVER_SIDE_LINK_INSTALLED = True
    return True


_IMPORT_LINK_INSTALLED = False


def _request_workspace():
    """Active workspace for the current request: header first (``g.workspace``
    from the resolver), ``ws_current`` cookie as fallback."""
    from flask import g, request

    workspace = getattr(g, "workspace", None)
    if workspace is not None:
        return workspace
    slug = request.cookies.get("ws_current")
    if slug:
        return WorkspaceDAO.get_by_slug(slug)
    return None


def link_imported_dashboards(
    before_max: int, after_max: int, workspace: Workspace, user: Any
) -> int:
    """Link dashboards created by a bulk import into the workspace.

    The import runs synchronously inside the request, so the exclusive id
    window ``(before_max, after_max]`` captures exactly the dashboards it
    created. Editors/admins get the links; viewers and non-members do not.
    Returns the number of links created.
    """
    role = workspace_role(workspace, user)
    if role not in (MembershipRole.EDITOR, MembershipRole.ADMIN):
        return 0
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    linked = 0
    for dashboard_id in range(before_max + 1, after_max + 1):
        if (
            WorkspaceAssetDAO.link(workspace.id, "dashboard", dashboard_id)
            is not None
        ):
            linked += 1
    return linked


def _import_link_wrapped(original_run):
    """Wrap the host dashboard import command: link imported dashboards."""

    @functools.wraps(original_run)
    def wrapped(self):
        before_max: int | None = None
        try:
            from sqlalchemy import func

            from superset import db as superset_db
            from superset.models.dashboard import Dashboard

            before_max = (
                superset_db.session.query(func.max(Dashboard.id)).scalar() or 0
            )
        except Exception:  # noqa: BLE001 - host imports may be unavailable
            traceback.print_exc()
        result = original_run(self)
        if before_max is None:
            return result
        try:
            from flask import g, has_request_context

            if not has_request_context():
                return result
            workspace = _request_workspace()
            if workspace is None:
                return result
            from sqlalchemy import func

            from superset import db as superset_db
            from superset.models.dashboard import Dashboard

            after_max = (
                superset_db.session.query(func.max(Dashboard.id)).scalar() or 0
            )
            link_imported_dashboards(
                before_max,
                after_max,
                workspace,
                getattr(g, "user", None),
            )
        except Exception:  # noqa: BLE001 - never break the host import
            traceback.print_exc()
        return result

    return wrapped


def install_import_linking(app) -> bool:
    """Wrap the host's dashboard import command so imported dashboards are
    linked into the active workspace (idempotent)."""
    global _IMPORT_LINK_INSTALLED
    if _IMPORT_LINK_INSTALLED:
        return True
    try:
        from superset.commands.dashboard.importers.dispatcher import (
            ImportDashboardsCommand,
        )

        ImportDashboardsCommand.run = _import_link_wrapped(
            ImportDashboardsCommand.run
        )
    except Exception:  # noqa: BLE001 - host command may be unavailable
        traceback.print_exc()
        return False
    _IMPORT_LINK_INSTALLED = True
    return True


_LOGIN_PICKER_REDIRECT_INSTALLED = False


_LOGIN_SYNC_INSTALLED = False


def _wrap_auth_user_ldap(original):
    """Wrap FAB's ``auth_user_ldap``: after a successful LDAP auth, run the
    single-user membership sync. Never raises — auth semantics unchanged."""

    @functools.wraps(original)
    def wrapped(self, username, password, *, _original=original):
        user = _original(self, username, password)
        try:
            if user is not None:
                sync_user_on_login(
                    user.username, session=getattr(self, "session", None)
                )
        except Exception:  # noqa: BLE001 - never break login
            traceback.print_exc()
        return user

    return wrapped


def install_login_sync() -> bool:
    """Wrap ``SecurityManager.auth_user_ldap`` so successful LDAP logins
    trigger the workspace/team membership sync (idempotent, fail-soft)."""
    global _LOGIN_SYNC_INSTALLED
    if _LOGIN_SYNC_INSTALLED:
        return True
    try:
        import flask_appbuilder.security.manager as fab_manager

        manager_cls = (
            getattr(fab_manager, "SecurityManager", None)
            or fab_manager.BaseSecurityManager
        )
        original = manager_cls.auth_user_ldap
        manager_cls.auth_user_ldap = _wrap_auth_user_ldap(original)
    except Exception:  # noqa: BLE001 - host security manager may vary
        traceback.print_exc()
        return False
    _LOGIN_SYNC_INSTALLED = True
    return True


def _login_redirect_to_picker(response):
    """``after_request``: after login, land on the workspace selection page.

    The host's login views answer with a 302 whose ``Location`` is the
    ``next`` target — ``/superset/welcome/`` by default. Rewriting that
    default landing to the console picker makes every login start at
    workspace selection, and clears any stale ``ws_current`` cookie left by
    a previous session on the same browser. Deep links (an explicit ``next``
    to another page) are preserved.
    """
    try:
        from urllib.parse import urlsplit

        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location", "")
        if not location:
            return response
        if urlsplit(location).path not in (
            "/superset/welcome/",
            "/superset/welcome",
        ):
            return response
        response.headers["Location"] = "/workspaces/?login=1"
        response.set_cookie("ws_current", "", expires=0, path="/")
    except Exception:  # noqa: BLE001 - never break the host response
        traceback.print_exc()
    return response


def install_login_picker_redirect(app) -> bool:
    """After-request hook: send post-login 302s to the console picker
    (idempotent)."""
    global _LOGIN_PICKER_REDIRECT_INSTALLED
    if _LOGIN_PICKER_REDIRECT_INSTALLED:
        return True
    try:
        app.after_request(_login_redirect_to_picker)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _LOGIN_PICKER_REDIRECT_INSTALLED = True
    return True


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

        before_funcs = app.before_request_funcs.setdefault(None, [])
        if resolver.before_request not in before_funcs:
            app.before_request(resolver.before_request)
        install_write_guard(app)
        install_auto_link(app)
        install_server_side_create_link(app)
        install_import_linking(app)
        install_login_picker_redirect(app)
        install_login_sync()
        install_read_scoping()
        install_sqllab_scoping()
        from enterprise.workspaces.rls import install_rls_scoping

        install_rls_scoping(app)
        from enterprise.workspaces.settings import install_settings_scoping

        install_settings_scoping(app)
    except Exception:  # noqa: BLE001 - never break host boot
        traceback.print_exc()
        return False
    _SCOPING_REGISTERED = True
    return True
