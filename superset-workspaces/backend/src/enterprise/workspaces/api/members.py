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

"""Workspace membership REST API (Phase 1)."""

from __future__ import annotations

from flask import Response, g, request
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api

from enterprise.workspaces.context import resolver
from enterprise.workspaces.daos import (
    AuditLogDAO,
    MembershipDAO,
    WorkspaceDAO,
)
from enterprise.workspaces.models import MembershipRole, WorkspaceStatus
from enterprise.workspaces.scoping import invalidate_role_cache, workspace_role
from enterprise.workspaces.schemas import (
    MembershipCreateSchema,
    MembershipGetSchema,
    MembershipUpdateSchema,
)
from enterprise.workspaces.security import (
    get_user_info,
    resolve_user_id,
    sync_user,
)


def _current_user_id() -> int | None:
    """Best-effort actor id from FAB's current user (None when anonymous)."""
    user = getattr(g, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "id", None)


def _serialize(membership: object) -> dict:
    info = get_user_info(membership.user_id) or {}
    return MembershipGetSchema().dump(
        {
            "id": membership.id,
            "workspace_slug": membership.workspace.slug,
            "username": info.get("username"),
            "email": info.get("email"),
            "role": membership.role,
            "created_on": membership.created_on,
            "changed_on": membership.changed_on,
        }
    )


