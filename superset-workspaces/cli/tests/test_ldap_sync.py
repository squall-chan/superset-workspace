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

"""Smoke tests for the ldap-sync CLI command (engine is stubbed)."""

from __future__ import annotations

from click.testing import CliRunner

from superset_ws.main import main

NO_DB_ENV = {"SUPERSET_WS_DATABASE_URI": "", "SUPERSET_WS_URL": ""}


def test_ldap_sync_requires_db_url():
    result = CliRunner().invoke(
        main, ["ldap-sync", "--ldap-server", "ldap://localhost:389"], env=NO_DB_ENV
    )
    assert result.exit_code == 1
    assert "No database URL configured" in result.output


def test_ldap_sync_dry_run_prints_report_without_writes(monkeypatch, tmp_path):
    import superset_ws.main as main_mod

    captured = {}

    def fake_run(*, session, dry_run, settings):
        captured["dry_run"] = dry_run
        captured["server"] = settings.server
        captured["search_base"] = settings.search_base
        captured["bind_user"] = settings.bind_user
        captured["bind_password"] = settings.bind_password
        captured["username_format"] = settings.username_format
        return {
            "users_seen": 2,
            "created": 1,
            "updated": 1,
            "revoked": 0,
            "deactivated": 0,
            "user_missing": 0,
            "errors": [],
        }

    monkeypatch.setattr(main_mod, "run_ldap_sync", fake_run)
    db_url = f"sqlite:///{tmp_path / 'ldap.db'}"
    result = CliRunner().invoke(
        main,
        [
            "ldap-sync",
            "--db-url", db_url,
            "--ldap-server", "ldap://localhost:389",
            "--ldap-search-base", "ou=people,dc=corp,dc=com",
            "--ldap-bind-user", "cn=admin,dc=corp,dc=com",
            "--ldap-bind-password", "secret",
            "--ldap-username-format", "uid=%s,ou=people,dc=corp,dc=com",
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured["dry_run"] is True
    assert captured["server"] == "ldap://localhost:389"
    assert captured["search_base"] == "ou=people,dc=corp,dc=com"
    assert captured["bind_user"] == "cn=admin,dc=corp,dc=com"
    assert captured["bind_password"] == "secret"
    assert captured["username_format"] == "uid=%s,ou=people,dc=corp,dc=com"
    assert "users seen: 2" in result.output
    assert "created: 1" in result.output
    assert "dry run - no changes applied" in result.output


def test_ldap_sync_apply_runs_with_writes(monkeypatch, tmp_path):
    import superset_ws.main as main_mod

    captured = {}

    def fake_run(*, session, dry_run, settings):
        captured["dry_run"] = dry_run
        return {
            "users_seen": 1,
            "created": 0,
            "updated": 0,
            "revoked": 0,
            "deactivated": 0,
            "user_missing": 0,
            "errors": [],
        }

    monkeypatch.setattr(main_mod, "run_ldap_sync", fake_run)
    db_url = f"sqlite:///{tmp_path / 'ldap.db'}"
    result = CliRunner().invoke(
        main,
        ["ldap-sync", "--db-url", db_url, "--ldap-server", "ldap://x", "--apply"],
    )
    assert result.exit_code == 0, result.output
    assert captured["dry_run"] is False
    assert "ldap sync complete" in result.output


def test_ldap_sync_without_server_fails_cleanly(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'ldap.db'}"
    result = CliRunner().invoke(main, ["ldap-sync", "--db-url", db_url])
    assert result.exit_code == 1
    assert "LDAP configuration" in result.output


def test_ldap_sync_surfaces_db_errors(monkeypatch, tmp_path):
    import superset_ws.main as main_mod

    def boom(*, session, dry_run, settings):
        raise RuntimeError("table missing")

    monkeypatch.setattr(main_mod, "run_ldap_sync", boom)
    db_url = f"sqlite:///{tmp_path / 'ldap.db'}"
    result = CliRunner().invoke(
        main,
        ["ldap-sync", "--db-url", db_url, "--ldap-server", "ldap://x", "--apply"],
    )
    assert result.exit_code == 1
    assert "LDAP sync failed: table missing" in result.output
    assert "Traceback" not in result.output
