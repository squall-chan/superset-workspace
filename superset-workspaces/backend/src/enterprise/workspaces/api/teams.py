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

"""Team lifecycle, membership and workspace provisioning REST API (Phase 5).

Provisioning simplification: ``POST /teams/<slug>/workspaces`` materializes
baseline workspace memberships for every *manually managed* team member with
``source="manual"`` and ``role = team.default_workspace_role or "viewer"``.
LDAP-derived rows are the sync engine's job: membership comes from the
department org-group rows, the role from the fixed ``superset-*`` vocabulary
(``superset_role`` gate — no superset group means no access). Manual rows are
never touched by the sync engine, so the baseline is safe to re-provision and
the workspace is usable immediately after creation.

Members whose *team* membership is ``source="ldap"`` are skipped by the
baseline: they are provisioned by the next ``ldap-sync`` with the resolved
superset role, and a manual row here would block LDAP offboarding (the
deactivation gate refuses to deactivate a user holding a manual workspace
row). This keeps the API from fighting the sync engine.

Member removal: ``DELETE /teams/<slug>/members/<user_id>`` revokes the user's
workspace memberships (ldap *and* manual) for the team's workspaces — but only
when this team was the user's only team. When the user belongs to other teams
the workspace memberships are left alone, because a workspace shared across
teams may grant access via the other team; leaving them is the safe choice
(revoking could wrongly cut access, and the sync engine reconciles
LDAP-derived rows on its own schedule). Removing the last
``team_role == "admin"`` member of a team is rejected (400): a team must keep
at least one admin.
"""

from __future__ import annotations

from sqlalchemy import func
from flask import Response, g, request
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api

from enterprise.workspaces.daos import (
    AuditLogDAO,
    MembershipDAO,
    TeamDAO,
    TeamMembershipDAO,
    WorkspaceDAO,
    get_session,
)
from enterprise.workspaces.models import MembershipRole, TeamRole, Workspace
from enterprise.workspaces.schemas import (
    TeamCreateSchema,
    TeamMemberCreateSchema,
    TeamUpdateSchema,
    TeamWorkspaceCreateSchema,
    WorkspaceGetSchema,
)
from enterprise.workspaces.scoping import invalidate_role_cache, is_admin_user
from enterprise.workspaces.security import get_user_info, resolve_user_id, sync_user


