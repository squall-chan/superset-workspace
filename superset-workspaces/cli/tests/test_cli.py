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

"""Smoke tests for the superset-ws CLI wiring (click groups/commands)."""

from __future__ import annotations

from click.testing import CliRunner

from superset_ws.main import main


def test_help_lists_groups():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "migrate" in result.output
    assert "workspaces" in result.output
    assert "members" in result.output


def test_workspaces_group_commands():
    result = CliRunner().invoke(main, ["workspaces", "--help"])
    assert result.exit_code == 0
    for cmd in ("list", "create", "get", "hibernate", "activate", "delete"):
        assert cmd in result.output


def test_members_group_commands():
    result = CliRunner().invoke(main, ["members", "--help"])
    assert result.exit_code == 0
    for cmd in ("list", "add", "role", "remove"):
        assert cmd in result.output


def test_members_add_rejects_unknown_role():
    result = CliRunner().invoke(
        main, ["members", "add", "demo", "alice", "--role", "superadmin"]
    )
    assert result.exit_code != 0
    assert "Invalid value" in result.output


def test_migrate_without_url_errors_cleanly():
    result = CliRunner().invoke(main, ["migrate"])
    assert result.exit_code == 1
    assert "No database URL configured" in result.output
