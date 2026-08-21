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

"""Manifest (teams.yaml) parsing + convergence tests."""

from __future__ import annotations

import pytest

from enterprise.workspaces.daos import (
    LdapGroupMapDAO,
    TeamDAO,
    WorkspaceDAO,
)
from enterprise.workspaces.manifest import (
    ManifestError,
    converge_teams,
    drift_report,
    parse_manifest,
)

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


def _write(tmp_path, text: str) -> str:
    path = tmp_path / "teams.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------------------
# parse_manifest
# ---------------------------------------------------------------------------


def test_parse_valid_manifest(tmp_path):
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    assert manifest["version"] == 2
    finance = manifest["teams"]["finance"]
    assert finance["title"] == "Finance"
    assert "role_groups" not in finance
    assert "default_workspace_role" not in finance
    assert finance["workspaces"] == ["finance-ops"]
    assert "workspaces" not in manifest["teams"]["hr"]
    assert manifest["superset_groups"][1] == {
        "group_dn": "cn=superset-editor,ou=WorkspaceAccess,dc=corp,dc=com",
        "role": "editor",
    }


def test_parse_requires_version(tmp_path):
    with pytest.raises(ManifestError, match="version"):
        parse_manifest(_write(tmp_path, "teams:\n  finance:\n    title: X\n"))


def test_parse_rejects_unsupported_version(tmp_path):
    with pytest.raises(ManifestError, match="version"):
        parse_manifest(_write(tmp_path, "version: 1\nteams: {}\n"))


def test_parse_missing_team_title(tmp_path):
    with pytest.raises(ManifestError, match=r"teams\.finance\.title"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nteams:\n  finance:\n    ldap_org_group: cn=x\n",
            )
        )


def test_parse_missing_ldap_org_group(tmp_path):
    with pytest.raises(ManifestError, match=r"teams\.finance\.ldap_org_group"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nteams:\n  finance:\n    title: Finance\n",
            )
        )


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


def test_parse_superset_group_unknown_key(tmp_path):
    with pytest.raises(ManifestError, match=r"superset_groups\[0\]\.team"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nsuperset_groups:\n"
                "  - group_dn: cn=superset-viewer,dc=corp,dc=com\n"
                "    role: viewer\n    team: eng\n",
            )
        )


def test_parse_workspaces_non_list(tmp_path):
    with pytest.raises(ManifestError, match=r"teams\.finance\.workspaces"):
        parse_manifest(
            _write(
                tmp_path,
                "version: 2\nteams:\n  finance:\n"
                "    title: Finance\n    ldap_org_group: cn=x\n"
                "    workspaces: not-a-list\n",
            )
        )


def test_parse_invalid_yaml_raises_manifest_error(tmp_path):
    with pytest.raises(ManifestError, match="invalid YAML"):
        parse_manifest(_write(tmp_path, "teams: [unclosed\n"))


# ---------------------------------------------------------------------------
# converge_teams
# ---------------------------------------------------------------------------


def test_converge_dry_run_returns_planned_records_no_writes(session, tmp_path):
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    records = converge_teams(manifest, session=session, dry_run=True)
    actions = [r["action"] for r in records]
    assert "created" in actions
    assert "workspace_created" in actions
    assert "mapping_upserted" in actions
    assert TeamDAO.list() == []
    assert WorkspaceDAO.list() == []
    assert LdapGroupMapDAO.list_all() == []


def test_converge_apply_creates_team_workspaces_and_mappings(session, tmp_path):
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    records = converge_teams(manifest, session=session, dry_run=False)

    team = TeamDAO.get_by_slug("finance")
    assert team is not None
    assert team.title == "Finance"
    assert team.description == "Finance department"
    assert team.default_workspace_role is None

    hr = TeamDAO.get_by_slug("hr")
    assert hr is not None and hr.description is None

    ws = WorkspaceDAO.get_by_slug("finance-ops")
    assert ws is not None
    assert ws.team_id == team.id

    org = LdapGroupMapDAO.get("cn=Finance,ou=Departments,dc=corp,dc=com")
    assert org is not None and org.team_slug == "finance" and org.role is None
    viewer = LdapGroupMapDAO.get("cn=superset-viewer,ou=WorkspaceAccess,dc=corp,dc=com")
    assert viewer is not None
    assert viewer.team_slug is None and viewer.workspace_slug is None
    assert viewer.role == "viewer"
    admin = LdapGroupMapDAO.get("cn=superset-ws-admin,ou=WorkspaceAccess,dc=corp,dc=com")
    assert admin is not None and admin.role == "admin"
    assert admin.team_slug is None and admin.workspace_slug is None

    actions = [r["action"] for r in records]
    assert "created" in actions
    assert "workspace_created" in actions
    assert "mapping_upserted" in actions


def test_converge_second_run_is_idempotent(session, tmp_path):
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    converge_teams(manifest, session=session, dry_run=False)
    records = converge_teams(manifest, session=session, dry_run=False)
    actions = [r["action"] for r in records]
    assert "created" not in actions
    assert "updated" not in actions
    assert "workspace_created" not in actions


def test_converge_updates_changed_team_config(session, tmp_path):
    TeamDAO.create(slug="finance", title="Old Name")
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    records = converge_teams(manifest, session=session, dry_run=False)
    assert any(r["action"] == "updated" for r in records)
    team = TeamDAO.get_by_slug("finance")
    assert team.title == "Finance"
    assert WorkspaceDAO.get_by_slug("finance-ops") is not None


