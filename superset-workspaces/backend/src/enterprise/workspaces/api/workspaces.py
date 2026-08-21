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

"""Workspace lifecycle REST API (Phase 0)."""

from __future__ import annotations

from functools import wraps

from flask import Response, g, request
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api

from enterprise.workspaces.context import resolver
from enterprise.workspaces.daos import (
    AuditLogDAO,
    MembershipDAO,
    TeamDAO,
    TeamMembershipDAO,
    WorkspaceDAO,
    get_session,
)
from enterprise.workspaces.schemas import (
    WorkspaceCreateSchema,
    WorkspaceGetSchema,
    WorkspaceUpdateSchema,
)


def _serialize(workspace: object) -> dict:
    return WorkspaceGetSchema().dump(workspace)


def _serialize_me(user_id: int, is_global: bool) -> dict:
    """Workspaces + teams for the console picker.

    Superusers (``is_global``) get every workspace and every team with role
    ``admin`` — they may enter any workspace without a membership row.
    Everyone else gets their memberships. Every workspace carries its owning
    team (``{slug, title}`` or ``None``) so the console can group the picker
    cards by team.
    """
    from enterprise.workspaces.models import Team

    team_by_id = {
        team.id: {"slug": team.slug, "title": team.title}
        for team in get_session().query(Team).all()
    }
    if is_global:
        rows = [
            {"workspace": w, "role": "admin"} for w in WorkspaceDAO.list()
        ]
    else:
        memberships = MembershipDAO.list_for_user(user_id)
        rows = [
            {"workspace": WorkspaceDAO.get(m.workspace_id), "role": m.role}
            for m in memberships
        ]
    workspaces = []
    for row in rows:
        workspace = row["workspace"]
        if workspace is not None:
            workspaces.append(
                {
                    "slug": workspace.slug,
                    "title": workspace.title,
                    "description": workspace.description,
                    "role": row["role"],
                    "status": workspace.status,
                    "created_on": workspace.created_on.isoformat(),
                    "team": team_by_id.get(workspace.team_id),
                }
            )
    workspaces.sort(key=lambda w: w["slug"])
    if is_global:
        teams = [
            {"slug": team.slug, "title": team.title, "role": "admin"}
            for team in TeamDAO.list()
        ]
    else:
        teams = [
            {
                "slug": membership.team.slug,
                "title": membership.team.title,
                "role": membership.team_role,
            }
            for membership in TeamMembershipDAO.list_for_user(user_id)
            if membership.team is not None
        ]
    teams.sort(key=lambda t: t["slug"])
    return {
        "is_global": is_global,
        "workspaces": workspaces,
        "teams": teams,
    }


