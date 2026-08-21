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
Backend entrypoint for the Workspaces extension.

The host imports this module at startup; importing :class:`WorkspacesAPI`
triggers the ``@api`` decorator which registers the REST endpoints under
``/extensions/enterprise/workspaces/``.

Table bootstrap: the host's ``db.create_all()`` may run *before* this module
is imported, so the ``ws_*`` tables may not exist yet. Importing this module
therefore also creates any missing ``ws_*`` tables on the host metadata
database (idempotent, ``checkfirst``). Production upgrades should still use
the ``superset-ws migrate`` Alembic chain (``alembic_version_ws``).

:func:`register_context_hook` is idempotent middleware wiring that the host
(or a ``superset_config.py`` app-hook) calls once with the Flask app to
resolve ``X-Workspace`` on every request. It is optional: requests without
the header simply run in picker mode. ``register_scoping()`` (auto-wired
below) registers the same resolver plus the enforcement layer; the external
function remains for backward compatibility.
"""

from __future__ import annotations

from flask import Flask

from enterprise.workspaces import models  # noqa: F401  (register tables)
from enterprise.workspaces.api.assets import WorkspaceAssetsAPI  # noqa: F401
from enterprise.workspaces.api.members import WorkspaceMembersAPI  # noqa: F401
from enterprise.workspaces.api.teams import TeamsAPI  # noqa: F401
from enterprise.workspaces.api.workspaces import WorkspacesAPI  # noqa: F401
from enterprise.workspaces.context import WorkspaceContextResolver, resolver
from enterprise.workspaces.console import register_console
from enterprise.workspaces.nav import install_nav_wrapper
from enterprise.workspaces.scoping import register_scoping

_ALREADY_REGISTERED = False


def _ensure_ws_tables() -> None:
    """Create missing ``ws_*`` tables on the host metadata database.

    Uses FAB's declarative base (the same metadata the host initializes) and
    the host-replaced ``superset_core.common.models.get_session``, so no
    direct import of Superset internals is needed. If the host has not
    replaced the session hook yet (should not happen — the host does so
    before loading extensions), table creation is skipped.
    """
    from flask_appbuilder.models.sqla import Base as FABBase

    from enterprise.workspaces.daos import get_session

    tables = [
        table
        for name, table in FABBase.metadata.tables.items()
        if name.startswith("ws_")
    ]
    if not tables:
        return
    try:
        session = get_session()
        FABBase.metadata.create_all(bind=session.get_bind(), tables=tables)
    except NotImplementedError:
        return


_ensure_ws_tables()
register_scoping()
install_nav_wrapper()
register_console()


def register_context_hook(app: Flask, custom_resolver: WorkspaceContextResolver | None = None) -> None:
    """Install the ``X-Workspace`` resolver as a before-request hook.

    Safe to call multiple times (idempotent per process).
    """
    global _ALREADY_REGISTERED
    if _ALREADY_REGISTERED:
        return
    active_resolver = custom_resolver if custom_resolver is not None else resolver
    app.before_request(active_resolver.before_request)
    _ALREADY_REGISTERED = True


__all__ = ["WorkspacesAPI", "register_context_hook", "resolver"]
