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

"""Workspace asset inventory + sharing REST API (Phase 1.5)."""

from __future__ import annotations

from flask import Response, g, request
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api

from enterprise.workspaces.daos import (
    AuditLogDAO,
    WorkspaceAssetDAO,
    WorkspaceDAO,
)
from enterprise.workspaces.schemas import AssetLinkSchema
from enterprise.workspaces.scoping import workspace_role


def _current_user_id() -> int | None:
    """Best-effort actor id from FAB's current user (None when anonymous)."""
    user = getattr(g, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "id", None)


def _current_user():
    """FAB's current user (None when anonymous)."""
    user = getattr(g, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return user


@api(
    id="enterprise.workspaces.assets",
    name="Workspace Assets API",
    description="Workspace asset inventory and cross-workspace sharing",
)
class WorkspaceAssetsAPI(RestApi):
    """Asset inventory + link/unlink (sharing). Admin-gated mutations."""

    openapi_spec_tag = "Workspace Assets"
    # Same mounting rules as the members API (see its resource_name note).
    resource_name = "workspaces"
    class_permission_name = "WorkspaceAssets"

    def _require_admin(self, workspace) -> tuple[bool, Response | None]:
        user = _current_user()
        if user is None:
            return False, self.response(401, message="Authentication required")
        from enterprise.workspaces.scoping import is_workspace_admin

        if not is_workspace_admin(workspace, user):
            return False, self.response(403, message="Admin role required")
        return True, None

    @expose("/<slug>/assets", methods=("GET",))
    @protect()
    @safe
    def get_list(self, slug: str) -> Response:
        """List assets linked to a workspace (any member or superuser)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        if workspace_role(workspace, _current_user()) is None:
            return self.response(403, message="Not a member of this workspace")
        asset_type = request.args.get("type")
        if asset_type and asset_type not in WorkspaceAssetDAO.CORE_MODELS:
            return self.response(400, message=f"Unknown asset type: {asset_type}")
        rows = WorkspaceAssetDAO.list_for_workspace(workspace.id, asset_type)
        return self.response(
            200,
            result=[
                {
                    "type": r.asset_type,
                    "id": r.asset_id,
                    "created_on": r.created_on.isoformat(),
                }
                for r in rows
            ],
        )

    @expose("/<slug>/assets/available", methods=("GET",))
    @protect()
    @safe
    def available(self, slug: str) -> Response:
        """Search host-wide assets to link (admin only)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        asset_type = request.args.get("type") or "dashboard"
        if asset_type not in WorkspaceAssetDAO.CORE_MODELS:
            return self.response(400, message=f"Unknown asset type: {asset_type}")
        q = request.args.get("q")
        return self.response(
            200,
            result=WorkspaceAssetDAO.search_core_assets(asset_type, q=q),
        )

    @expose("/<slug>/assets/link", methods=("POST",))
    @protect()
    @safe
    def link(self, slug: str) -> Response:
        """Link an existing host-wide asset into the workspace (share)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        try:
            payload = AssetLinkSchema().load(request.json or {})
        except ValidationError as exc:
            return self.response_400(message=exc.messages)
        row = WorkspaceAssetDAO.link(workspace.id, payload["type"], payload["id"])
        if row is None:
            return self.response(200, message="Asset already linked")
        AuditLogDAO.record(
            "asset.link",
            actor_user_id=_current_user_id(),
            workspace_slug=slug,
            entity_type=payload["type"],
            entity_id=payload["id"],
        )
        return self.response(201, result={"type": row.asset_type, "id": row.asset_id})

    @expose("/<slug>/assets/link", methods=("DELETE",))
    @protect()
    @safe
    def unlink(self, slug: str) -> Response:
        """Unlink an asset (stops being visible in this workspace)."""
        workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            return self.response(404, message=f"Workspace not found: {slug}")
        ok, error = self._require_admin(workspace)
        if not ok:
            return error
        asset_type = request.args.get("type")
        asset_id = request.args.get("id", type=int)
        if not asset_type or asset_id is None:
            return self.response_400(message="type and id are required")
        if WorkspaceAssetDAO.unlink(workspace.id, asset_type, asset_id):
            AuditLogDAO.record(
                "asset.unlink",
                actor_user_id=_current_user_id(),
                workspace_slug=slug,
                entity_type=asset_type,
                entity_id=asset_id,
            )
            return self.response(200, message="Asset unlinked")
        return self.response(404, message="Asset not linked to this workspace")


__all__ = ["WorkspaceAssetsAPI"]
