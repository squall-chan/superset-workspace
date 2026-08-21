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

"""Alembic environment for the Workspaces extension migrations.

Run via ``superset-ws migrate`` which passes the metadata database URL with
``-x db_url=``. Falls back to the ``SUPERSET_WS_DATABASE_URI`` environment
variable, then to ``SQLALCHEMY_DATABASE_URI``.

Only the ``ws_`` tables are managed here: they live in the Superset metadata
database but the core schema is owned by Superset's own Alembic chain, so
this chain targets its own version table
(``alembic_version_ws``) and never touches core tables.
"""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine

from enterprise.workspaces.models import Workspace  # noqa: F401  (register models)


def _database_uri() -> str:
    args = context.get_x_argument(as_dictionary=True)
    if args.get("db_url"):
        return args["db_url"]
    for var in ("SUPERSET_WS_DATABASE_URI", "SQLALCHEMY_DATABASE_URI"):
        value = os.environ.get(var)
        if value:
            return value
    raise RuntimeError(
        "No database URL configured: pass -x db_url= or set "
        "SUPERSET_WS_DATABASE_URI / SQLALCHEMY_DATABASE_URI"
    )


def run_migrations_offline() -> None:
    context.configure(
        url=_database_uri(),
        target_metadata=Workspace.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table="alembic_version_ws",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_uri())
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Workspace.metadata,
            version_table="alembic_version_ws",
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
