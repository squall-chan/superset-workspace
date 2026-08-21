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

"""Tests for the navigation wrapper (Phase 2 rules).

Picker mode shows no host categories and no "Workspaces" item; workspace
mode shows the original categories with SQL Lab gated by the membership role
(Admin counts as ``admin`` without a membership row).
"""

from __future__ import annotations

from enterprise.workspaces.nav import HOST_CATEGORIES, install_nav_wrapper


MENU = [
    {"name": "Workspaces", "childs": [], "url": "/workspaces/"},
    {"name": "Dashboards", "childs": [], "url": "/superset/dashboard/"},
    {"name": "Charts", "childs": [], "url": "/explore/"},
    {"name": "Datasets", "childs": [], "url": "/tablemodelview/list/"},
    {"name": "SQL Lab", "childs": [], "url": "/superset/sqllab/"},
    {"name": "Data", "childs": [], "url": "/databaseview/list/"},
    {"name": "Manage", "childs": [], "url": "/users/list/"},
    {"name": "Security", "childs": [], "url": "/roles/"},
]

HOST_NAMES = ("Dashboards", "Charts", "Datasets", "SQL Lab")


def _wrap(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import nav as nav_module

    app = Flask(__name__)

    def fake_get_data(self, *args, **kwargs):
        return list(MENU)

    monkeypatch.setattr("flask_appbuilder.menu.Menu.get_data", fake_get_data)
    nav_module._NAV_WRAPPED = False
    assert install_nav_wrapper() is True

    import flask_appbuilder.menu as menu_module

    return app, menu_module.Menu.get_data


def _fake_user(role_name: str | None):
    class Role:
        name = role_name

    class User:
        is_authenticated = True
        id = 7
        roles = [Role()] if role_name else []

    return User()


def test_host_categories_constant():
    assert HOST_CATEGORIES == ("Dashboards", "Charts", "Datasets", "SQL Lab")


def test_wrapper_hides_all_in_picker_mode(monkeypatch):
    app, wrapped = _wrap(monkeypatch)
    with app.test_request_context("/", headers={"Cookie": "ws_current="}):
        from flask import g

        g.user = _fake_user("Gamma")
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert "Workspaces" not in names
    assert "Dashboards" not in names
    assert "SQL Lab" not in names
    assert "Manage" not in names
    assert "Data" not in names
    assert "Security" not in names


def test_wrapper_picker_keeps_settings_for_host_admin(monkeypatch):
    from enterprise.workspaces import nav as nav_module

    app, wrapped = _wrap(monkeypatch)
    with app.test_request_context("/", headers={"Cookie": "ws_current="}):
        from flask import g

        g.user = _fake_user("Admin")
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert "Dashboards" not in names
    assert "Manage" in names


def test_wrapper_shows_all_for_editor(monkeypatch):
    from enterprise.workspaces import nav as nav_module

    app, wrapped = _wrap(monkeypatch)
    monkeypatch.setattr(
        "enterprise.workspaces.daos.WorkspaceDAO.get_by_slug",
        lambda slug: type("W", (), {"id": 1})(),
    )
    monkeypatch.setattr("enterprise.workspaces.scoping.membership_role", lambda ws_id, uid: "editor")

    with app.test_request_context("/", headers={"Cookie": "ws_current=acme"}):
        from flask import g

        g.user = _fake_user("Gamma")
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert names == [
        "Dashboards",
        "Charts",
        "Datasets",
        "SQL Lab",
        "Data",
        "Manage",
        "Security",
    ]


def test_wrapper_hides_sqllab_for_viewer(monkeypatch):
    from enterprise.workspaces import nav as nav_module

    app, wrapped = _wrap(monkeypatch)
    monkeypatch.setattr(
        "enterprise.workspaces.daos.WorkspaceDAO.get_by_slug",
        lambda slug: type("W", (), {"id": 1})(),
    )
    monkeypatch.setattr("enterprise.workspaces.scoping.membership_role", lambda ws_id, uid: "viewer")

    with app.test_request_context("/", headers={"Cookie": "ws_current=acme"}):
        from flask import g

        g.user = _fake_user("Gamma")
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert names == [
        "Dashboards",
        "Charts",
        "Datasets",
        "Data",
        "Manage",
        "Security",
    ]


def test_wrapper_superuser_shows_all_without_membership(monkeypatch):
    from enterprise.workspaces import nav as nav_module

    app, wrapped = _wrap(monkeypatch)
    monkeypatch.setattr(
        "enterprise.workspaces.daos.WorkspaceDAO.get_by_slug",
        lambda slug: type("W", (), {"id": 1})(),
    )
    monkeypatch.setattr("enterprise.workspaces.scoping.membership_role", lambda ws_id, uid: None)
    monkeypatch.setattr("enterprise.workspaces.scoping.is_admin_user", lambda user: True)

    with app.test_request_context("/", headers={"Cookie": "ws_current=acme"}):
        from flask import g

        g.user = _fake_user("Admin")
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert names == [
        "Dashboards",
        "Charts",
        "Datasets",
        "SQL Lab",
        "Data",
        "Manage",
        "Security",
    ]


def test_wrapper_non_member_shows_no_categories(monkeypatch):
    from enterprise.workspaces import nav as nav_module

    app, wrapped = _wrap(monkeypatch)
    monkeypatch.setattr(
        "enterprise.workspaces.daos.WorkspaceDAO.get_by_slug",
        lambda slug: type("W", (), {"id": 1})(),
    )
    monkeypatch.setattr("enterprise.workspaces.scoping.membership_role", lambda ws_id, uid: None)
    monkeypatch.setattr("enterprise.workspaces.scoping.is_admin_user", lambda user: False)

    with app.test_request_context("/", headers={"Cookie": "ws_current=acme"}):
        from flask import g

        g.user = _fake_user("Gamma")
        result = wrapped(None)
    names = [item["name"] for item in result]
    assert "Dashboards" not in names
    assert "SQL Lab" not in names
    assert "Manage" in names