@api(
    id="enterprise.workspaces.members",
    name="Workspace Members API",
    description="Membership and role assignment for workspaces",
)
class WorkspaceMembersAPI(RestApi):
    """
    Workspace membership CRUD.

    Every write reconciles the affected user's derived FAB roles
    (``[WS:<slug>]:<role>``) synchronously, so access follows membership
    immediately.
    """

    openapi_spec_tag = "Workspace Members"
    # The host mounts every API of an extension under
    # /extensions/<publisher>/<name> — the FAB harness mirrors that with the
    # resource_name. Routes below use a static "members" segment so they never
    # collide with the workspaces API's "" and "/<slug>" rules on the same base.
    resource_name = "workspaces"
    class_permission_name = "WorkspaceMembers"

    def _require_admin(self, workspace) -> tuple[bool, Response | None]:
        """True when the caller may administer ``workspace`` (membership
        admin, or FAB Admin superuser without a membership row)."""
        user = getattr(g, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return False, self.response(401, message="Authentication required")
        if workspace_role(workspace, user) != MembershipRole.ADMIN:
            return False, self.response(403, message="Admin role required")
        return True, None

    @expose("/members", methods=("GET",))
    @protect()
    @safe
    def get_list(self) -> Response:
        """List members of a workspace
        ---
        get:
          description: >-
            List memberships. ``workspace_slug`` is required; supports
            pagination via ``page``.
          parameters:
            - in: query
              name: workspace_slug
              schema: {type: string}
              required: true
            - in: query
              name: page
              schema: {type: integer, default: 1}
          responses:
            200:
              description: Membership list
            400:
              $ref: '#/components/responses/400'
            404:
              description: Unknown workspace slug
            401:
              $ref: '#/components/responses/401'
        """
        slug = request.args.get("workspace_slug")
        if not slug:
            return self.response_400(message="workspace_slug is required")
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        page = request.args.get("page", default=1, type=int)
        memberships = MembershipDAO.list_page(workspace.id, page=page)
        return self.response(200, result=[_serialize(m) for m in memberships])

    @expose("/members", methods=("POST",))
    @protect()
    @safe
    def post(self) -> Response:
        """Add (or update) a workspace member
        ---
        post:
          description: >-
            Idempotent: re-posting an existing (workspace, user) pair updates
            the role. Addresses users by host username. Role sync runs
            immediately.
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/MembershipCreate'}
          responses:
            201:
              description: Membership created/updated
            400:
              $ref: '#/components/responses/400'
            404:
              description: Unknown workspace slug or username
            409:
              description: Workspace is hibernated
            401:
              $ref: '#/components/responses/401'
        """
        try:
            payload = MembershipCreateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        workspace = WorkspaceDAO.get_by_slug(payload["workspace_slug"])
        if workspace is None:
            return self.response(
                404, message=f"Workspace not found: {payload['workspace_slug']}"
            )
        if workspace.status == WorkspaceStatus.HIBERNATED:
            return self.response(409, message=f"Workspace is hibernated: {workspace.slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        user_id = resolve_user_id(payload["username"])
        if user_id is None:
            return self.response(
                404, message=f"User not found: {payload['username']}"
            )
        membership, created = MembershipDAO.upsert(
            workspace.id, user_id, payload["role"]
        )
        invalidate_role_cache(workspace.id, user_id)
        sync_user(user_id)
        if created:
            AuditLogDAO.record(
                "member.add",
                actor_user_id=_current_user_id(),
                workspace_slug=workspace.slug,
                entity_type="membership",
                entity_id=membership.id,
                after={"user_id": user_id, "role": payload["role"]},
            )
        else:
            AuditLogDAO.record(
                "member.role",
                actor_user_id=_current_user_id(),
                workspace_slug=workspace.slug,
                entity_type="membership",
                entity_id=membership.id,
                after={"user_id": user_id, "role": payload["role"]},
            )
        return self.response(201, result=_serialize(membership))

    @expose("/members/<int:membership_id>", methods=("PATCH",))
    @protect()
    @safe
    def patch(self, membership_id: int) -> Response:
        """Change a member's role
        ---
        patch:
          description: Role change only; users are addressed by membership id.
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/MembershipUpdate'}
          responses:
            200:
              description: Updated membership
            400:
              $ref: '#/components/responses/400'
            404:
              description: Unknown membership
            401:
              $ref: '#/components/responses/401'
        """
        membership = MembershipDAO.get_by_id(membership_id)
        if membership is None:
            return self.response(404, message=f"Membership not found: {membership_id}")
        ok, error = self._require_admin(membership.workspace)
        if not ok:
            return error
        try:
            payload = MembershipUpdateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        before = {"user_id": membership.user_id, "role": membership.role}
        membership.role = payload["role"]
        membership = MembershipDAO.upsert(
            membership.workspace_id, membership.user_id, payload["role"]
        )[0]
        invalidate_role_cache(membership.workspace_id, membership.user_id)
        sync_user(membership.user_id)
        AuditLogDAO.record(
            "member.role",
            actor_user_id=_current_user_id(),
            workspace_slug=membership.workspace.slug,
            entity_type="membership",
            entity_id=membership.id,
            before=before,
            after={"user_id": membership.user_id, "role": payload["role"]},
        )
        return self.response(200, result=_serialize(membership))

    @expose("/members/<int:membership_id>", methods=("DELETE",))
    @protect()
    @safe
    def delete(self, membership_id: int) -> Response:
        """Remove a member from a workspace
        ---
        delete:
          responses:
            200:
              description: Membership removed
            404:
              description: Unknown membership
            401:
              $ref: '#/components/responses/401'
        """
        membership = MembershipDAO.get_by_id(membership_id)
        if membership is None:
            return self.response(404, message=f"Membership not found: {membership_id}")
        ok, error = self._require_admin(membership.workspace)
        if not ok:
            return error
        slug = membership.workspace.slug
        user_id = membership.user_id
        before = {"user_id": user_id, "role": membership.role}
        MembershipDAO.delete(membership.workspace_id, user_id)
        invalidate_role_cache(membership.workspace_id, user_id)
        sync_user(user_id)
        resolver.invalidate(slug)
        AuditLogDAO.record(
            "member.remove",
            actor_user_id=_current_user_id(),
            workspace_slug=slug,
            entity_type="membership",
            entity_id=membership_id,
            before=before,
        )
        return self.response(200, message=f"Member removed: {membership_id}")


__all__ = ["WorkspaceMembersAPI"]