def test_converge_retire_detach_detaches_workspaces_and_deletes_team(session, tmp_path):
    team = TeamDAO.create(slug="legacy", title="Legacy")
    WorkspaceDAO.create(slug="legacy-ops", title="Legacy Ops", team_id=team.id)
    manifest = parse_manifest(
        _write(tmp_path, "version: 2\nsuperset_groups: []\nteams: {}\n")
    )
    records = converge_teams(manifest, session=session, dry_run=False)
    assert any(r["action"] == "retired" for r in records)
    assert TeamDAO.get_by_slug("legacy") is None
    ws = WorkspaceDAO.get_by_slug("legacy-ops")
    assert ws is not None and ws.team_id is None


def test_converge_retire_delete_requires_confirm(session, tmp_path):
    TeamDAO.create(slug="legacy", title="Legacy", retire_policy="delete")
    manifest = parse_manifest(
        _write(tmp_path, "version: 2\nsuperset_groups: []\nteams: {}\n")
    )
    records = converge_teams(manifest, session=session, dry_run=False, confirm=False)
    retired = [r for r in records if r["action"] == "retired"]
    assert len(retired) == 1
    assert retired[0].get("confirm_required") is True
    assert TeamDAO.get_by_slug("legacy") is not None


def test_converge_retire_delete_applied_with_confirm(session, tmp_path):
    TeamDAO.create(slug="legacy", title="Legacy", retire_policy="delete")
    manifest = parse_manifest(
        _write(tmp_path, "version: 2\nsuperset_groups: []\nteams: {}\n")
    )
    records = converge_teams(manifest, session=session, dry_run=False, confirm=True)
    assert any(r["action"] == "retired" for r in records)
    assert TeamDAO.get_by_slug("legacy") is None


def test_converge_deletes_mappings_absent_from_manifest(session, tmp_path):
    LdapGroupMapDAO.upsert("cn=stale,dc=corp,dc=com", team_slug="ghost")
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    records = converge_teams(manifest, session=session, dry_run=False)
    assert any(r["action"] == "mapping_deleted" for r in records)
    assert LdapGroupMapDAO.get("cn=stale,dc=corp,dc=com") is None


# ---------------------------------------------------------------------------
# converge_teams: audit trail + omitted-field clearing
# ---------------------------------------------------------------------------


def _audit_actions(session) -> list[str]:
    from enterprise.workspaces.models import AuditLog

    return [
        row.action
        for row in session.query(AuditLog).order_by(AuditLog.id).all()
    ]


def test_converge_dry_run_writes_no_audit(session, tmp_path):
    from enterprise.workspaces.models import AuditLog

    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    converge_teams(manifest, session=session, dry_run=True)
    assert session.query(AuditLog).count() == 0


def test_converge_apply_writes_audit_trail(session, tmp_path):
    from enterprise.workspaces.models import AuditLog

    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    converge_teams(manifest, session=session, dry_run=False)

    rows = session.query(AuditLog).order_by(AuditLog.id).all()
    actions = {row.action for row in rows}
    assert {
        "team.created",
        "workspace_created",
        "mapping_upserted",
    } <= actions
    for row in rows:
        assert row.entity_type in ("team", "workspace", "ldap_group_map")
        assert row.entity_id is not None
    created = [r for r in rows if r.action == "team.created"]
    assert created[0].after["slug"] == "finance"
    assert created[0].after["title"] == "Finance"
    ws_created = [r for r in rows if r.action == "workspace_created"]
    assert ws_created[0].after["slug"] == "finance-ops"
    mapped = [r for r in rows if r.action == "mapping_upserted"]
    assert all(r.after["group_dn"] is not None for r in mapped)


def test_converge_audits_updates_retires_and_deletes(session, tmp_path):
    from enterprise.workspaces.models import AuditLog

    TeamDAO.create(slug="finance", title="Old Name")
    LdapGroupMapDAO.upsert("cn=stale,dc=corp,dc=com", team_slug="ghost")
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    converge_teams(manifest, session=session, dry_run=False)
    actions = _audit_actions(session)
    assert "team.updated" in actions
    assert "mapping_deleted" in actions
    updated = [
        r
        for r in session.query(AuditLog).all()
        if r.action == "team.updated"
    ]
    assert updated[0].before["title"] == "Old Name"
    assert updated[0].after["title"] == "Finance"

    converge_teams(
        parse_manifest(
            _write(tmp_path, "version: 2\nsuperset_groups: []\nteams: {}\n")
        ),
        session=session,
        dry_run=False,
    )
    actions = _audit_actions(session)
    assert "team.retired" in actions
    retired = [r for r in session.query(AuditLog).all() if r.action == "team.retired"]
    assert retired[0].before["slug"] == "finance"
    assert retired[0].entity_id is not None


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


# ---------------------------------------------------------------------------
# drift_report
# ---------------------------------------------------------------------------


def test_drift_report_lines(session, tmp_path):
    TeamDAO.create(slug="orphan-team", title="Orphan")
    WorkspaceDAO.create(slug="teamless", title="Teamless")
    LdapGroupMapDAO.upsert("cn=stale,dc=corp,dc=com", team_slug="orphan-team")
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    lines = drift_report(manifest, session=session)
    text = "\n".join(lines)
    assert "orphan-team" in text
    assert "teamless" in text
    assert "cn=stale" in text


def test_drift_report_empty_when_converged(session, tmp_path):
    manifest = parse_manifest(_write(tmp_path, VALID_MANIFEST))
    converge_teams(manifest, session=session, dry_run=False)
    assert drift_report(manifest, session=session) == []
