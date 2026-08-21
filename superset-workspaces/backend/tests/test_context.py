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

"""Tests for the X-Workspace context resolver (pure logic + Flask glue)."""

from __future__ import annotations

import pytest
from flask import Flask, g

from enterprise.workspaces.context import (
    G_ATTRIBUTE,
    TTLCache,
    WORKSPACE_HEADER,
    WorkspaceContextError,
    WorkspaceContextResolver,
    current_workspace,
)
from enterprise.workspaces.daos import WorkspaceDAO
from enterprise.workspaces.models import WorkspaceStatus


class NoopCache:
    """Cache that stores nothing, forcing DAO lookups."""

    def get(self, key):
        return None

    def set(self, key, value, ttl=None):
        pass

    def delete(self, key):
        pass


def _make_resolver(cache=None) -> WorkspaceContextResolver:
    return WorkspaceContextResolver(cache=cache if cache is not None else NoopCache())


def test_no_header_means_no_context(session):
    assert _make_resolver().resolve_from_slug(None) is None


def test_resolve_existing_workspace(session):
    WorkspaceDAO.create(slug="prod", title="Prod")
    ws = _make_resolver().resolve_from_slug("prod")
    assert ws.slug == "prod"
    assert ws.title == "Prod"


def test_unknown_slug_raises_404(session):
    with pytest.raises(WorkspaceContextError) as exc:
        _make_resolver().resolve_from_slug("missing")
    assert exc.value.status_code == 404


def test_invalid_slug_raises_400(session):
    for bad in ("Prod", "prod finance", "-prod", "prod-", "a" * 64, ""):
        with pytest.raises(WorkspaceContextError) as exc:
            _make_resolver().resolve_from_slug(bad)
        assert exc.value.status_code == 400, bad


def test_hibernated_workspace_raises_409(session):
    WorkspaceDAO.create(slug="cold", title="Cold", status=WorkspaceStatus.HIBERNATED)
    with pytest.raises(WorkspaceContextError) as exc:
        _make_resolver().resolve_from_slug("cold")
    assert exc.value.status_code == 409


def test_cache_hit_avoids_dao(session, monkeypatch):
    ws = WorkspaceDAO.create(slug="cached", title="Cached")

    calls = {"count": 0}
    original = WorkspaceDAO.get_by_slug

    def counting_get_by_slug(slug):
        calls["count"] += 1
        return original(slug)

    cache = TTLCache(default_ttl=60)
    resolver = _make_resolver(cache=cache)

    monkeypatch.setattr(WorkspaceDAO, "get_by_slug", staticmethod(counting_get_by_slug))

    assert resolver.resolve_from_slug("cached") is ws
    assert calls["count"] == 1
    # Second resolution is served from cache.
    assert resolver.resolve_from_slug("cached") is ws
    assert calls["count"] == 1


def test_cached_resolution_survives_session_expiry(session):
    """The cached row must not be a detached ORM instance: the host commits
    and expires its session after every request, and a subsequent request
    resolving the same slug must not hit DetachedInstanceError."""
    ws = WorkspaceDAO.create(slug="survivor", title="Survivor")
    cache = TTLCache(default_ttl=60)
    resolver = _make_resolver(cache=cache)

    assert resolver.resolve_from_slug("survivor") is ws
    ws_id = ws.id
    # Simulate the host's per-request session teardown after commit.
    session.expire_all()
    session.expunge(ws)

    again = resolver.resolve_from_slug("survivor")
    assert again is not None
    assert again.id == ws_id
    assert again.slug == "survivor"


def test_cache_invalidate(session):
    ws = WorkspaceDAO.create(slug="evict", title="Evict")
    cache = TTLCache(default_ttl=60)
    resolver = _make_resolver(cache=cache)
    assert resolver.resolve_from_slug("evict") is ws
    resolver.invalidate("evict")
    assert cache.get("ws:slug:evict") is None


def test_ttl_cache_expiry():
    cache = TTLCache(default_ttl=1)
    cache.set("k", "v")
    assert cache.get("k") == "v"
    cache.set("k2", "v2", ttl=-1)
    assert cache.get("k2") is None
    cache.delete("k")
    assert cache.get("k") is None


def test_before_request_flask_glue(session):
    WorkspaceDAO.create(slug="web", title="Web")
    app = Flask(__name__)
    app.before_request(_make_resolver().before_request)

    with app.test_request_context("/", headers={WORKSPACE_HEADER: "web"}):
        # test_request_context alone does not run hooks; preprocess does.
        app.preprocess_request()
        assert current_workspace() is not None
        assert current_workspace().slug == "web"
        assert g.workspace is current_workspace()

    # No header -> picker mode (no workspace context).
    with app.test_request_context("/"):
        app.preprocess_request()
        assert current_workspace() is None


def test_before_request_rejects_bad_header(session):
    app = Flask(__name__)
    app.before_request(_make_resolver().before_request)

    with app.test_request_context("/", headers={WORKSPACE_HEADER: "Bad Slug!"}):
        with pytest.raises(WorkspaceContextError) as exc:
            app.full_dispatch_request()
        assert exc.value.status_code == 400
