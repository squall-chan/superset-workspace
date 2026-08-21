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

"""Smoke tests for the DB-direct teams commands against a scratch SQLite DB."""

from __future__ import annotations

import pytest
from click.testing import CliRunner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from enterprise.workspaces.daos import TeamDAO, WorkspaceDAO, set_session_factory
from superset_ws.main import main

MANIFEST = """\
version: 1
teams:
  finance:
    title: Finance
    ldap_org_group: cn=Finance,ou=Departments,dc=corp,dc=com
    workspaces:
      - finance-ops
"""

NO_DB_ENV = {"SUPERSET_WS_DATABASE_URI": "", "SUPERSET_WS_URL": ""}


@pytest.fixture()
def db_url(tmp_path):
    url = f"sqlite:///{tmp_path / 'teams.db'}"
    from flask_appbuilder.models.sqla import Base as FABBase

    engine = create_engine(url)
    FABBase.metadata.create_all(engine)
    engine.dispose()
    return url


@pytest.fixture()
def manifest_file(tmp_path):
    path = tmp_path / "teams.yaml"
    path.write_text(MANIFEST, encoding="utf-8")
    return str(path)


def _query_session(db_url):
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(db_url)
    session = sessionmaker(bind=engine)()
    set_session_factory(lambda: session)
    return session, engine


def test_teams_help_lists_apply_and_bootstrap():
    result = CliRunner().invoke(main, ["teams", "--help"])
    assert result.exit_code == 0
    assert "apply" in result.output
    assert "bootstrap" in result.output


def test_groups_help_lists_check():
    result = CliRunner().invoke(main, ["groups", "--help"])
    assert result.exit_code == 0
    assert "check" in result.output


def test_teams_apply_requires_db_url(manifest_file):
    result = CliRunner().invoke(
        main, ["teams", "apply", "--file", manifest_file], env=NO_DB_ENV
    )
    assert result.exit_code == 1
    assert "No database URL configured" in result.output


def test_teams_apply_dry_run_prints_plans_and_writes_nothing(db_url, manifest_file):
    result = CliRunner().invoke(
        main,
        ["teams", "apply", "--file", manifest_file, "--db-url", db_url],
    )
    assert result.exit_code == 0, result.output
    assert "[created] team finance" in result.output
    assert "[workspace_created] workspace finance-ops" in result.output
    assert "[mapping_upserted]" in result.output
    assert "dry run - no changes applied" in result.output

    session, engine = _query_session(db_url)
    try:
        assert TeamDAO.get_by_slug("finance") is None
        assert WorkspaceDAO.get_by_slug("finance-ops") is None
    finally:
        set_session_factory(None)
        session.close()
        engine.dispose()


def test_teams_apply_creates_rows(db_url, manifest_file):
    result = CliRunner().invoke(
        main,
        ["teams", "apply", "--file", manifest_file, "--db-url", db_url, "--apply"],
    )
    assert result.exit_code == 0, result.output

    session, engine = _query_session(db_url)
    try:
        team = TeamDAO.get_by_slug("finance")
        assert team is not None and team.title == "Finance"
        ws = WorkspaceDAO.get_by_slug("finance-ops")
        assert ws is not None and ws.team_id == team.id
    finally:
        set_session_factory(None)
        session.close()
        engine.dispose()


def test_teams_apply_second_run_idempotent(db_url, manifest_file):
    for _ in range(2):
        result = CliRunner().invoke(
            main,
            ["teams", "apply", "--file", manifest_file, "--db-url", db_url, "--apply"],
        )
        assert result.exit_code == 0, result.output
    assert "[created]" not in result.output
    assert "no changes" in result.output


def test_teams_apply_surfaces_db_errors(monkeypatch, db_url, manifest_file):
    import superset_ws.main as main_mod

    def boom(manifest, *, session, dry_run, confirm):
        raise RuntimeError("disk full")

    monkeypatch.setattr(main_mod, "converge_teams", boom)
    result = CliRunner().invoke(
        main,
        ["teams", "apply", "--file", manifest_file, "--db-url", db_url, "--apply"],
    )
    assert result.exit_code == 1
    assert "Teams convergence failed: disk full" in result.output
    assert "Traceback" not in result.output


def test_groups_check_reports_no_drift(db_url, manifest_file):
    result = CliRunner().invoke(
        main, ["groups", "check", "--file", manifest_file, "--db-url", db_url]
    )
    assert result.exit_code == 0, result.output
    assert "no drift" in result.output


def test_groups_check_reports_drift(db_url, manifest_file):
    session, engine = _query_session(db_url)
    try:
        WorkspaceDAO.create(slug="teamless", title="Teamless")
    finally:
        set_session_factory(None)
        session.close()
        engine.dispose()

    result = CliRunner().invoke(
        main, ["groups", "check", "--file", manifest_file, "--db-url", db_url]
    )
    assert result.exit_code == 0, result.output
    assert "workspace teamless has no team" in result.output


def test_teams_bootstrap_attaches_teamless_workspaces(db_url, manifest_file):
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["teams", "apply", "--file", manifest_file, "--db-url", db_url, "--apply"],
    )
    assert result.exit_code == 0, result.output

    session, engine = _query_session(db_url)
    try:
        WorkspaceDAO.create(slug="newbie", title="Newbie")
    finally:
        set_session_factory(None)
        session.close()
        engine.dispose()

    result = runner.invoke(
        main, ["teams", "bootstrap", "--team", "finance", "--db-url", db_url]
    )
    assert result.exit_code == 0, result.output
    assert "Attached 1 workspace(s) to finance" in result.output

    session, engine = _query_session(db_url)
    try:
        ws = WorkspaceDAO.get_by_slug("newbie")
        assert ws is not None and ws.team_id is not None
    finally:
        set_session_factory(None)
        session.close()
        engine.dispose()


def test_teams_bootstrap_unknown_team_fails(db_url):
    result = CliRunner().invoke(
        main, ["teams", "bootstrap", "--team", "nope", "--db-url", db_url]
    )
    assert result.exit_code == 1
    assert "not found" in result.output
