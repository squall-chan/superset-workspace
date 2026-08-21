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

"""Server-side navigation wrapping (Phase 2).

The console at ``/workspaces/`` is the higher layer; the host navigation is
never given a "Workspaces" item.

* picker mode (no ``ws_current`` cookie): every host category
  (Dashboards/Charts/Datasets/SQL Lab) is hidden — the console is the only UI.
* workspace mode (cookie set): the original host categories are shown
  unchanged, with SQL Lab hidden for viewers and non-members. The role comes
  from the membership (FAB Admin counts as ``admin`` without a membership).

The page-level context lives in ``localStorage ws.current``; page loads do
not send the ``X-Workspace`` header, so the frontend mirrors the value into a
``ws_current`` cookie on every context switch.
"""

from __future__ import annotations

import traceback

HOST_CATEGORIES: tuple[str, ...] = ("Dashboards", "Charts", "Datasets", "SQL Lab")

#: Top-level Settings categories -> the view menu that gates them. Hidden in
#: picker mode for users whose access comes only from derived roles.
SETTINGS_CATEGORIES: dict[str, str] = {
    "Data": "Databases",
    "Manage": "CSS Templates",
    "Security": "Security",
}

_NAV_WRAPPED = False


def _drop_settings_for_derived_only(data: list, user) -> list:
    """Picker mode: hide the Settings categories unless the user has host
    menu access to them (FAB Admin is implicit)."""
    from enterprise.workspaces.settings import has_host_permission

    kept = []
    for item in data:
        if isinstance(item, dict) and item.get("name") in SETTINGS_CATEGORIES:
            if not has_host_permission(
                user, "menu_access", SETTINGS_CATEGORIES[item["name"]]
            ):
                continue
        kept.append(item)
    return kept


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
                from flask import g, has_request_context, request

                if not has_request_context():
                    return data

                def drop(names_to_hide: tuple[str, ...]) -> list:
                    return [
                        item
                        for item in data
                        if not (
                            isinstance(item, dict)
                            and item.get("name") in names_to_hide
                        )
                    ]

                slug = request.cookies.get("ws_current")
                if not slug:
                    # Picker: the console is the only layer. Hide every host
                    # category plus any stale "Workspaces" item, and the
                    # Settings categories for users whose access to them
                    # comes only from derived roles.
                    result = drop(HOST_CATEGORIES + ("Workspaces",))
                    return _drop_settings_for_derived_only(
                        result, getattr(g, "user", None)
                    )

                from enterprise.workspaces.daos import WorkspaceDAO
                from enterprise.workspaces.scoping import (
                    is_admin_user,
                    membership_role,
                )

                role = None
                user = getattr(g, "user", None)
                if user is not None and getattr(user, "is_authenticated", False):
                    uid = getattr(user, "id", None)
                    if uid is not None:
                        workspace = WorkspaceDAO.get_by_slug(slug)
                        if workspace is not None:
                            role = membership_role(workspace.id, uid)
                        if role is None and is_admin_user(user):
                            role = "admin"
                if role is None:
                    # Non-members never see asset tabs.
                    return drop(HOST_CATEGORIES + ("Workspaces",))
                if role == "viewer":
                    # Viewers get no SQL Lab.
                    return drop(("SQL Lab", "Workspaces"))
                return drop(("Workspaces",))
            except Exception:  # noqa: BLE001 - fail soft
                traceback.print_exc()
                return data

        Menu.get_data = wrapped
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False
    _NAV_WRAPPED = True
    return True


__all__ = [
    "HOST_CATEGORIES",
    "SETTINGS_CATEGORIES",
    "_drop_settings_for_derived_only",
    "install_nav_wrapper",
]
