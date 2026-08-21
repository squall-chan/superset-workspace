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

"""Declarative ``teams.yaml`` manifest parsing and database convergence.

The manifest is the single source of truth for *team existence, team
configuration and the LDAP access mapping*. :func:`parse_manifest` validates
its shape; :func:`converge_teams` reconciles ``ws_teams`` /
``ws_workspaces`` / ``ws_ldap_group_map`` to it; :func:`drift_report`
describes the gap without writing.
"""

from __future__ import annotations

import yaml

from enterprise.workspaces.daos import (
    AuditLogDAO,
    LdapGroupMapDAO,
    TeamDAO,
    WorkspaceDAO,
)
from enterprise.workspaces.models import LdapGroupMap, Team, Workspace
#: Roles accepted in the manifest (mirrors :class:`MembershipRole`).
VALID_ROLES = ("viewer", "editor", "admin")


class ManifestError(Exception):
    """The manifest is invalid; the message names the offending YAML path."""


def _err(path: str, message: str) -> ManifestError:
    return ManifestError(f"{path}: {message}")


# ---------------------------------------------------------------------------
# Parsing / validation
# ---------------------------------------------------------------------------


def parse_manifest(path: str) -> dict:
    """Load and validate a ``teams.yaml`` manifest.

    Raises :class:`ManifestError` with a path-qualified message, e.g.
    ``teams.finance.ldap_org_group: missing``.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except FileNotFoundError as exc:
        raise _err(path, "file not found") from exc
    except yaml.YAMLError as exc:
        raise _err(path, f"invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise _err(path, "expected a top-level mapping")
    _validate_manifest(data)
    return data


def _validate_manifest(data: dict) -> None:
    if "version" not in data:
        raise _err("version", "missing")
    if data["version"] != 2:
        raise _err("version", f"unsupported version {data['version']!r}; expected 2")

    allowed_top = {"version", "superset_groups", "teams"}
    for key in data:
        if key not in allowed_top:
            raise _err(key, f"unknown key (v1 key not allowed in version 2 manifests)")

    superset_groups = data.get("superset_groups") or []
    if not isinstance(superset_groups, list):
        raise _err("superset_groups", "expected a list")
    known_dns: dict[str, str] = {}
    for index, entry in enumerate(superset_groups):
        base = f"superset_groups[{index}]"
        if not isinstance(entry, dict):
            raise _err(base, "expected a mapping")
        for key in entry:
            if key not in ("group_dn", "role"):
                raise _err(f"{base}.{key}", "unknown key")
        dn = entry.get("group_dn")
        if not isinstance(dn, str) or not dn:
            raise _err(f"{base}.group_dn", "missing")
        _register_dn(known_dns, dn, f"{base}.group_dn")
        role = entry.get("role")
        if role not in VALID_ROLES:
            raise _err(f"{base}.role", f"invalid role {role!r}")

    teams = data.get("teams")
    if teams is None:
        teams = data["teams"] = {}
    if not isinstance(teams, dict):
        raise _err("teams", "expected a mapping of slug -> team spec")

    for slug, spec in teams.items():
        _validate_team(slug, spec, known_dns)


def _register_dn(known_dns: dict[str, str], dn: str, where: str) -> None:
    if dn in known_dns:
        raise _err(where, f"duplicate group DN (already declared at {known_dns[dn]})")
    known_dns[dn] = where


def _validate_team(slug: str, spec: object, known_dns: dict[str, str]) -> None:
    base = f"teams.{slug}"
    if not isinstance(spec, dict):
        raise _err(base, "expected a mapping")

    title = spec.get("title")
    if not isinstance(title, str) or not title:
        raise _err(f"{base}.title", "missing")

    org_dn = spec.get("ldap_org_group")
    if not isinstance(org_dn, str) or not org_dn:
        raise _err(f"{base}.ldap_org_group", "missing")
    _register_dn(known_dns, org_dn, f"{base}.ldap_org_group")

    # v1 keys are rejected outright (clean cutover).
    for key in ("role_groups", "default_workspace_role"):
        if key in spec:
            raise _err(f"{base}.{key}", f"v1 key not allowed in version 2 manifests")

    workspaces = spec.get("workspaces")
    if workspaces is not None:
        if not isinstance(workspaces, list):
            raise _err(f"{base}.workspaces", "expected a list of workspace slugs")
        for ws in workspaces:
            if not isinstance(ws, str) or not ws:
                raise _err(
                    f"{base}.workspaces", "expected a list of workspace slug strings"
                )


# ---------------------------------------------------------------------------
# Convergence
# ---------------------------------------------------------------------------


def _team_snapshot(team: Team) -> dict:
    """Best-effort ``ws_teams`` before/after snapshot for the audit trail."""
    return {
        "slug": team.slug,
        "title": team.title,
        "description": team.description,
        "default_workspace_role": team.default_workspace_role,
        "retire_policy": team.retire_policy,
    }


def _workspace_snapshot(workspace: Workspace) -> dict:
    """Best-effort ``ws_workspaces`` before/after snapshot for the audit trail."""
    return {
        "slug": workspace.slug,
        "title": workspace.title,
        "status": workspace.status,
        "team_id": workspace.team_id,
    }


def _mapping_snapshot(mapping: LdapGroupMap) -> dict:
    """Best-effort ``ws_ldap_group_map`` snapshot for the audit trail."""
    return {
        "group_dn": mapping.group_dn,
        "team_slug": mapping.team_slug,
        "workspace_slug": mapping.workspace_slug,
        "role": mapping.role,
    }


def _audit_mapping_upsert(group_dn: str, **kwargs) -> LdapGroupMap:
    """Upsert a mapping row and audit it (before = prior state, if any)."""
    existing = LdapGroupMapDAO.get(group_dn)
    mapping, _created = LdapGroupMapDAO.upsert(group_dn, **kwargs)
    AuditLogDAO.record(
        "mapping_upserted",
        entity_type="ldap_group_map",
        entity_id=mapping.id,
        before=_mapping_snapshot(existing) if existing is not None else None,
        after=_mapping_snapshot(mapping),
    )
    return mapping


def converge_teams(
    manifest: dict,
    *,
    session,
    dry_run: bool,
    confirm: bool = False,
) -> list[dict]:
    """Reconcile the database to the manifest; return change records.

    Each record is ``{"action": ..., "detail": ...}`` with action one of
    ``created`` / ``updated`` / ``retired`` / ``workspace_created`` /
    ``mapping_upserted`` / ``mapping_deleted``. Retirements blocked on
    confirmation carry ``confirm_required: True``.

    With ``dry_run=True`` no writes happen (and no audit rows are written);
    the planned records are still returned. ``confirm`` permits hard-deleting
    teams whose stored ``retire_policy`` is ``"delete"`` (default policy:
    detach workspaces, then delete).

    Every applied mutation writes an ``AuditLogDAO`` row (``team.created`` /
    ``team.updated`` / ``team.retired`` / ``workspace_created`` /
    ``mapping_upserted`` / ``mapping_deleted``) with best-effort before/after
    snapshots, per spec §6 step 6 and §10. Omitting ``description`` or
    ``default_workspace_role`` from a team spec converges the stored field to
    ``None`` (the manifest is the single source of truth).
    """
    records: list[dict] = []
    declared = manifest.get("teams") or {}
    known_dns: set[str] = set()

    for slug, spec in declared.items():
        team = TeamDAO.get_by_slug(slug)
        if team is None:
            if not dry_run:
                team = TeamDAO.create(
                    slug=slug,
                    title=spec["title"],
                    description=spec.get("description"),
                    default_workspace_role=spec.get("default_workspace_role"),
                )
                AuditLogDAO.record(
                    "team.created",
                    entity_type="team",
                    entity_id=team.id,
                    after=_team_snapshot(team),
                )
            records.append({"action": "created", "detail": f"team {slug}"})
        else:
            changes = _team_changes(spec, team)
            if changes:
                if not dry_run:
                    before = _team_snapshot(team)
                    # An omitted field is a clear: the manifest is the single
                    # source of truth, so dropping ``description`` or
                    # ``default_workspace_role`` must converge them to None
                    # (``title`` stays required and is never cleared).
                    clear = set()
                    if "default_workspace_role" not in spec:
                        clear.add("default_workspace_role")
                    if "description" not in spec:
                        clear.add("description")
                    TeamDAO.update(
                        team,
                        title=spec["title"],
                        description=spec.get("description"),
                        default_workspace_role=spec.get("default_workspace_role"),
                        clear=clear or None,
                    )
                    AuditLogDAO.record(
                        "team.updated",
                        entity_type="team",
                        entity_id=team.id,
                        before=before,
                        after=_team_snapshot(team),
                    )
                records.append(
                    {"action": "updated", "detail": f"team {slug}: {', '.join(changes)}"}
                )

        for ws_slug in spec.get("workspaces") or []:
            if WorkspaceDAO.get_by_slug(ws_slug) is None:
                if not dry_run:
                    workspace = WorkspaceDAO.create(
                        slug=ws_slug, title=ws_slug, team_id=team.id
                    )
                    AuditLogDAO.record(
                        "workspace_created",
                        entity_type="workspace",
                        entity_id=workspace.id,
                        after=_workspace_snapshot(workspace),
                    )
                records.append(
                    {
                        "action": "workspace_created",
                        "detail": f"workspace {ws_slug} (team {slug})",
                    }
                )

        org_dn = spec["ldap_org_group"]
        known_dns.add(org_dn)
        if _mapping_changed(org_dn, team_slug=slug):
            if not dry_run:
                _audit_mapping_upsert(org_dn, team_slug=slug)
            records.append(
                {"action": "mapping_upserted", "detail": f"{org_dn} -> team {slug}"}
            )

    for entry in manifest.get("superset_groups") or []:
        dn = entry["group_dn"]
        known_dns.add(dn)
        if _mapping_changed(dn, role=entry["role"]):
            if not dry_run:
                _audit_mapping_upsert(dn, role=entry["role"])
            records.append(
                {
                    "action": "mapping_upserted",
                    "detail": f"{dn} -> role {entry['role']}",
                }
            )

    for team in TeamDAO.list():
        if team.slug in declared:
            continue
        if team.retire_policy == "delete":
            if not confirm:
                records.append(
                    {
                        "action": "retired",
                        "detail": (
                            f"team {team.slug}: hard-delete policy requires --confirm"
                        ),
                        "confirm_required": True,
                    }
                )
                continue
            policy = "deleted (hard)"
        else:
            policy = "detached"
        attached = (
            session.query(Workspace).filter(Workspace.team_id == team.id).all()
        )
        detached = [ws.slug for ws in attached]
        before = _team_snapshot(team)
        team_id = team.id
        if not dry_run:
            for ws in attached:
                ws.team_id = None
            session.commit()
            TeamDAO.delete(team)
            AuditLogDAO.record(
                "team.retired",
                entity_type="team",
                entity_id=team_id,
                before=before,
                after={"policy": policy, "detached_workspaces": detached},
            )
        detail = f"team {team.slug} retired ({policy})"
        if detached:
            detail += f": workspaces detached [{', '.join(detached)}]"
        records.append({"action": "retired", "detail": detail})

    stale = [m for m in LdapGroupMapDAO.list_all() if m.group_dn not in known_dns]
    for mapping in stale:
        records.append({"action": "mapping_deleted", "detail": mapping.group_dn})
    if not dry_run and stale:
        for mapping in stale:
            AuditLogDAO.record(
                "mapping_deleted",
                entity_type="ldap_group_map",
                entity_id=mapping.id,
                before=_mapping_snapshot(mapping),
            )
        LdapGroupMapDAO.delete_missing(known_dns)

    return records


def _mapping_changed(
    group_dn: str,
    *,
    team_slug: str | None = None,
    workspace_slug: str | None = None,
    role: str | None = None,
) -> bool:
    """True when the mapping row is missing or differs from the desired state."""
    existing = LdapGroupMapDAO.get(group_dn)
    if existing is None:
        return True
    return not (
        existing.team_slug == team_slug
        and existing.workspace_slug == workspace_slug
        and existing.role == role
    )


def _team_changes(spec: dict, team: Team) -> list[str]:
    changes: list[str] = []
    if spec["title"] != team.title:
        changes.append(f"title {team.title!r} -> {spec['title']!r}")
    if spec.get("description") != team.description:
        changes.append(
            f"description {team.description!r} -> {spec.get('description')!r}"
        )
    if spec.get("default_workspace_role") != team.default_workspace_role:
        changes.append(
            f"default_workspace_role {team.default_workspace_role!r} "
            f"-> {spec.get('default_workspace_role')!r}"
        )
    return changes


# ---------------------------------------------------------------------------
# Drift
# ---------------------------------------------------------------------------


def _declared_dns(manifest: dict) -> set[str]:
    dns: set[str] = set()
    for spec in (manifest.get("teams") or {}).values():
        dns.add(spec["ldap_org_group"])
    for entry in manifest.get("superset_groups") or []:
        dns.add(entry["group_dn"])
    return dns


def drift_report(manifest: dict, *, session) -> list[str]:
    """Describe the drift between the database and the manifest."""
    lines: list[str] = []
    declared = manifest.get("teams") or {}

    for team in session.query(Team).order_by(Team.slug).all():
        if team.slug not in declared:
            lines.append(
                f"team {team.slug} exists in the database but is not declared "
                "in the manifest"
            )

    for ws in session.query(Workspace).order_by(Workspace.slug).all():
        if ws.team_id is None:
            lines.append(f"workspace {ws.slug} has no team")

    known = _declared_dns(manifest)
    for mapping in (
        session.query(LdapGroupMap)
        .order_by(LdapGroupMap.group_dn)
        .all()
    ):
        if mapping.group_dn not in known:
            lines.append(
                f"ldap group {mapping.group_dn} is mapped in the database but "
                "not referenced by the manifest"
            )

    return lines


__all__ = [
    "ManifestError",
    "converge_teams",
    "drift_report",
    "parse_manifest",
]
