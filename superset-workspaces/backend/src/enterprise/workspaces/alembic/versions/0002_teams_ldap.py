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

"""Teams + LDAP schema for the Workspaces extension.

Revision ID: 0002_teams_ldap
Revises: 0001_initial
Create Date: 2026-08-06

Adds team memberships (``ws_team_memberships``) and the LDAP group mapping
table (``ws_ldap_group_map``), plus the ``source`` column on memberships and
team-level defaults on ``ws_teams``. The LDAP group map's
exactly-one-of/role-required invariants are enforced by the DAO layer, not
the database.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_teams_ldap"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ws_team_memberships",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "team_id",
            sa.Integer(),
            sa.ForeignKey("ws_teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("team_role", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("created_on", sa.DateTime(), nullable=False),
        sa.Column("changed_on", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "team_id", "user_id", name="uq_ws_team_membership_team_user"
        ),
    )
    op.create_index(
        "ix_ws_team_memberships_team_id", "ws_team_memberships", ["team_id"]
    )
    op.create_index(
        "ix_ws_team_memberships_user_id", "ws_team_memberships", ["user_id"]
    )

    op.create_table(
        "ws_ldap_group_map",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_dn", sa.String(512), nullable=False, unique=True),
        sa.Column("team_slug", sa.String(128), nullable=True),
        sa.Column("workspace_slug", sa.String(128), nullable=True),
        sa.Column("role", sa.String(16), nullable=True),
        sa.Column("created_on", sa.DateTime(), nullable=False),
    )

    op.add_column(
        "ws_memberships",
        sa.Column(
            "source", sa.String(16), nullable=False, server_default="manual"
        ),
    )

    op.add_column(
        "ws_teams",
        sa.Column("default_workspace_role", sa.String(16), nullable=True),
    )
    op.add_column(
        "ws_teams",
        sa.Column(
            "retire_policy", sa.String(16), nullable=False, server_default="detach"
        ),
    )


def downgrade() -> None:
    op.drop_column("ws_teams", "retire_policy")
    op.drop_column("ws_teams", "default_workspace_role")
    op.drop_column("ws_memberships", "source")
    op.drop_table("ws_ldap_group_map")
    op.drop_table("ws_team_memberships")
