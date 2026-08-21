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

"""superset-ws command line interface."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

import click

from enterprise.workspaces.daos import TeamDAO, WorkspaceDAO, set_session_factory
from enterprise.workspaces.ldap import LDAPError, LDAPSettings
from enterprise.workspaces.manifest import (
    ManifestError,
    converge_teams,
    drift_report,
    parse_manifest,
)
from enterprise.workspaces.models import Workspace
from enterprise.workspaces.sync import run_ldap_sync
from superset_ws.client import ApiError, RestClient
from superset_ws.migrate import run_migrations

#: Base path of the Workspaces extension API inside the Superset host.
EXTENSION_API_BASE = "/extensions/enterprise/workspaces"


class ClientContext:
    """Shared state for CLI commands."""

    def __init__(self, url: str | None, token: str | None) -> None:
        self.base_url = url.rstrip("/") if url else ""
        self.token = token

    @property
    def client(self) -> RestClient:
        if not self.base_url:
            raise click.ClickException(
                "No Superset URL configured: pass --url or set SUPERSET_WS_URL"
            )
        return RestClient(self.base_url, self.token)


@click.group()
@click.option("--url", envvar="SUPERSET_WS_URL", help="Superset base URL, e.g. https://superset.example.com")
@click.option("--token", envvar="SUPERSET_WS_TOKEN", help="Workspaces API token (wsk_...)")
@click.pass_context
def main(ctx: click.Context, url: str | None, token: str | None) -> None:
    """Manage Superset workspaces, user access and assets as code."""
    ctx.obj = ClientContext(url, token)


# ---------------------------------------------------------------------------
# migrate
# ---------------------------------------------------------------------------


@main.command()
@click.option(
    "-x", "db_url",
    envvar="SUPERSET_WS_DATABASE_URI",
    help="Metadata database URL, e.g. postgresql://superset:superset@db:5432/superset",
)
def migrate(db_url: str | None) -> None:
    """Apply the extension's database migrations (ws_* tables)."""
    try:
        run_migrations(db_url)
    except Exception as exc:  # noqa: BLE001 - surface all migration failures
        raise click.ClickException(f"Migration failed: {exc}") from exc
    click.secho("Database schema is up to date.", fg="green")


# ---------------------------------------------------------------------------
# workspaces
# ---------------------------------------------------------------------------


@main.group()
def workspaces() -> None:
    """Manage workspaces."""


@workspaces.command("list")
@click.option("--status", type=click.Choice(["active", "hibernated"]), help="Filter by status")
@click.pass_obj
def list_workspaces(ctx: ClientContext, status: str | None) -> None:
    """List workspaces."""
    try:
        response = ctx.client.get(f"{EXTENSION_API_BASE}/", {"status": status} if status else None)
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    for ws in response.get("result", []):
        click.echo(f"{ws['slug']:<24} {ws['status']:<12} {ws['title']}")


@workspaces.command("create")
@click.argument("slug")
@click.option("--title", required=True, help="Workspace title")
@click.option("--description", help="Workspace description")
@click.option("--status", type=click.Choice(["active", "hibernated"]), default="active")
@click.pass_obj
def create_workspace(
    ctx: ClientContext, slug: str, title: str, description: str | None, status: str
) -> None:
    """Create a workspace."""
    payload = {"slug": slug, "title": title, "status": status}
    if description:
        payload["description"] = description
    try:
        response = ctx.client.post(f"{EXTENSION_API_BASE}/", payload)
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.secho(
        f"Created workspace {response['result']['slug']} "
        f"(id={response['result']['id']})",
        fg="green",
    )


@workspaces.command("get")
@click.argument("slug")
@click.pass_obj
def get_workspace(ctx: ClientContext, slug: str) -> None:
    """Show a workspace by slug."""
    try:
        response = ctx.client.get(f"{EXTENSION_API_BASE}/{slug}")
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.echo(json.dumps(response.get("result", response), indent=2, default=str))


