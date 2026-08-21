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
Marshmallow schemas for the workspaces REST API.

Field names follow Superset core conventions (``snake_case`` on the wire)
and validation is strict: slugs must match ``SLUG_PATTERN`` and status/role
values are constrained to the allowed enum.
"""

from __future__ import annotations

from marshmallow import Schema, fields, validate

from enterprise.workspaces.models import (
    AssetType,
    MembershipRole,
    SLUG_PATTERN,
    TeamRole,
    WorkspaceStatus,
)

_SLUG_VALIDATOR = validate.Regexp(
    SLUG_PATTERN.pattern,
    error="Slug must be 1-63 chars of lowercase letters, digits and hyphens",
)
_STATUS_VALIDATOR = validate.OneOf(WorkspaceStatus.ALL)
_ROLE_VALIDATOR = validate.OneOf(MembershipRole.ALL)
_TEAM_ROLE_VALIDATOR = validate.OneOf(TeamRole.ALL)
_TEXT_LENGTH = validate.Length(max=255)


class WorkspaceCreateSchema(Schema):
    """Payload for ``POST /extensions/enterprise/workspaces/``."""

    slug = fields.String(required=True, validate=_SLUG_VALIDATOR)
    title = fields.String(required=True, validate=_TEXT_LENGTH)
    description = fields.String(allow_none=True)
    status = fields.String(load_default=WorkspaceStatus.ACTIVE, validate=_STATUS_VALIDATOR)
    settings = fields.Dict(allow_none=True)


class WorkspaceUpdateSchema(Schema):
    """Payload for ``PATCH /extensions/enterprise/workspaces/<slug>``.

    All fields optional and applied selectively — never a full replacement.
    """

    title = fields.String(allow_none=False, validate=_TEXT_LENGTH)
    description = fields.String(allow_none=True)
    status = fields.String(validate=_STATUS_VALIDATOR)
    settings = fields.Dict(allow_none=True)


class WorkspaceGetSchema(Schema):
    """Serialization of a :class:`Workspace` row."""

    id = fields.Integer(dump_only=True)
    slug = fields.String(dump_only=True)
    title = fields.String(dump_only=True)
    description = fields.String(dump_only=True)
    status = fields.String(dump_only=True)
    settings = fields.Dict(dump_only=True)
    created_on = fields.DateTime(dump_only=True)
    changed_on = fields.DateTime(dump_only=True)


class MembershipCreateSchema(Schema):
    """Payload for ``POST /extensions/enterprise/workspaces/members/``.

    The user is addressed by the host's ``ab_user.username``; the workspace by
    its slug. ``role`` defaults to ``viewer``.
    """

    username = fields.String(required=True, validate=_TEXT_LENGTH)
    workspace_slug = fields.String(required=True, validate=_SLUG_VALIDATOR)
    role = fields.String(
        load_default=MembershipRole.VIEWER, validate=_ROLE_VALIDATOR
    )


class MembershipUpdateSchema(Schema):
    """Payload for ``PATCH .../members/<id>`` — only ``role`` changes."""

    role = fields.String(required=True, validate=_ROLE_VALIDATOR)


class MembershipGetSchema(Schema):
    """Serialization of a :class:`Membership` row plus resolved user info."""

    id = fields.Integer(dump_only=True)
    workspace_slug = fields.String(dump_only=True)
    username = fields.String(dump_only=True)
    email = fields.String(dump_only=True)
    role = fields.String(dump_only=True)
    created_on = fields.DateTime(dump_only=True)
    changed_on = fields.DateTime(dump_only=True)


class AssetLinkSchema(Schema):
    """Payload for ``POST .../assets/link`` — the asset to share."""

    type = fields.String(required=True, validate=validate.OneOf(AssetType.ALL))
    id = fields.Integer(required=True, validate=validate.Range(min=1))


class TeamCreateSchema(Schema):
    """Payload for ``POST /extensions/enterprise/workspaces/teams``."""

    slug = fields.String(required=True, validate=_SLUG_VALIDATOR)
    title = fields.String(required=True, validate=_TEXT_LENGTH)
    description = fields.String(allow_none=True)


class TeamUpdateSchema(Schema):
    """Payload for ``PATCH .../teams/<slug>`` — all fields optional."""

    title = fields.String(allow_none=False, validate=_TEXT_LENGTH)
    description = fields.String(allow_none=True)
    default_workspace_role = fields.String(validate=_ROLE_VALIDATOR)


class TeamMemberCreateSchema(Schema):
    """Payload for ``POST .../teams/<slug>/members``.

    The user is addressed by the host's ``ab_user.username``. Providing
    ``default_workspace_role`` also updates the team's default.
    """

    username = fields.String(required=True, validate=_TEXT_LENGTH)
    team_role = fields.String(required=True, validate=_TEAM_ROLE_VALIDATOR)
    default_workspace_role = fields.String(validate=_ROLE_VALIDATOR)


class TeamWorkspaceCreateSchema(Schema):
    """Payload for ``POST .../teams/<slug>/workspaces``."""

    slug = fields.String(required=True, validate=_SLUG_VALIDATOR)
    title = fields.String(allow_none=True, validate=_TEXT_LENGTH)


__all__ = [
    "AssetLinkSchema",
    "MembershipCreateSchema",
    "MembershipGetSchema",
    "MembershipUpdateSchema",
    "TeamCreateSchema",
    "TeamMemberCreateSchema",
    "TeamUpdateSchema",
    "TeamWorkspaceCreateSchema",
    "WorkspaceCreateSchema",
    "WorkspaceGetSchema",
    "WorkspaceUpdateSchema",
]