def _current_user():
    """FAB's current user (None when anonymous)."""
    user = getattr(g, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return user


def _current_user_id() -> int | None:
    """Best-effort actor id from FAB's current user (None when anonymous)."""
    user = _current_user()
    return getattr(user, "id", None) if user is not None else None


def _serialize_team(team: object) -> dict:
    return {
        "slug": team.slug,
        "title": team.title,
        "description": team.description,
        "default_workspace_role": team.default_workspace_role,
        "created_on": team.created_on.isoformat(),
    }


def _serialize_member(membership: object) -> dict:
    info = get_user_info(membership.user_id) or {}
    return {
        "user_id": membership.user_id,
        "username": info.get("username"),
        "email": info.get("email"),
        "team_role": membership.team_role,
        "source": membership.source,
    }


@api(
    id="enterprise.workspaces.teams",
    name="Teams API",
    description="Team lifecycle, membership and workspace provisioning",
)
class TeamsAPI(RestApi):
    """
    Team CRUD, membership management and team-scoped workspace creation.

    Team creation is host-admin only (FAB ``Admin`` role). Team-scoped
    mutations (PATCH, members, workspaces) require a ``team_role == "admin"``
    membership — or a FAB Admin superuser, which bypasses the gate.
    """

    openapi_spec_tag = "Teams"
    # The host mounts every API of an extension under
    # /extensions/<publisher>/<name> — the FAB harness mirrors that with the
    # resource_name. Routes below use a static "teams" segment so they never
    # collide with the workspaces API's "" and "/<slug>" rules on the same
    # base (same trick as the members API).
    resource_name = "workspaces"
    class_permission_name = "WorkspaceTeams"

    def _team_workspaces(self, team) -> list[Workspace]:
        """Workspaces owned by ``team`` (slug order)."""
        return (
            get_session()
            .query(Workspace)
            .filter(Workspace.team_id == team.id)
            .order_by(Workspace.slug.asc())
            .all()
        )

    def _workspace_count(self, team_id: int) -> int:
        return int(
            get_session()
            .query(func.count(Workspace.id))
            .filter(Workspace.team_id == team_id)
            .scalar()
            or 0
        )

    def _is_team_admin(self, team, user) -> bool:
        """Team-admin check: host admins bypass; otherwise an explicit
        ``team_role == "admin"`` membership row is required."""
        if is_admin_user(user):
            return True
        membership = TeamMembershipDAO.get(team.id, getattr(user, "id", None))
        return membership is not None and membership.team_role == TeamRole.ADMIN

    def _require_team_admin(self, team) -> tuple[bool, Response | None]:
        """True when the caller may administer ``team`` (team admin
        membership, or FAB Admin superuser without a membership row)."""
        user = _current_user()
        if user is None:
            return False, self.response(401, message="Authentication required")
        if not self._is_team_admin(team, user):
            return False, self.response(403, message="Team admin role required")
        return True, None

    @expose("/teams", methods=("GET",))
    @protect()
    @safe
    def get_list(self) -> Response:
        """List my teams (all teams for host admins)
        ---
        get:
          description: >-
            Every team the caller belongs to, with their role in it and the
            number of team workspaces. Host admins (FAB Admin) see all teams
            with role ``admin``.
          responses:
            200:
              description: Team list
            401:
              $ref: '#/components/responses/401'
        """
        user = _current_user()
        if is_admin_user(user):
            rows = [(team, TeamRole.ADMIN) for team in TeamDAO.list()]
        else:
            rows = []
            for membership in TeamMembershipDAO.list_for_user(
                getattr(user, "id", None)
            ):
                team = membership.team
                if team is not None:
                    rows.append((team, membership.team_role))
        result = [
            {
                "slug": team.slug,
                "title": team.title,
                "role": role,
                "workspace_count": self._workspace_count(team.id),
            }
            for team, role in rows
        ]
        result.sort(key=lambda row: row["slug"])
        return self.response(200, result=result)

    @expose("/teams", methods=("POST",))
    @protect()
    @safe
    def post(self) -> Response:
        """Create a team (host admin only)
        ---
        post:
          description: Host admins (FAB Admin) only. ``slug`` is unique.
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/TeamCreate'}
          responses:
            201:
              description: Team created
            400:
              $ref: '#/components/responses/400'
            409:
              description: Team slug already exists
            401:
              $ref: '#/components/responses/401'
        """
        if not is_admin_user(_current_user()):
            return self.response(403, message="Host admin role required")
        try:
            payload = TeamCreateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        if TeamDAO.get_by_slug(payload["slug"]) is not None:
            return self.response(
                409, message=f"Team already exists: {payload['slug']}"
            )
        team = TeamDAO.create(
            slug=payload["slug"],
            title=payload["title"],
            description=payload.get("description"),
        )
        AuditLogDAO.record(
            "team.create",
            actor_user_id=_current_user_id(),
            entity_type="team",
            entity_id=team.id,
            after=_serialize_team(team),
        )
        return self.response(201, result=_serialize_team(team))

    @expose("/teams/<slug>", methods=("GET",))
    @protect()
    @safe
    def get(self, slug: str) -> Response:
        """Get a team's detail (members and host admins only)
        ---
        get:
          description: >-
            Team attributes plus its members and workspaces. Any team member
            can view; only team admins (or host admins) may mutate.
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          responses:
            200:
              description: Team detail
            403:
              description: Not a member of this team
            404:
              $ref: '#/components/responses/404'
        """
        team = TeamDAO.get_by_slug(slug)
        if team is None:
            return self.response(404, message=f"Team not found: {slug}")
        user = _current_user()
        if not is_admin_user(user) and TeamMembershipDAO.get(
            team.id, getattr(user, "id", None)
        ) is None:
            return self.response(403, message="Not a member of this team")
        return self.response(
            200,
            result={
                "slug": team.slug,
                "title": team.title,
                "description": team.description,
                "default_workspace_role": team.default_workspace_role,
                "members": [
                    _serialize_member(m)
                    for m in TeamMembershipDAO.list_for_team(team.id)
                ],
                "workspaces": [
                    {"slug": w.slug, "title": w.title}
                    for w in self._team_workspaces(team)
                ],
            },
        )

    @expose("/teams/<slug>", methods=("PATCH",))
    @protect()
    @safe
    def patch(self, slug: str) -> Response:
        """Partially update a team (team admin or host admin)
        ---
        patch:
          description: Targeted update — only provided fields change.
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/TeamUpdate'}
          responses:
            200:
              description: Updated team
            400:
              $ref: '#/components/responses/400'
            403:
              description: Team admin role required
            404:
              $ref: '#/components/responses/404'
        """
        team = TeamDAO.get_by_slug(slug)
        if team is None:
            return self.response(404, message=f"Team not found: {slug}")
        ok, error = self._require_team_admin(team)
        if not ok:
            return error
        try:
            payload = TeamUpdateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        before = _serialize_team(team)
        team = TeamDAO.update(
            team,
            title=payload.get("title"),
            description=payload.get("description"),
            default_workspace_role=payload.get("default_workspace_role"),
        )
        AuditLogDAO.record(
            "team.update",
            actor_user_id=_current_user_id(),
            entity_type="team",
            entity_id=team.id,
            before=before,
            after=_serialize_team(team),
        )
        return self.response(200, result=_serialize_team(team))

    @expose("/teams/<slug>/members", methods=("POST",))
    @protect()
    @safe
    def add_member(self, slug: str) -> Response:
        """Add (or update) a team member (team admin)
        ---
        post:
          description: >-
            Idempotent: re-posting an existing (team, user) pair updates the
            role. Addresses users by host username; memberships are always
            recorded with ``source="manual"``. An optional
            ``default_workspace_role`` also updates the team's default.
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/TeamMemberCreate'}
          responses:
            201:
              description: Membership created/updated
            400:
              $ref: '#/components/responses/400'
            403:
              description: Team admin role required
            404:
              description: Unknown team slug or username
            401:
              $ref: '#/components/responses/401'
        """
        team = TeamDAO.get_by_slug(slug)
        if team is None:
            return self.response(404, message=f"Team not found: {slug}")
        ok, error = self._require_team_admin(team)
        if not ok:
            return error
        try:
            payload = TeamMemberCreateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        user_id = resolve_user_id(payload["username"])
        if user_id is None:
            return self.response(
                404, message=f"User not found: {payload['username']}"
            )
        if payload.get("default_workspace_role") is not None:
            team = TeamDAO.update(
                team, default_workspace_role=payload["default_workspace_role"]
            )
        membership, created = TeamMembershipDAO.upsert(
            team.id, user_id, payload["team_role"], source="manual"
        )
        AuditLogDAO.record(
            "team.member.add" if created else "team.member.role",
            actor_user_id=_current_user_id(),
            entity_type="team_membership",
            entity_id=membership.id,
            after={
                "user_id": user_id,
                "team_role": payload["team_role"],
                "source": "manual",
            },
        )
        return self.response(201, result=_serialize_member(membership))

    @expose("/teams/<slug>/members/<int:user_id>", methods=("DELETE",))
    @protect()
    @safe
    def remove_member(self, slug: str, user_id: int) -> Response:
        """Remove a member from a team (team admin)
        ---
        delete:
          description: >-
            Also revokes the user's workspace memberships for the team's
            workspaces — but only when this team was the user's only team
            (see the module docstring for the reasoning). Removing the last
            team admin is rejected with 400.
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
            - in: path
              name: user_id
              schema: {type: integer}
              required: true
          responses:
            200:
              description: Member removed
            400:
              description: Removing the last team admin is not allowed
            403:
              description: Team admin role required
            404:
              description: Unknown team slug or user id
            401:
              $ref: '#/components/responses/401'
        """
        team = TeamDAO.get_by_slug(slug)
        if team is None:
            return self.response(404, message=f"Team not found: {slug}")
        ok, error = self._require_team_admin(team)
        if not ok:
            return error
        membership = TeamMembershipDAO.get(team.id, user_id)
        if membership is None:
            return self.response(404, message=f"Not a member of team: {user_id}")
        if membership.team_role == TeamRole.ADMIN:
            admins = [
                m
                for m in TeamMembershipDAO.list_for_team(team.id)
                if m.team_role == TeamRole.ADMIN
            ]
            if len(admins) <= 1:
                return self.response(
                    400,
                    message=(
                        "Cannot remove the last team admin; "
                        "grant another admin first"
                    ),
                )
        before = {"user_id": user_id, "team_role": membership.team_role}
        TeamMembershipDAO.delete(team.id, user_id)
        others = [
            m
            for m in TeamMembershipDAO.list_for_user(user_id)
            if m.team_id != team.id
        ]
        if not others:
            for workspace in self._team_workspaces(team):
                if MembershipDAO.delete(workspace.id, user_id):
                    invalidate_role_cache(workspace.id, user_id)
            sync_user(user_id)
        AuditLogDAO.record(
            "team.member.remove",
            actor_user_id=_current_user_id(),
            entity_type="team_membership",
            entity_id=membership.id,
            before=before,
        )
        return self.response(200, message=f"Member removed: {user_id}")

    @expose("/teams/<slug>/workspaces", methods=("POST",))
    @protect()
    @safe
    def add_workspace(self, slug: str) -> Response:
        """Create a workspace under a team (team admin)
        ---
        post:
          description: >-
            Creates the workspace with ``team_id`` set and baseline-provisions
            every *manual* team member with ``source="manual"`` and role
            ``team.default_workspace_role`` (``viewer`` when unset) — the
            workspace is usable immediately; LDAP-sourced team members are
            skipped (the next ldap-sync provisions them with the resolved
            superset role from the fixed vocabulary); LDAP reconciliation is
            the sync engine's job (see the module docstring).
          parameters:
            - in: path
              name: slug
              schema: {type: string}
              required: true
          requestBody:
            required: true
            content:
              application/json:
                schema: {$ref: '#/components/schemas/TeamWorkspaceCreate'}
          responses:
            201:
              description: Workspace created
            400:
              $ref: '#/components/responses/400'
            403:
              description: Team admin role required
            404:
              description: Unknown team slug
            409:
              description: Workspace slug already exists
            401:
              $ref: '#/components/responses/401'
        """
        team = TeamDAO.get_by_slug(slug)
        if team is None:
            return self.response(404, message=f"Team not found: {slug}")
        ok, error = self._require_team_admin(team)
        if not ok:
            return error
        try:
            payload = TeamWorkspaceCreateSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        if WorkspaceDAO.get_by_slug(payload["slug"]) is not None:
            return self.response(
                409, message=f"Workspace already exists: {payload['slug']}"
            )
        workspace = WorkspaceDAO.create(
            slug=payload["slug"],
            title=payload.get("title") or payload["slug"],
            team_id=team.id,
            created_by_fk=_current_user_id(),
        )
        role = team.default_workspace_role or MembershipRole.VIEWER
        for membership in TeamMembershipDAO.list_for_team(team.id):
            if membership.source == "ldap":
                # LDAP-sourced members are provisioned by the next ldap-sync
                # with the resolved superset role from the fixed vocabulary; a
                # manual baseline row here would block LDAP offboarding (the
                # deactivation gate).
                continue
            MembershipDAO.upsert(
                workspace.id, membership.user_id, role, source="manual"
            )
            invalidate_role_cache(workspace.id, membership.user_id)
            sync_user(membership.user_id)
        AuditLogDAO.record(
            "team.workspace.create",
            actor_user_id=_current_user_id(),
            workspace_slug=workspace.slug,
            entity_type="workspace",
            entity_id=workspace.id,
            after=WorkspaceGetSchema().dump(workspace),
        )
        return self.response(201, result=WorkspaceGetSchema().dump(workspace))


__all__ = ["TeamsAPI"]
