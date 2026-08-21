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

"""
Test bootstrap for the Workspaces extension.

Two important mechanics:

1. The host normally replaces ``superset_core.rest_api.decorators.api`` at
   startup with a working implementation. Outside the host it raises
   ``NotImplementedError`` at class definition time, so we install a stub
   decorator *before* any extension module is imported.
2. Extension models live on FAB's declarative base
   (``flask_appbuilder.models.sqla.Base``); we create the ``ws_`` tables on a
   shared in-memory SQLite engine (StaticPool) and point the DAO session
   factory at it.
"""

from __future__ import annotations

import os
import sys

import pytest

# ---------------------------------------------------------------------------
# 1. Stub the @api decorator before importing any extension API module
# ---------------------------------------------------------------------------

_ORIGINAL_API = None


def _install_fake_api() -> None:
    global _ORIGINAL_API
    import superset_core.rest_api.decorators as decorators

    _ORIGINAL_API = decorators.api

    def fake_api(id, name, description=None, resource_name=None):
        def _wrap(cls):
            cls._extension_api_meta = {
                "id": id,
                "name": name,
                "description": description,
                "resource_name": resource_name,
            }
            return cls

        return _wrap

    decorators.api = fake_api


_install_fake_api()


@pytest.fixture(scope="session", autouse=True)
def _restore_api_decorator():
    """Restore the original decorator after all tests (safety net)."""
    yield
    if _ORIGINAL_API is not None:
        import superset_core.rest_api.decorators as decorators

        decorators.api = _ORIGINAL_API


@pytest.fixture(scope="session", autouse=True)
def _workspaces_bundle_env():
    """Point ``WORKSPACES_BUNDLE`` at the repo's ``.supx`` bundle.

    The console asset routes read ``console.js``/``console.css`` from the
    bundle zip when the host's extension loader is not present (test env).
    """
    from pathlib import Path

    bundle = (
        Path(__file__).resolve().parents[2]
        / "dev"
        / "extensions"
        / "workspaces-0.1.0.supx"
    )
    os.environ["WORKSPACES_BUNDLE"] = str(bundle)
    yield
    os.environ.pop("WORKSPACES_BUNDLE", None)


@pytest.fixture(autouse=True)
def _clear_module_ttl_caches():
    """Keep the process-wide TTL caches from leaking between tests.

    ``scoping._role_cache`` keys on numeric ``(workspace_id, user_id)`` and
    ``context.resolver`` keys on slugs — both repeat in every test's fresh
    SQLite DB, so a stale entry from another test/module would mask real
    memberships (e.g. an empty cached role turning a fresh membership into
    a 403).
    """
    from enterprise.workspaces.context import resolver
    from enterprise.workspaces.scoping import _role_cache

    _role_cache.clear()
    if resolver._cache is not None:
        resolver._cache.clear()
    yield
    _role_cache.clear()
    if resolver._cache is not None:
        resolver._cache.clear()


# ---------------------------------------------------------------------------
# 2. In-memory database + DAO session plumbing
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def engine():
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from flask_appbuilder.models.sqla import Base as FABBase

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # SQLite ignores FK cascades unless the pragma is on per connection.
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # Create the extension tables (and FAB security tables, if any are
    # registered on the same base) from FAB's own metadata.
    FABBase.metadata.create_all(engine)
    return engine


@pytest.fixture()
def session(engine):
    from sqlalchemy.orm import sessionmaker

    from enterprise.workspaces import daos
    from enterprise.workspaces.models import (
        AuditLog,
        LdapGroupMap,
        Membership,
        Team,
        TeamMembership,
        Workspace,
        WorkspaceAsset,
    )

    factory = sessionmaker(bind=engine)
    s = factory()
    daos.set_session_factory(lambda: s)
    yield s
    daos.set_session_factory(None)
    s.rollback()
    s.close()
    # Fresh slate for the next test.
    with factory() as cleanup:
        cleanup.query(AuditLog).delete()
        cleanup.query(WorkspaceAsset).delete()
        cleanup.query(Membership).delete()
        cleanup.query(LdapGroupMap).delete()
        cleanup.query(TeamMembership).delete()
        cleanup.query(Workspace).delete()
        cleanup.query(Team).delete()
        cleanup.commit()
