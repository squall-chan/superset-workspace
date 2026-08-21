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
Data access layer for workspace resources.

``get_session`` is a replaceable hook: inside the Superset host it resolves
to the application SQLAlchemy session (via ``superset_core.common.models``);
unit tests swap it for an in-memory session.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

from sqlalchemy import func
from sqlalchemy.orm import Session

from enterprise.workspaces.models import (
    AuditLog,
    LdapGroupMap,
    Membership,
    MembershipRole,
    Team,
    TeamMembership,
    Workspace,
    WorkspaceAsset,
    WorkspaceStatus,
)

_SESSION_FACTORY: Callable[[], Session] | None = None


def get_session() -> Session:
    """Return the active SQLAlchemy session.

    Inside the Superset host this is replaced during initialization with the
    application scoped session. Tests call :func:`set_session_factory`.
    """
    if _SESSION_FACTORY is not None:
        return _SESSION_FACTORY()
    from superset_core.common.models import get_session as core_get_session

    return core_get_session()


def set_session_factory(factory: Callable[[], Session]) -> None:
    """Point the DAO layer at a custom session factory (test seams)."""
    global _SESSION_FACTORY
    _SESSION_FACTORY = factory


class WorkspaceDAO:
    """CRUD for :class:`Workspace`, scoped to the current session."""

    @staticmethod
    def get_by_slug(slug: str) -> Workspace | None:
        return get_session().query(Workspace).filter(Workspace.slug == slug).first()

    @staticmethod
    def get(id_: int) -> Workspace | None:
        return get_session().query(Workspace).filter(Workspace.id == id_).first()

    @staticmethod
    def list(
        page: int = 1,
        per_page: int = 50,
        status: str | None = None,
        workspace_ids: set[int] | None = None,
    ) -> list[Workspace]:
        query = get_session().query(Workspace)
        if status is not None:
            query = query.filter(Workspace.status == status)
        if workspace_ids is not None:
            query = query.filter(Workspace.id.in_(workspace_ids))
        return (
            query.order_by(Workspace.id.asc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )

    @staticmethod
    def count(
        status: str | None = None,
        workspace_ids: set[int] | None = None,
    ) -> int:
        """Count workspaces matching the same filters as :meth:`list`."""
        query = get_session().query(func.count(Workspace.id))
        if status is not None:
            query = query.filter(Workspace.status == status)
        if workspace_ids is not None:
            query = query.filter(Workspace.id.in_(workspace_ids))
        return int(query.scalar() or 0)

    @staticmethod
    def create(
        slug: str,
        title: str,
        description: str | None = None,
        status: str = WorkspaceStatus.ACTIVE,
        settings: dict[str, Any] | None = None,
        created_by_fk: int | None = None,
        team_id: int | None = None,
    ) -> Workspace:
        session = get_session()
        workspace = Workspace(
            slug=slug,
            title=title,
            description=description,
            status=status,
            settings=settings or {},
            created_by_fk=created_by_fk,
            updated_by_fk=created_by_fk,
            team_id=team_id,
        )
        session.add(workspace)
        session.commit()
        session.refresh(workspace)
        return workspace

    @staticmethod
    def update(
        workspace: Workspace,
        *,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        settings: dict[str, Any] | None = None,
        updated_by_fk: int | None = None,
    ) -> Workspace:
        if title is not None:
            workspace.title = title
        if description is not None:
            workspace.description = description
        if status is not None:
            workspace.status = status
        if settings is not None:
            workspace.settings = settings
        if updated_by_fk is not None:
            workspace.updated_by_fk = updated_by_fk
        session = get_session()
        session.commit()
        session.refresh(workspace)
        return workspace

    @staticmethod
    def delete(workspace: Workspace) -> None:
        session = get_session()
        session.delete(workspace)
        session.commit()


class TeamDAO:
    """CRUD for :class:`Team`, scoped to the current session."""

    @staticmethod
    def get_by_slug(slug: str) -> Team | None:
        return get_session().query(Team).filter(Team.slug == slug).first()

    @staticmethod
    def create(
        slug: str,
        title: str,
        description: str | None = None,
        default_workspace_role: str | None = None,
        retire_policy: str = "detach",
    ) -> Team:
        session = get_session()
        team = Team(
            slug=slug,
            title=title,
            description=description,
            default_workspace_role=default_workspace_role,
            retire_policy=retire_policy,
        )
        session.add(team)
        session.commit()
        session.refresh(team)
        return team

    @staticmethod
    def update(
        team: Team,
        *,
        title: str | None = None,
        description: str | None = None,
        default_workspace_role: str | None = None,
        retire_policy: str | None = None,
        clear: set[str] | None = None,
    ) -> Team:
        if title is not None:
            team.title = title
        if description is not None:
            team.description = description
        if default_workspace_role is not None:
            team.default_workspace_role = default_workspace_role
        if retire_policy is not None:
            team.retire_policy = retire_policy
        for field in clear or ():
            if not hasattr(team, field):
                raise ValueError(f"Team has no field {field!r}")
            setattr(team, field, None)
        session = get_session()
        session.commit()
        session.refresh(team)
        return team

    @staticmethod
    def delete(team: Team) -> None:
        session = get_session()
        session.delete(team)
        session.commit()

    @staticmethod
    def list(page: int = 1, per_page: int = 50) -> list[Team]:
        return (
            get_session()
            .query(Team)
            .order_by(Team.id.asc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )


class MembershipDAO:
    """Membership CRUD. Role sync derives FAB roles from this table."""

    @staticmethod
    def get(workspace_id: int, user_id: int) -> Membership | None:
        return (
            get_session()
            .query(Membership)
            .filter(
                Membership.workspace_id == workspace_id,
                Membership.user_id == user_id,
            )
            .first()
        )

    @staticmethod
    def list_for_workspace(workspace_id: int) -> list[Membership]:
        return (
            get_session()
            .query(Membership)
            .filter(Membership.workspace_id == workspace_id)
            .order_by(Membership.user_id.asc())
            .all()
        )

    @staticmethod
    def list_for_user(user_id: int) -> list[Membership]:
        return (
            get_session()
            .query(Membership)
            .filter(Membership.user_id == user_id)
            .all()
        )

    @staticmethod
    def list_page(
        workspace_id: int, page: int = 1, per_page: int = 50
    ) -> list[Membership]:
        return (
            get_session()
            .query(Membership)
            .filter(Membership.workspace_id == workspace_id)
            .order_by(Membership.user_id.asc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )

    @staticmethod
    def get_by_id(id_: int) -> Membership | None:
        return (
            get_session().query(Membership).filter(Membership.id == id_).first()
        )

    @staticmethod
    def upsert(
        workspace_id: int, user_id: int, role: str, source: str = "manual"
    ) -> tuple[Membership, bool]:
        """Create or update a membership. Returns (membership, created)."""
        session = get_session()
        membership = MembershipDAO.get(workspace_id, user_id)
        if membership is None:
            membership = Membership(
                workspace_id=workspace_id,
                user_id=user_id,
                role=role,
                source=source,
            )
            session.add(membership)
            session.commit()
            return membership, True
        if membership.role != role or membership.source != source:
            membership.role = role
            membership.source = source
            session.commit()
        return membership, False

    @staticmethod
    def delete(workspace_id: int, user_id: int) -> bool:
        membership = MembershipDAO.get(workspace_id, user_id)
        if membership is None:
            return False
        session = get_session()
        session.delete(membership)
        session.commit()
        return True


class TeamMembershipDAO:
    """Team membership CRUD, keyed on the unique (team_id, user_id) pair."""

    @staticmethod
    def get(team_id: int, user_id: int) -> TeamMembership | None:
        return (
            get_session()
            .query(TeamMembership)
            .filter(
                TeamMembership.team_id == team_id,
                TeamMembership.user_id == user_id,
            )
            .first()
        )

    @staticmethod
    def upsert(
        team_id: int, user_id: int, team_role: str, source: str = "manual"
    ) -> tuple[TeamMembership, bool]:
        """Create or update a team membership. Returns (membership, created)."""
        session = get_session()
        membership = TeamMembershipDAO.get(team_id, user_id)
        if membership is None:
            membership = TeamMembership(
                team_id=team_id,
                user_id=user_id,
                team_role=team_role,
                source=source,
            )
            session.add(membership)
            session.commit()
            return membership, True
        if membership.team_role != team_role or membership.source != source:
            membership.team_role = team_role
            membership.source = source
            session.commit()
        return membership, False

    @staticmethod
    def list_for_team(team_id: int) -> list[TeamMembership]:
        return (
            get_session()
            .query(TeamMembership)
            .filter(TeamMembership.team_id == team_id)
            .order_by(TeamMembership.user_id.asc())
            .all()
        )

    @staticmethod
    def list_for_user(user_id: int) -> list[TeamMembership]:
        return (
            get_session()
            .query(TeamMembership)
            .filter(TeamMembership.user_id == user_id)
            .all()
        )

    @staticmethod
    def delete(team_id: int, user_id: int) -> bool:
        membership = TeamMembershipDAO.get(team_id, user_id)
        if membership is None:
            return False
        session = get_session()
        session.delete(membership)
        session.commit()
        return True

    @staticmethod
    def count(team_id: int) -> int:
        return int(
            get_session()
            .query(func.count(TeamMembership.id))
            .filter(TeamMembership.team_id == team_id)
            .scalar()
            or 0
        )


class LdapGroupMapDAO:
    """CRUD for :class:`LdapGroupMap` (LDAP group DN -> team/workspace/role).

    Exactly one of ``team_slug``/``workspace_slug`` must be set, or -- for a
    global superset vocabulary group -- neither may be set while ``role`` is
    set. ``role`` is required when ``workspace_slug`` is set. The invariants
    are validated here, in the DAO, rather than as database constraints.
    """

    @staticmethod
    def get(group_dn: str) -> LdapGroupMap | None:
        return (
            get_session()
            .query(LdapGroupMap)
            .filter(LdapGroupMap.group_dn == group_dn)
            .first()
        )

    @staticmethod
    def upsert(
        group_dn: str,
        *,
        team_slug: str | None = None,
        workspace_slug: str | None = None,
        role: str | None = None,
    ) -> tuple[LdapGroupMap, bool]:
        """Create or update a mapping. Returns (mapping, created).

        Exactly one of ``team_slug``/``workspace_slug`` must be set, or
        neither may be set while ``role`` is set (global superset group);
        ``role`` is required when ``workspace_slug`` is set. On update the
        target columns are replaced with the given values (``None`` clears).
        """
        if role is not None and role not in MembershipRole.ALL:
            raise ValueError(f"invalid LdapGroupMap role {role!r}")
        if team_slug is not None and workspace_slug is not None:
            raise ValueError(
                "LdapGroupMap requires exactly one of team_slug or workspace_slug"
            )
        if team_slug is None and workspace_slug is None and role is None:
            raise ValueError(
                "LdapGroupMap requires exactly one of team_slug or "
                "workspace_slug, or a role for a global superset group"
            )
        if workspace_slug is not None and role is None:
            raise ValueError(
                "LdapGroupMap role is required when workspace_slug is set"
            )
        session = get_session()
        mapping = LdapGroupMapDAO.get(group_dn)
        if mapping is None:
            mapping = LdapGroupMap(
                group_dn=group_dn,
                team_slug=team_slug,
                workspace_slug=workspace_slug,
                role=role,
            )
            session.add(mapping)
            session.commit()
            return mapping, True
        mapping.team_slug = team_slug
        mapping.workspace_slug = workspace_slug
        mapping.role = role
        session.commit()
        return mapping, False

    @staticmethod
    def list_all() -> list[LdapGroupMap]:
        return get_session().query(LdapGroupMap).order_by(LdapGroupMap.group_dn).all()

    @staticmethod
    def delete(group_dn: str) -> bool:
        mapping = LdapGroupMapDAO.get(group_dn)
        if mapping is None:
            return False
        session = get_session()
        session.delete(mapping)
        session.commit()
        return True

    @staticmethod
    def delete_missing(known_dns: set[str]) -> None:
        """Delete every mapping whose ``group_dn`` is not in ``known_dns``."""
        session = get_session()
        query = session.query(LdapGroupMap)
        if known_dns:
            query = query.filter(LdapGroupMap.group_dn.notin_(known_dns))
        for mapping in query.all():
            session.delete(mapping)
        session.commit()


class AuditLogDAO:
    """Append-only audit writes."""

    @staticmethod
    def record(
        action: str,
        *,
        actor_user_id: int | None = None,
        workspace_slug: str | None = None,
        entity_type: str | None = None,
        entity_id: int | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        ip: str | None = None,
    ) -> AuditLog:
        session = get_session()
        entry = AuditLog(
            actor_user_id=actor_user_id,
            workspace_slug=workspace_slug,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            before=before,
            after=after,
            ip=ip,
        )
        session.add(entry)
        session.commit()
        return entry

    @staticmethod
    def list(
        page: int = 1,
        per_page: int = 50,
        workspace_slug: str | None = None,
        action: str | None = None,
    ) -> list[AuditLog]:
        query = get_session().query(AuditLog)
        if workspace_slug is not None:
            query = query.filter(AuditLog.workspace_slug == workspace_slug)
        if action is not None:
            query = query.filter(AuditLog.action == action)
        return (
            query.order_by(AuditLog.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )


class WorkspaceAssetDAO:
    """Links core assets to workspaces (association table CRUD)."""

    #: asset_type -> (host module, model name, search column) on Superset 6.1.0.
    CORE_MODELS: dict[str, tuple[str, str, str]] = {
        "dashboard": ("superset.models.dashboard", "Dashboard", "name"),
        "chart": ("superset.models.slice", "Slice", "slice_name"),
        "dataset": ("superset.connectors.sqla.models", "SqlaTable", "table_name"),
        "database": ("superset.models.core", "Database", "database_name"),
        "saved_query": ("superset.models.sql_lab", "SavedQuery", "label"),
    }

    @staticmethod
    def search_core_assets(
        asset_type: str, q: str | None = None, limit: int = 20
    ) -> list[dict]:
        """Search core tables for linkable assets (fail-soft, host 6.1.0)."""
        mapping = WorkspaceAssetDAO.CORE_MODELS.get(asset_type)
        if mapping is None:
            return []
        module_name, model_name, name_col = mapping
        try:
            import importlib

            model = getattr(importlib.import_module(module_name), model_name)
            column = getattr(model, name_col)
            query = get_session().query(model.id, column)
            if q:
                query = query.filter(column.ilike(f"%{q}%"))
            rows = query.order_by(column.asc()).limit(limit).all()
            return [{"id": row[0], "name": row[1]} for row in rows]
        except Exception:  # noqa: BLE001 - host module may be unavailable
            import traceback

            traceback.print_exc()
            return []

    @staticmethod
    def get(workspace_id: int, asset_type: str, asset_id: int) -> WorkspaceAsset | None:
        return (
            get_session()
            .query(WorkspaceAsset)
            .filter(
                WorkspaceAsset.workspace_id == workspace_id,
                WorkspaceAsset.asset_type == asset_type,
                WorkspaceAsset.asset_id == asset_id,
            )
            .first()
        )

    @staticmethod
    def link(workspace_id: int, asset_type: str, asset_id: int) -> WorkspaceAsset | None:
        """Insert a link row. Returns None if the link already exists."""
        if WorkspaceAssetDAO.get(workspace_id, asset_type, asset_id) is not None:
            return None
        session = get_session()
        row = WorkspaceAsset(
            workspace_id=workspace_id, asset_type=asset_type, asset_id=asset_id
        )
        session.add(row)
        session.commit()
        return row

    @staticmethod
    def unlink(workspace_id: int, asset_type: str, asset_id: int) -> bool:
        row = WorkspaceAssetDAO.get(workspace_id, asset_type, asset_id)
        if row is None:
            return False
        session = get_session()
        session.delete(row)
        session.commit()
        return True

    @staticmethod
    def list_for_workspace(
        workspace_id: int, asset_type: str | None = None
    ) -> list[WorkspaceAsset]:
        query = get_session().query(WorkspaceAsset).filter(
            WorkspaceAsset.workspace_id == workspace_id
        )
        if asset_type is not None:
            query = query.filter(WorkspaceAsset.asset_type == asset_type)
        return query.order_by(WorkspaceAsset.asset_type, WorkspaceAsset.asset_id).all()


__all__ = [
    "AuditLogDAO",
    "LdapGroupMapDAO",
    "MembershipDAO",
    "TeamDAO",
    "TeamMembershipDAO",
    "WorkspaceAssetDAO",
    "WorkspaceDAO",
    "get_session",
    "set_session_factory",
]
