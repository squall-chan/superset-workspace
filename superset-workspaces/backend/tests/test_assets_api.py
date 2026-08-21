"""Tests for the workspace assets API."""

from __future__ import annotations

from enterprise.workspaces.daos import (
    WorkspaceAssetDAO,
    WorkspaceDAO,
    set_session_factory,
)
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
    assert [(r.asset_type, r.asset_id) for r in rows] == [
        ("chart", 22),
        ("dashboard", 11),
    ]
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
    assert payload["is_global"] is False
    assert len(payload["workspaces"]) == 1
    entry = payload["workspaces"][0]
    assert entry["slug"] == "acme"
    assert entry["title"] == "Acme"
    assert entry["role"] == "admin"
    assert entry["status"] == "active"
    assert entry["created_on"]
    set_session_factory(None)