@workspaces.command("hibernate")
@click.argument("slug")
@click.pass_obj
def hibernate_workspace(ctx: ClientContext, slug: str) -> None:
    """Hibernate a workspace (rejects new traffic)."""
    try:
        response = ctx.client.patch(f"{EXTENSION_API_BASE}/{slug}", {"status": "hibernated"})
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.secho(f"Hibernated {slug}", fg="green")


@workspaces.command("activate")
@click.argument("slug")
@click.pass_obj
def activate_workspace(ctx: ClientContext, slug: str) -> None:
    """Reactivate a hibernated workspace."""
    try:
        response = ctx.client.patch(f"{EXTENSION_API_BASE}/{slug}", {"status": "active"})
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.secho(f"Activated {slug}", fg="green")


@workspaces.command("delete")
@click.argument("slug")
@click.confirmation_option(prompt="Delete workspace? This cascades memberships and asset links")
@click.pass_obj
def delete_workspace(ctx: ClientContext, slug: str) -> None:
    """Delete a workspace."""
    try:
        ctx.client.delete(f"{EXTENSION_API_BASE}/{slug}")
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.secho(f"Deleted {slug}", fg="green")


# ---------------------------------------------------------------------------
# members
# ---------------------------------------------------------------------------

ROLE_NAMES = ("viewer", "editor", "admin")


@main.group()
def members() -> None:
    """Manage workspace members and their roles."""


@members.command("list")
@click.argument("workspace_slug")
@click.pass_obj
def list_members(ctx: ClientContext, workspace_slug: str) -> None:
    """List members of a workspace."""
    try:
        response = ctx.client.get(
            f"{EXTENSION_API_BASE}/members", {"workspace_slug": workspace_slug}
        )
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    for member in response.get("result", []):
        click.echo(
            f"{member.get('username') or member['id']:<24} "
            f"{member.get('email') or '-':<32} {member['role']}"
        )


@members.command("add")
@click.argument("workspace_slug")
@click.argument("username")
@click.option("--role", type=click.Choice(ROLE_NAMES), default="viewer", help="Role to grant")
@click.pass_obj
def add_member(ctx: ClientContext, workspace_slug: str, username: str, role: str) -> None:
    """Add a user to a workspace (idempotent; syncs the derived FAB role)."""
    try:
        response = ctx.client.post(
            f"{EXTENSION_API_BASE}/members",
            {"workspace_slug": workspace_slug, "username": username, "role": role},
        )
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    member = response.get("result", {})
    click.secho(
        f"Added {username} to {workspace_slug} as {member.get('role', role)} "
        f"(membership id={member.get('id')})",
        fg="green",
    )


@members.command("role")
@click.argument("membership_id", type=int)
@click.argument("role", type=click.Choice(ROLE_NAMES))
@click.pass_obj
def set_member_role(ctx: ClientContext, membership_id: int, role: str) -> None:
    """Set a member's role (swaps the derived FAB role)."""
    try:
        ctx.client.patch(f"{EXTENSION_API_BASE}/members/{membership_id}", {"role": role})
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.secho(f"Membership {membership_id} role set to {role}", fg="green")


@members.command("remove")
@click.argument("membership_id", type=int)
@click.confirmation_option(prompt="Remove membership? This revokes the derived FAB role")
@click.pass_obj
def remove_member(ctx: ClientContext, membership_id: int) -> None:
    """Remove a member (revokes the derived FAB role)."""
    try:
        ctx.client.delete(f"{EXTENSION_API_BASE}/members/{membership_id}")
    except ApiError as exc:
        raise click.ClickException(f"API error: {exc}") from exc
    click.secho(f"Removed membership {membership_id}", fg="green")


# ---------------------------------------------------------------------------
# teams / groups (DB-direct, teams.yaml convergence)
# ---------------------------------------------------------------------------


