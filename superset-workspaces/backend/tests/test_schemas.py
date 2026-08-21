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

"""Schema validation tests for the workspaces API."""

from __future__ import annotations

import pytest
from marshmallow import ValidationError

from enterprise.workspaces.schemas import (
    WorkspaceCreateSchema,
    WorkspaceUpdateSchema,
)


def test_create_schema_valid_payload():
    payload = WorkspaceCreateSchema().load(
        {"slug": "prod-finance", "title": "Finance Production"}
    )
    assert payload["slug"] == "prod-finance"
    assert payload["status"] == "active"
    assert payload.get("settings") is None


def test_create_schema_rejects_bad_slug():
    for bad in ("Prod", "-prod", "prod finance"):
        with pytest.raises(ValidationError):
            WorkspaceCreateSchema().load({"slug": bad, "title": "X"})


def test_create_schema_requires_slug_and_title():
    with pytest.raises(ValidationError):
        WorkspaceCreateSchema().load({"slug": "x"})
    with pytest.raises(ValidationError):
        WorkspaceCreateSchema().load({"title": "X"})


def test_create_schema_rejects_unknown_status():
    with pytest.raises(ValidationError):
        WorkspaceCreateSchema().load({"slug": "x", "title": "X", "status": "paused"})


def test_create_schema_accepts_settings():
    payload = WorkspaceCreateSchema().load(
        {"slug": "x", "title": "X", "settings": {"quotas": {"dashboards": 500}}}
    )
    assert payload["settings"]["quotas"]["dashboards"] == 500


def test_update_schema_partial():
    payload = WorkspaceUpdateSchema().load({"title": "New Title"})
    assert payload == {"title": "New Title"}
    payload = WorkspaceUpdateSchema().load({"status": "hibernated"})
    assert payload == {"status": "hibernated"}


def test_update_schema_rejects_invalid_status():
    with pytest.raises(ValidationError):
        WorkspaceUpdateSchema().load({"status": "archived"})


def test_update_schema_rejects_empty_update():
    assert WorkspaceUpdateSchema().load({}) == {}
