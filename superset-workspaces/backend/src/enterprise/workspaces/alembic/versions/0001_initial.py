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

"""Initial schema for the Workspaces extension.

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-02

Creates the five ``ws_`` tables. JSON columns use native JSONB on PostgreSQL
(production metadata DB) and generic JSON elsewhere (SQLite tests).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def _json() -> sa.types.TypeEngine:
    return postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "ws_teams",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(128), nullable=False, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_on", sa.DateTime(), nullable=False),
        sa.Column("changed_on", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "ws_workspaces",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(128), nullable=False, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("team_id", sa.Integer(), sa.ForeignKey("ws_teams.id"), nullable=True),
        sa.Column("settings", _json(), nullable=False),
        sa.Column("created_by_fk", sa.Integer(), nullable=True),
        sa.Column("updated_by_fk", sa.Integer(), nullable=True),
        sa.Column("created_on", sa.DateTime(), nullable=False),
        sa.Column("changed_on", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "ws_memberships",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.Integer(),
            sa.ForeignKey("ws_workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.Integer(), nullable=False
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_on", sa.DateTime(), nullable=False),
        sa.Column("changed_on", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "workspace_id", "user_id", name="uq_ws_membership_ws_user"
        ),
    )
    op.create_index("ix_ws_memberships_workspace_id", "ws_memberships", ["workspace_id"])
    op.create_index("ix_ws_memberships_user_id", "ws_memberships", ["user_id"])

    op.create_table(
        "ws_workspace_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.Integer(),
            sa.ForeignKey("ws_workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("asset_type", sa.String(32), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("created_on", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "workspace_id", "asset_type", "asset_id", name="uq_ws_asset_ws_type_id"
        ),
    )
    op.create_index("ix_ws_workspace_assets_workspace_id", "ws_workspace_assets", ["workspace_id"])
    op.create_index("ix_ws_assets_type_id", "ws_workspace_assets", ["asset_type", "asset_id"])

    op.create_table(
        "ws_audit_log",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("workspace_slug", sa.String(128), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("before", _json(), nullable=True),
        sa.Column("after", _json(), nullable=True),
        sa.Column("ip", sa.String(45), nullable=True),
    )
    op.create_index("ix_ws_audit_log_workspace_slug", "ws_audit_log", ["workspace_slug"])
    op.create_index("ix_ws_audit_log_ts", "ws_audit_log", ["ts"])


def downgrade() -> None:
    op.drop_table("ws_audit_log")
    op.drop_table("ws_workspace_assets")
    op.drop_table("ws_memberships")
    op.drop_table("ws_workspaces")
    op.drop_table("ws_teams")
