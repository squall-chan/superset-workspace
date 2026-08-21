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

"""Database migration runner for the extension's ``ws_`` tables.

Runs the Alembic chain shipped with the backend package against the Superset
metadata database. The chain manages its own version table
(``alembic_version_ws``) so it never interferes with Superset's own schema
migrations.
"""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config


def _script_location() -> Path:
    import enterprise.workspaces as package

    return Path(package.__file__).parent / "alembic"


def run_migrations(database_uri: str | None = None) -> None:
    """Upgrade the metadata database to the extension's latest schema."""
    if database_uri:
        os.environ["SUPERSET_WS_DATABASE_URI"] = database_uri
    script_location = _script_location()
    if not (script_location / "env.py").exists():
        raise FileNotFoundError(
            f"Alembic environment not found at {script_location}"
        )
    config = Config()
    config.set_main_option("script_location", str(script_location))
    config.set_main_option(
        "sqlalchemy.url", database_uri or os.environ.get("SUPERSET_WS_DATABASE_URI", "")
    )
    command.upgrade(config, "head")