def _connect(db_url: str):
    """Open a DB session for the metadata database (migrate-style, DB-direct)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(db_url)
    session = sessionmaker(bind=engine)()
    set_session_factory(lambda: session)
    return session, engine


def _close_db(session, engine) -> None:
    set_session_factory(None)
    session.close()
    engine.dispose()


def _require_db_url(db_url: str | None) -> str:
    if not db_url:
        raise click.ClickException(
            "No database URL configured: pass --db-url or set SUPERSET_WS_DATABASE_URI"
        )
    return db_url


def _load_manifest(manifest_file: str) -> dict:
    try:
        return parse_manifest(manifest_file)
    except ManifestError as exc:
        raise click.ClickException(str(exc)) from exc


@main.group()
def teams() -> None:
    """Manage teams declared in teams.yaml."""


@teams.command("apply")
@click.option(
    "--file",
    "manifest_file",
    default="teams.yaml",
    show_default=True,
    help="Path to the teams.yaml manifest",
)
@click.option(
    "--db-url",
    envvar="SUPERSET_WS_DATABASE_URI",
    help="Metadata database URL (defaults to SUPERSET_WS_DATABASE_URI)",
)
@click.option(
    "--apply",
    is_flag=True,
    help="Apply the changes (default is a dry run with no writes)",
)
@click.option(
    "--confirm",
    is_flag=True,
    help="Allow hard-delete team retirement (retire_policy: delete)",
)
def teams_apply(
    manifest_file: str, db_url: str | None, apply: bool, confirm: bool
) -> None:
    """Converge teams, workspaces and LDAP group mappings to teams.yaml."""
    manifest = _load_manifest(manifest_file)
    session, engine = _connect(_require_db_url(db_url))
    try:
        try:
            records = converge_teams(
                manifest, session=session, dry_run=not apply, confirm=confirm
            )
        except Exception as exc:  # noqa: BLE001 - surface DB errors cleanly
            raise click.ClickException(f"Teams convergence failed: {exc}") from exc
    finally:
        _close_db(session, engine)
    for record in records:
        line = f"[{record['action']}] {record['detail']}"
        if record.get("confirm_required"):
            click.secho(line, fg="yellow")
        else:
            click.echo(line)
    if not apply:
        click.echo("dry run - no changes applied")
    elif not records:
        click.echo("no changes")


@teams.command("bootstrap")
@click.option("--team", "team_slug", required=True, help="Team slug to attach to")
@click.option(
    "--db-url",
    envvar="SUPERSET_WS_DATABASE_URI",
    help="Metadata database URL (defaults to SUPERSET_WS_DATABASE_URI)",
)
def teams_bootstrap(team_slug: str, db_url: str | None) -> None:
    """Attach every teamless workspace to the given team."""
    session, engine = _connect(_require_db_url(db_url))
    teamless = []
    try:
        team = TeamDAO.get_by_slug(team_slug)
        if team is None:
            raise click.ClickException(f"Team {team_slug!r} not found in the database")
        teamless = (
            session.query(Workspace)
            .filter(Workspace.team_id.is_(None))
            .order_by(Workspace.slug)
            .all()
        )
        for workspace in teamless:
            workspace.team_id = team.id
        session.commit()
        slugs = ", ".join(ws.slug for ws in teamless)
    finally:
        _close_db(session, engine)
    if not teamless:
        click.echo("no teamless workspaces")
        return
    click.secho(f"Attached {len(teamless)} workspace(s) to {team_slug}: {slugs}", fg="green")


@main.group()
def groups() -> None:
    """Inspect LDAP group mappings."""


@groups.command("check")
@click.option(
    "--file",
    "manifest_file",
    default="teams.yaml",
    show_default=True,
    help="Path to the teams.yaml manifest",
)
@click.option(
    "--db-url",
    envvar="SUPERSET_WS_DATABASE_URI",
    help="Metadata database URL (defaults to SUPERSET_WS_DATABASE_URI)",
)
def groups_check(manifest_file: str, db_url: str | None) -> None:
    """Report drift between the manifest and the database."""
    manifest = _load_manifest(manifest_file)
    session, engine = _connect(_require_db_url(db_url))
    try:
        lines = drift_report(manifest, session=session)
    finally:
        _close_db(session, engine)
    if not lines:
        click.secho("no drift", fg="green")
        return
    for line in lines:
        click.echo(line)


def _fail(msg: str) -> None:
    click.secho(msg, fg="yellow")
    sys.exit(0)


# ---------------------------------------------------------------------------
# ldap-sync
# ---------------------------------------------------------------------------


def _build_ldap_settings(
    *,
    ldap_server: str | None,
    ldap_search_base: str | None,
    ldap_bind_user: str | None,
    ldap_bind_password: str | None,
    ldap_username_format: str | None,
) -> LDAPSettings:
    """LDAP settings from CLI overrides, falling back to the host config."""
    overrides = {
        "server": ldap_server,
        "search_base": ldap_search_base,
        "bind_user": ldap_bind_user,
        "bind_password": ldap_bind_password,
        "username_format": ldap_username_format,
    }
    provided = {key: value for key, value in overrides.items() if value is not None}
    if not provided:
        try:
            return LDAPSettings.from_config()
        except (LDAPError, RuntimeError) as exc:
            raise click.ClickException(
                f"No LDAP configuration found: {exc}"
            ) from exc
    base: LDAPSettings | None = None
    try:
        base = LDAPSettings.from_config()
    except (LDAPError, RuntimeError):
        base = None
    values = asdict(base) if base is not None else {}
    values.update(provided)
    return LDAPSettings(**values)


def _print_ldap_report(report: dict, *, applied: bool) -> None:
    click.echo(f"users seen: {report.get('users_seen', 0)}")
    for key in ("created", "updated", "revoked", "deactivated", "user_missing"):
        click.echo(f"{key}: {report.get(key, 0)}")
    for err in report.get("errors", []):
        click.secho(f"error: {err}", fg="yellow")
    if applied:
        click.secho("ldap sync complete", fg="green")
    else:
        click.echo("dry run - no changes applied")


@main.command("ldap-sync")
@click.option(
    "--db-url",
    envvar="SUPERSET_WS_DATABASE_URI",
    help="Metadata database URL (defaults to SUPERSET_WS_DATABASE_URI)",
)
@click.option("--ldap-server", help="LDAP server URL (overrides AUTH_LDAP_SERVER)")
@click.option(
    "--ldap-search-base", help="LDAP search base (overrides AUTH_LDAP_SEARCH)"
)
@click.option(
    "--ldap-bind-user", help="LDAP bind user (overrides AUTH_LDAP_BIND_USER)"
)
@click.option(
    "--ldap-bind-password",
    help="LDAP bind password (overrides AUTH_LDAP_BIND_PASSWORD)",
)
@click.option(
    "--ldap-username-format",
    help="LDAP username format (overrides AUTH_LDAP_USERNAME_FORMAT)",
)
@click.option(
    "--apply",
    is_flag=True,
    help="Apply the sync (default is a dry run with no writes)",
)
def ldap_sync(
    db_url: str | None,
    ldap_server: str | None,
    ldap_search_base: str | None,
    ldap_bind_user: str | None,
    ldap_bind_password: str | None,
    ldap_username_format: str | None,
    apply: bool,
) -> None:
    """Reconcile team/workspace memberships from LDAP group memberships."""
    settings = _build_ldap_settings(
        ldap_server=ldap_server,
        ldap_search_base=ldap_search_base,
        ldap_bind_user=ldap_bind_user,
        ldap_bind_password=ldap_bind_password,
        ldap_username_format=ldap_username_format,
    )
    session, engine = _connect(_require_db_url(db_url))
    try:
        try:
            report = run_ldap_sync(session=session, dry_run=not apply, settings=settings)
        except Exception as exc:  # noqa: BLE001 - surface DB errors cleanly
            raise click.ClickException(f"LDAP sync failed: {exc}") from exc
    finally:
        _close_db(session, engine)
    _print_ldap_report(report, applied=apply)


def main_entry() -> None:
    """Entry point wrapper (kept for symmetry with pytest/click testing)."""
    main()


if __name__ == "__main__":
    main()
