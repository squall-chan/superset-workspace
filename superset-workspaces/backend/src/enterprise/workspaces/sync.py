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

"""LDAP membership sync engine (ADR-005).

The group memberships reported by the directory are reconciled into
:class:`TeamMembership` / :class:`Membership` rows:

* desired memberships are derived from the ``ws_ldap_group_map`` rows the
  user's ``memberOf`` DNs match;
* only rows with ``source="ldap"`` are ever touched — manual rows win and
  are left alone;
* derived FAB roles are resynced via ``security.sync_user`` after changes;
* users whose LDAP memberships were revoked in this run and who end up with
  zero memberships remaining are deactivated (``active=False``), unless the
  run is a dry run; users never LDAP-provisioned are untouched;
* every mutation is audited with ``entity_type="ldap_sync"``.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from enterprise.workspaces import security
from enterprise.workspaces.daos import (
    AuditLogDAO,
    LdapGroupMapDAO,
    MembershipDAO,
    TeamDAO,
    TeamMembershipDAO,
    WorkspaceDAO,
    get_session,
)
from enterprise.workspaces.ldap import LDAPClient, LDAPError, LDAPSettings, LdapUser
from enterprise.workspaces.models import LdapGroupMap, Team, Workspace

#: Report keys (also per-user; aggregated by ``run_ldap_sync``).
COUNTER_KEYS = ("created", "updated", "revoked", "deactivated", "user_missing")

#: Role rank for multi-group tie-breaks: the highest held role wins.
ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2}

logger = logging.getLogger(__name__)


def _empty_result() -> dict[str, Any]:
    return {"users_seen": 0} | {key: 0 for key in COUNTER_KEYS} | {"errors": []}


def superset_role(held_dns: set[str], rows: list[LdapGroupMap]) -> str | None:
    """Highest-ranked superset vocabulary row held by the user.

    Superset groups are global rows: ``role`` set, both ``team_slug`` and
    ``workspace_slug`` NULL. Returns None when the user holds none — the
    access gate stays closed (no memberships at all).
    """
    best: str | None = None
    for row in rows:
        if (
            row.role is not None
            and row.team_slug is None
            and row.workspace_slug is None
            and row.group_dn in held_dns
        ):
            if best is None or ROLE_RANK[row.role] > ROLE_RANK[best]:
                best = row.role
    return best


def desired_memberships(
    user: LdapUser,
    *,
    rows: list[LdapGroupMap],
    teams: dict[str, Team],
) -> dict:
    """Desired memberships for ``user`` under the v2 model.

    Gate: the user must hold a superset vocabulary group; otherwise the
    desired set is empty (deny-by-default). Scope: team membership comes
    from org-group rows (``team_slug`` set, role NULL). Role: the single
    resolved ``superset_role`` applies to every workspace of every team
    the user belongs to; team role is ``admin`` when the resolved role is
    ``admin``, else ``member``.
    """
    held_dns = set(user.member_of)
    role = superset_role(held_dns, rows)
    if role is None:
        return {"team_memberships": {}, "workspace_memberships": {}}

    team_memberships: dict[str, str] = {}
    for row in rows:
        if row.team_slug and row.role is None and row.group_dn in held_dns:
            team_memberships.setdefault(
                row.team_slug, "admin" if role == "admin" else "member"
            )

    workspace_memberships: dict[str, str] = {}
    if team_memberships:
        workspaces = get_session().query(Workspace).all()
        for team_slug, team in teams.items():
            if team_slug not in team_memberships:
                continue
            for workspace in workspaces:
                if workspace.team_id != team.id:
                    continue
                workspace_memberships[workspace.slug] = role
    return {
        "team_memberships": team_memberships,
        "workspace_memberships": workspace_memberships,
    }


def _reconcile_user(
    user: LdapUser,
    *,
    session: Session,
    rows: list[LdapGroupMap],
    teams: dict[str, Team],
    dry_run: bool,
    deactivate: bool = True,
) -> dict[str, Any]:
    """Diff one user's desired vs materialized memberships and mutate.

    Only ``source="ldap"`` rows are touched. Returns a per-user report
    (same keys as :func:`run_ldap_sync`).
    """
    result = _empty_result()
    user_id = security.resolve_user_id(user.uid, session=session)
    if user_id is None:
        result["user_missing"] = 1
        result["errors"].append(
            f"FAB user for LDAP uid {user.uid!r} not found; skipped "
            "(AUTH_USER_REGISTRATION auto-provisioning is out of scope)"
        )
        return result

    desired = desired_memberships(user, rows=rows, teams=teams)

    # --- team memberships -------------------------------------------------
    existing_team = {
        m.team_id: m
        for m in TeamMembershipDAO.list_for_user(user_id)
        if m.source == "ldap"
    }
    teams_by_id = {team.id: team for team in teams.values()}
    for team_slug, role in desired["team_memberships"].items():
        team = teams.get(team_slug)
        if team is None:
            result["errors"].append(
                f"LDAP group map references unknown team {team_slug!r}"
            )
            continue
        existing_any = TeamMembershipDAO.get(team.id, user_id)
        if existing_any is not None and existing_any.source != "ldap":
            continue  # manual membership wins; never touched
        membership = existing_team.pop(team.id, None)
        if membership is None:
            if not dry_run:
                TeamMembershipDAO.upsert(team.id, user_id, role, source="ldap")
                AuditLogDAO.record(
                    "team_membership.created",
                    entity_type="ldap_sync",
                    entity_id=user_id,
                    after={"team_slug": team_slug, "team_role": role},
                )
            result["created"] += 1
        elif membership.team_role != role:
            if not dry_run:
                TeamMembershipDAO.upsert(team.id, user_id, role, source="ldap")
                AuditLogDAO.record(
                    "team_membership.updated",
                    entity_type="ldap_sync",
                    entity_id=user_id,
                    before={
                        "team_slug": team_slug,
                        "team_role": membership.team_role,
                    },
                    after={"team_slug": team_slug, "team_role": role},
                )
            result["updated"] += 1
    for team_id, membership in existing_team.items():
        team = teams_by_id.get(team_id)
        if not dry_run:
            TeamMembershipDAO.delete(team_id, user_id)
            AuditLogDAO.record(
                "team_membership.revoked",
                entity_type="ldap_sync",
                entity_id=user_id,
                before={
                    "team_slug": team.slug if team is not None else None,
                    "team_role": membership.team_role,
                },
            )
        result["revoked"] += 1

    # --- workspace memberships -------------------------------------------
    existing_ws = {
        m.workspace_id: m
        for m in MembershipDAO.list_for_user(user_id)
        if m.source == "ldap"
    }
    for ws_slug, role in desired["workspace_memberships"].items():
        workspace = WorkspaceDAO.get_by_slug(ws_slug)
        if workspace is None:
            result["errors"].append(
                f"LDAP group map references unknown workspace {ws_slug!r}"
            )
            continue
        existing_any = MembershipDAO.get(workspace.id, user_id)
        if existing_any is not None and existing_any.source != "ldap":
            continue  # manual membership wins; never touched
        membership = existing_ws.pop(workspace.id, None)
        if membership is None:
            if not dry_run:
                MembershipDAO.upsert(
                    workspace.id, user_id, role, source="ldap"
                )
                AuditLogDAO.record(
                    "membership.created",
                    entity_type="ldap_sync",
                    entity_id=user_id,
                    after={"workspace_slug": ws_slug, "role": role},
                )
            result["created"] += 1
        elif membership.role != role:
            if not dry_run:
                MembershipDAO.upsert(
                    workspace.id, user_id, role, source="ldap"
                )
                AuditLogDAO.record(
                    "membership.updated",
                    entity_type="ldap_sync",
                    entity_id=user_id,
                    before={"workspace_slug": ws_slug, "role": membership.role},
                    after={"workspace_slug": ws_slug, "role": role},
                )
            result["updated"] += 1
    for workspace_id, membership in existing_ws.items():
        workspace = WorkspaceDAO.get(workspace_id)
        if not dry_run:
            MembershipDAO.delete(workspace_id, user_id)
            AuditLogDAO.record(
                "membership.revoked",
                entity_type="ldap_sync",
                entity_id=user_id,
                before={
                    "workspace_slug": (
                        workspace.slug if workspace is not None else None
                    ),
                    "role": membership.role,
                },
            )
        result["revoked"] += 1

    if any(result[key] for key in ("created", "updated", "revoked")):
        if not dry_run:
            security.sync_user(user_id, session=session)

    # --- deactivation -----------------------------------------------------
    # D2 gate: only deactivate a user whose LDAP memberships were revoked in
    # this run and who now has zero memberships remaining. A plain FAB
    # account (never LDAP-provisioned, nothing revoked) is never touched.
    if (
        deactivate
        and result["revoked"] > 0
        and not desired["team_memberships"]
        and not desired["workspace_memberships"]
    ):
        manual_team = [
            m
            for m in TeamMembershipDAO.list_for_user(user_id)
            if m.source == "manual"
        ]
        manual_ws = [
            m for m in MembershipDAO.list_for_user(user_id) if m.source == "manual"
        ]
        if not manual_team and not manual_ws:
            if not dry_run:
                _role_model, user_model = security._resolve_models()
                fab_user = session.query(user_model).get(user_id)
                if fab_user is not None:
                    fab_user.active = False
                    session.commit()
                    AuditLogDAO.record(
                        "user.deactivated",
                        entity_type="ldap_sync",
                        entity_id=user_id,
                        after={"username": user.uid, "active": False},
                    )
                else:
                    result["errors"].append(
                        f"FAB user id {user_id} for {user.uid!r} vanished"
                    )
            result["deactivated"] += 1

    return result


def run_ldap_sync(
    *,
    session: Session,
    dry_run: bool = False,
    settings: LDAPSettings | None = None,
) -> dict:
    """Full reconcile: every directory user against the materialized rows.

    Returns ``{"users_seen", "created", "updated", "revoked", "deactivated",
    "user_missing", "errors": [str]}``. With ``dry_run=True`` nothing is
    written and the planned counts are still returned. A directory failure
    (bind/search) is reported in ``errors`` and stops the run.
    """
    report = _empty_result()
    rows = LdapGroupMapDAO.list_all()
    teams = {team.slug: team for team in session.query(Team).all()}

    client: LDAPClient | None = None
    try:
        client = LDAPClient(
            settings if settings is not None else LDAPSettings.from_config()
        )
        client.bind()
        users = client.list_users()
    except LDAPError as exc:
        report["errors"].append(str(exc))
        return report
    finally:
        if client is not None:
            client.close()

    report["users_seen"] = len(users)
    for user in users:
        try:
            per_user = _reconcile_user(
                user,
                session=session,
                rows=rows,
                teams=teams,
                dry_run=dry_run,
            )
        except Exception as exc:  # noqa: BLE001 - one user must not stop the run
            per_user = _empty_result()
            per_user["errors"].append(f"user {user.uid!r}: {exc}")
        for key in COUNTER_KEYS:
            report[key] += per_user[key]
        report["errors"].extend(per_user["errors"])
    return report


def sync_user_on_login(uid: str, *, session: Session) -> dict:
    """Single-user sync for the login hook (same engine as the full run).

    Never raises: failures are swallowed and returned as ``{"error": str}``
    so a broken sync cannot break authentication.
    """
    try:
        client = LDAPClient(LDAPSettings.from_config())
        try:
            client.bind()
            groups = client.user_groups(uid)
        finally:
            client.close()
        user = LdapUser(uid=uid, member_of=groups)
        rows = LdapGroupMapDAO.list_all()
        teams = {team.slug: team for team in session.query(Team).all()}
        return _reconcile_user(
            user,
            session=session,
            rows=rows,
            teams=teams,
            dry_run=False,
            deactivate=False,
        )
    except Exception as exc:  # noqa: BLE001 - never break login
        logger.warning("ldap sync on login failed for %s: %s", uid, exc)
        return {"error": str(exc)}


__all__ = [
    "COUNTER_KEYS",
    "desired_memberships",
    "run_ldap_sync",
    "superset_role",
    "sync_user_on_login",
]
