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

"""Workspace-scoped Settings items (spec 2026-08-05).

CSS Templates, Themes and Annotation Layers behave like the asset types: an
object belongs to a workspace when it is linked in ``ws_workspace_assets``
(asset types ``css_template``/``theme``/``annotation_layer``). The three host
REST APIs have no access-filter classes, so scoping wraps their *routed view
functions* (FAB binds methods at registration — see ``rls.py``). The existing
write guard and auto-link cover them through ``_HOST_WRITE_RESOURCES``.

The ``AnnotationRestApi`` sub-resource (``/annotation_layer/<pk>/annotation/``)
is keyed by the *layer* id: every annotation call requires the layer itself to
be workspace-linked.

Picker mode: only callers with host access (FAB ``Admin`` or a non-derived
role holding the model permission) pass; derived-only callers are denied —
their menu items are hidden there anyway (``nav.py``).
"""

from __future__ import annotations

import functools
import json
import traceback
from typing import Any

from enterprise.workspaces.scoping import (
    is_admin_user,
    linked_asset_ids,
    resolve_context,
)
from enterprise.workspaces.security import is_derived_role

#: Endpoint prefix -> (asset type, model permission, parent-keyed?).
SETTINGS_ENDPOINTS: dict[str, tuple[str, str, bool]] = {
    "CssTemplateRestApi.": ("css_template", "CssTemplate", False),
    "ThemeRestApi.": ("theme", "Theme", False),
    "AnnotationLayerRestApi.": ("annotation_layer", "Annotation", False),
    "AnnotationRestApi.": ("annotation_layer", "Annotation", True),
}

#: Resources whose writes are enforced by the settings view wrappers instead
#: of the generic write guard (which would otherwise block host admins in
#: picker mode and make the bulk-delete wrappers unreachable).
SETTINGS_WRITE_RESOURCES: tuple[str, ...] = (
    "css_template",
    "theme",
    "annotation_layer",
)


def has_host_permission(user: Any, action: str, view_menu: str) -> bool:
    """True when a *non-derived* role of ``user`` grants (action, view_menu).

    The FAB ``Admin`` role is implicit (no permission rows exist).
    """
    if is_admin_user(user):
        return True
    for role in getattr(user, "roles", None) or []:
        if is_derived_role(getattr(role, "name", "") or ""):
            continue
        for pv in getattr(role, "permissions", None) or []:
            perm = getattr(pv, "permission", None)
            vm = getattr(pv, "view_menu", None)
            if (
                getattr(perm, "name", None) == action
                and getattr(vm, "name", None) == view_menu
            ):
                return True
    return False


def decide_settings_access(
    ctx: dict, user: Any, *, write: bool, perm: str
) -> tuple[bool, str | None]:
    """(allowed, message) for a Settings API call in the current context.

    workspace mode: members may read; only editor/admin may write.
    picker mode:    only callers with host access (FAB Admin or a non-derived
                    role holding the model permission).
    """
    if ctx["mode"] == "workspace":
        if ctx["role"] is None:
            return False, "Workspace membership required"
        if write and ctx["role"] == "viewer":
            return False, "Editor role required in the active workspace"
        return True, None
    action = "can_write" if write else "can_read"
    if has_host_permission(user, action, perm):
        return True, None
    return False, "Enter a workspace to manage settings"


def _current_user():
    from flask import g

    return getattr(g, "user", None)


def _deny(message: str, status: int = 403):
    from flask import jsonify

    return jsonify({"message": message}), status


def _is_linked(pk: Any, workspace, asset_type: str) -> bool:
    if pk is None:
        return False
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        return False
    return pk in linked_asset_ids(workspace.id, asset_type)


def _wrap_settings_get_list(asset_type: str, perm: str, parent_keyed: bool):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            ctx = resolve_context()
            allowed, message = decide_settings_access(
                ctx, _current_user(), write=False, perm=perm
            )
            if not allowed:
                return _deny(message)
            if ctx["mode"] != "workspace":
                return original(*args, **kwargs)
            if parent_keyed:
                if not _is_linked(kwargs.get("pk"), ctx["workspace"], asset_type):
                    return _deny("Annotation layer not found", 404)
                return original(*args, **kwargs)
            resp = original(*args, **kwargs)
            if resp.status_code == 200:
                payload = resp.get_json()
                if isinstance(payload, dict):
                    linked = linked_asset_ids(ctx["workspace"].id, asset_type)
                    result = payload.get("result") or []
                    owned = [item for item in result if item.get("id") in linked]
                    payload = dict(payload)
                    payload["result"] = owned
                    payload["count"] = len(owned)
                    resp.set_data(json.dumps(payload))
            return resp

        return wrapped

    return factory


def _wrap_settings_get(asset_type: str, perm: str):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            ctx = resolve_context()
            allowed, message = decide_settings_access(
                ctx, _current_user(), write=False, perm=perm
            )
            if not allowed:
                return _deny(message)
            if ctx["mode"] == "workspace" and not _is_linked(
                kwargs.get("pk"), ctx["workspace"], asset_type
            ):
                return _deny("Not found in the active workspace", 404)
            return original(*args, **kwargs)

        return wrapped

    return factory