def _login_required(f):
    """Authentication-only gate, mirroring ``console.py``'s login-required
    pattern (FAB 5 removed ``login_required``; flask-login's stock decorator
    cannot build a login URL in FAB 5.2.2 and 500s on anonymous requests).

    ``@protect()`` additionally demands ``can_<method>`` on the class
    permission — LDAP-provisioned users holding only FAB's ``Public`` role
    have no memberships or ``Workspaces`` permissions yet, and the console
    picker must still render (empty state) for any authenticated user.
    """

    @wraps(f)
    def _wrapped(self, *args, **kwargs):
        user = getattr(g, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return self.response(401, message="Authentication required")
        return f(self, *args, **kwargs)

    return _wrapped


def _current_user_id() -> int | None:
    """Best-effort actor id from FAB's current user (None when anonymous).

    FAB populates ``g.user`` during its before-request handling; ``@protect()``
    guarantees this is an authenticated user for protected endpoints.
    """
    user = getattr(g, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "id", None)


@api(
    id="enterprise.workspaces.api",
    name="Workspaces API",
    description="Workspace lifecycle and administration endpoints",
)
class WorkspacesAPI(RestApi):
    """
    Workspace CRUD.

    In the Superset host these endpoints are mounted under
    ``/extensions/enterprise/workspaces/``; authentication is via the host's
    JWT/session mechanism and access is gated by the FAB permission
    ``Workspaces`` (assign to platform admin or ops roles).
    """

    openapi_spec_tag = "Workspaces"
    class_permission_name = "Workspaces"

    @expose("/", methods=("GET",))
    @protect()
    @safe
    def get_list(self) -> Response:
        """Get a paginated list of workspaces
        ---
        get:
          description: >-
            List workspaces with server-side pagination (``page``/``per_page``)
            and an optional ``status`` filter. Superusers (FAB Admin) see
            every workspace; everyone else only the workspaces they belong
            to. The response carries ``count`` for pagination UIs.
          parameters:
            - in: query
              name: page
              schema: {type: integer, default: 1}
            - in: query
              name: per_page
              schema: {type: integer, default: 50, minimum: 1, maximum: 100}
            - in: query
              name: status
              schema: {type: string, enum: [active, hibernated]}
          responses:
            200:
              description: Workspace list
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      count:
                        type: integer
                      result:
                        type: array
                        items: {$ref: '#/components/schemas/Workspace'}
            401:
              $ref: '#/components/responses/401'
        """
        page = request.args.get("page", default=1, type=int)
        per_page = request.args.get("per_page", default=50, type=int)
        per_page = max(1, min(per_page, 100))
        status = request.args.get("status")
        if status is not None and status not in ("active", "hibernated"):
            return self.response_400(message="status must be active or hibernated")
        workspace_ids = self._visible_workspace_ids()
        workspaces = WorkspaceDAO.list(
            page=page,
            per_page=per_page,
            status=status,
            workspace_ids=workspace_ids,
        )
        count = WorkspaceDAO.count(
            status=status,
            workspace_ids=workspace_ids,
        )
        return self.response(
            200, result=[_serialize(ws) for ws in workspaces], count=count
        )

    @expose("/", methods=("POST",))
    @protect()
    @safe
    def post(self) -> Response:
        """Create a workspace
        ---
        post:
          description: >-
            Create a new workspace. ``slug`` is unique and used as the
            ``X-Workspace`` header value and in workspace URLs.
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/WorkspaceCreate'}
          responses:
            201:
              description: Workspace created
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result: {$ref: '#/components/schemas/Workspace'}
            400:
              $ref: '#/components/responses/400'
            409:
              description: Workspace slug already exists
            401:
              $ref: '#/components/responses/401'
        """
        try:
            payload = WorkspaceCreateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        if WorkspaceDAO.get_by_slug(payload["slug"]) is not None:
            return self.response(409, message=f"Workspace already exists: {payload['slug']}")
        workspace = WorkspaceDAO.create(
            slug=payload["slug"],
            title=payload["title"],
            description=payload.get("description"),
            status=payload.get("status", "active"),
            settings=payload.get("settings"),
            created_by_fk=_current_user_id(),
        )
        creator_id = _current_user_id()
        if creator_id is not None:
            from enterprise.workspaces.models import MembershipRole

            from enterprise.workspaces.scoping import invalidate_role_cache
            from enterprise.workspaces.security import sync_user

            MembershipDAO.upsert(
                workspace.id, creator_id, MembershipRole.ADMIN
            )
            invalidate_role_cache(workspace.id, creator_id)
            sync_user(creator_id)
        AuditLogDAO.record(
            "workspace.create",
            actor_user_id=_current_user_id(),
            workspace_slug=workspace.slug,
            entity_type="workspace",
            entity_id=workspace.id,
            after=_serialize(workspace),
        )
        return self.response(201, result=_serialize(workspace))

    def _visible_workspace_ids(self) -> set[int] | None:
        """Visible workspace ids for the caller.

        ``None`` = superuser (FAB Admin sees every workspace); otherwise the
        caller's membership ids (non-members get an empty set).
        """
        from enterprise.workspaces.scoping import is_admin_user

        user = getattr(g, "user", None)
        if user is not None and is_admin_user(user):
            return None
        user_id = _current_user_id()
        if user_id is None:
            return set()
        memberships = MembershipDAO.list_for_user(user_id)
        return {m.workspace_id for m in memberships}

    def _require_admin(self, workspace) -> tuple[bool, Response | None]:
        """True when the caller may administer ``workspace`` (membership
        admin, or FAB Admin superuser without a membership row)."""
        from enterprise.workspaces.scoping import is_workspace_admin

        user = getattr(g, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return False, self.response(401, message="Authentication required")
        if not is_workspace_admin(workspace, user):
            return False, self.response(403, message="Admin role required")
        return True, None

    @expose("/me", methods=("GET",))
    @_login_required
    @safe
    def me(self) -> Response:
        """Return the current user's workspace/team memberships + flag
        ---
        get:
          description: >-
            Powers the console's workspace picker: every membership the user
            holds (workspaces and teams), or every workspace and team when
            the user is a workspace superuser (FAB Admin). Authentication-only
            (no ``Workspaces`` permission required) so the picker renders for
            LDAP-provisioned users whose FAB role has no memberships yet.
          responses:
            200:
              description: Workspaces + teams + superuser flag
            401:
              $ref: '#/components/responses/401'
        """
        from enterprise.workspaces.scoping import is_admin_user

        user = getattr(g, "user", None)
        user_id = _current_user_id()
        is_global = bool(user is not None and is_admin_user(user))
        return self.response(200, result=_serialize_me(user_id or 0, is_global))

    @expose("/<slug>", methods=("GET",))
    @protect()
    @safe
    def get(self, slug: str) -> Response:
        """Get a workspace by slug (members and superusers only)
        ---
        get:
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          responses:
            200:
              description: Workspace detail
            403:
              description: Not a member of this workspace
            404:
              $ref: '#/components/responses/404'
        """
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        from enterprise.workspaces.scoping import workspace_role

        if workspace_role(workspace, getattr(g, "user", None)) is None:
            return self.response(403, message="Not a member of this workspace")
        return self.response(200, result=_serialize(workspace))

    @expose("/<slug>", methods=("PATCH",))
    @protect()
    @safe
    def patch(self, slug: str) -> Response:
        """Partially update a workspace
        ---
        patch:
          description: >-
            Targeted update — only provided fields change (never a full
            replacement). ``status`` accepts ``active``/``hibernated``.
            Admin-only (membership admin, or FAB Admin superuser).
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/WorkspaceUpdate'}
          responses:
            200:
              description: Updated workspace
            400:
              $ref: '#/components/responses/400'
            403:
              description: Admin role required
            404:
              $ref: '#/components/responses/404'
        """
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        try:
            payload = WorkspaceUpdateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        before = _serialize(workspace)
        workspace = WorkspaceDAO.update(
            workspace,
            title=payload.get("title"),
            description=payload.get("description"),
            status=payload.get("status"),
            settings=payload.get("settings"),
            updated_by_fk=_current_user_id(),
        )
        resolver.invalidate(slug)
        AuditLogDAO.record(
            "workspace.update",
            actor_user_id=_current_user_id(),
            workspace_slug=slug,
            entity_type="workspace",
            entity_id=workspace.id,
            before=before,
            after=_serialize(workspace),
        )
        return self.response(200, result=_serialize(workspace))

    @expose("/<slug>", methods=("DELETE",))
    @protect()
    @safe
    def delete(self, slug: str) -> Response:
        """Delete a workspace (cascades memberships and asset links)
        ---
        delete:
          description: Admin-only (membership admin, or FAB Admin superuser).
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          responses:
            200:
              description: Workspace deleted
            403:
              description: Admin role required
            404:
              $ref: '#/components/responses/404'
        """
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        before = _serialize(workspace)
        workspace_id = workspace.id
        WorkspaceDAO.delete(workspace)
        resolver.invalidate(slug)
        AuditLogDAO.record(
            "workspace.delete",
            actor_user_id=_current_user_id(),
            workspace_slug=slug,
            entity_type="workspace",
            entity_id=workspace_id,
            before=before,
        )
        return self.response(200, message=f"Workspace deleted: {slug}")


__all__ = ["WorkspacesAPI"]