def _wrap_settings_post(asset_type: str, perm: str, parent_keyed: bool):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            ctx = resolve_context()
            allowed, message = decide_settings_access(
                ctx, _current_user(), write=True, perm=perm
            )
            if not allowed:
                return _deny(message)
            if ctx["mode"] == "workspace" and parent_keyed:
                if not _is_linked(kwargs.get("pk"), ctx["workspace"], asset_type):
                    return _deny("Annotation layer not found", 404)
            return original(*args, **kwargs)

        return wrapped

    return factory


def _wrap_settings_put_delete(asset_type: str, perm: str):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            ctx = resolve_context()
            allowed, message = decide_settings_access(
                ctx, _current_user(), write=True, perm=perm
            )
            if not allowed:
                return _deny(message)
            if ctx["mode"] == "workspace" and not _is_linked(
                kwargs.get("pk"), ctx["workspace"], asset_type
            ):
                return _deny("Not found in the active workspace", 404)
            return original(*args, **kwargs)

        return wrapped

    return factory


def _wrap_settings_bulk_delete(asset_type: str, perm: str):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            ctx = resolve_context()
            allowed, message = decide_settings_access(
                ctx, _current_user(), write=True, perm=perm
            )
            if not allowed:
                return _deny(message)
            if ctx["mode"] == "workspace":
                linked = linked_asset_ids(ctx["workspace"].id, asset_type)
                for rid in kwargs.get("rison") or []:
                    try:
                        rid = int(rid)
                    except (TypeError, ValueError):
                        return _deny(f"Item {rid} is not part of the workspace")
                    if rid not in linked:
                        return _deny(f"Item {rid} is not part of the workspace")
            return original(*args, **kwargs)

        return wrapped

    return factory


def _wrap_settings_info(perm: str):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            ctx = resolve_context()
            allowed, message = decide_settings_access(
                ctx, _current_user(), write=False, perm=perm
            )
            if not allowed:
                return _deny(message)
            return original(*args, **kwargs)

        return wrapped

    return factory


#: Theme routes that mutate or read INSTANCE-level state (the active-theme
#: flag, import/export). Workspace roles must never reach them — only FAB
#: Admin or a non-derived role holding can_write on "Theme".
HOST_ONLY_THEME_METHODS: tuple[str, ...] = (
    "set_system_dark",
    "set_system_default",
    "unset_system_dark",
    "unset_system_default",
    "export",
    "import_",
)


def _wrap_settings_host_only(perm: str):
    def factory(original):
        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            from flask import has_request_context

            if not has_request_context():
                return original(*args, **kwargs)
            user = _current_user()
            if not has_host_permission(user, "can_write", perm):
                return _deny("Host admin access required for this operation")
            return original(*args, **kwargs)

        return wrapped

    return factory


def _method_wrappers(method: str, asset_type: str, perm: str, parent_keyed: bool):
    if asset_type == "theme" and method in HOST_ONLY_THEME_METHODS:
        return _wrap_settings_host_only(perm)
    if method == "get_list":
        return _wrap_settings_get_list(asset_type, perm, parent_keyed)
    if method == "get":
        return _wrap_settings_get(asset_type, perm)
    if method == "post":
        return _wrap_settings_post(asset_type, perm, parent_keyed)
    if method in ("put", "delete"):
        return _wrap_settings_put_delete(asset_type, perm)
    if method == "bulk_delete":
        return _wrap_settings_bulk_delete(asset_type, perm)
    if method == "info":
        return _wrap_settings_info(perm)
    return None


_SETTINGS_SCOPING_INSTALLED = False


def install_settings_scoping(app=None) -> bool:
    """Wrap the routed view functions of the Settings APIs (idempotent,
    fail-soft per endpoint). FAB binds methods at registration, so the
    ``app.view_functions`` entries are what dispatch (see ``rls.py``).
    """
    global _SETTINGS_SCOPING_INSTALLED
    if _SETTINGS_SCOPING_INSTALLED:
        return True
    if app is None:
        try:
            from flask import current_app

            app = current_app._get_current_object()
        except Exception:  # noqa: BLE001 - no app context (unit tests)
            app = None
    if app is None:
        return False
    ok = True
    for endpoint in list(app.view_functions):
        prefix = next(
            (p for p in SETTINGS_ENDPOINTS if endpoint.startswith(p)), None
        )
        if prefix is None:
            continue
        asset_type, perm, parent_keyed = SETTINGS_ENDPOINTS[prefix]
        method = endpoint.rsplit(".", 1)[-1]
        factory = _method_wrappers(method, asset_type, perm, parent_keyed)
        if factory is None:
            continue
        try:
            app.view_functions[endpoint] = factory(app.view_functions[endpoint])
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"[workspaces] settings-scoping: cannot wrap {endpoint}: {exc}")
            traceback.print_exc()
    _SETTINGS_SCOPING_INSTALLED = True
    return ok


__all__ = [
    "SETTINGS_ENDPOINTS",
    "SETTINGS_WRITE_RESOURCES",
    "decide_settings_access",
    "has_host_permission",
    "install_settings_scoping",
]
