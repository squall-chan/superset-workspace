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

"""LDAP directory client for the Workspaces extension.

Thin wrapper over ``ldap3``: settings are read from the host Flask config
(``AUTH_LDAP_*`` keys, mirroring FAB's own LDAP configuration), binding is
explicit (:meth:`LDAPClient.bind`) and every directory failure surfaces as
:class:`LDAPError` — never a raw ``ldap3`` exception.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class LDAPError(Exception):
    """LDAP configuration, bind or search failure."""


@dataclass
class LDAPSettings:
    """Directory connection settings (host config or CLI overrides)."""

    server: str
    username_format: str | None = None
    search_base: str | None = None
    uid_field: str = "uid"
    bind_user: str | None = None
    bind_password: str | None = None
    use_tls: bool = False

    @classmethod
    def from_config(cls, config: dict[str, Any] | None = None) -> "LDAPSettings":
        """Build settings from Flask config keys (``current_app.config`` when
        ``config`` is None).

        Raises :class:`LDAPError` when ``AUTH_LDAP_SERVER`` is missing.
        """
        if config is None:
            from flask import current_app

            config = current_app.config
        server = config.get("AUTH_LDAP_SERVER")
        if not server:
            raise LDAPError("AUTH_LDAP_SERVER is not configured")
        return cls(
            server=server,
            username_format=config.get("AUTH_LDAP_USERNAME_FORMAT"),
            search_base=config.get("AUTH_LDAP_SEARCH"),
            uid_field=config.get("AUTH_LDAP_UID_FIELD") or "uid",
            bind_user=config.get("AUTH_LDAP_BIND_USER"),
            bind_password=config.get("AUTH_LDAP_BIND_PASSWORD"),
            use_tls=bool(config.get("AUTH_LDAP_USE_TLS", False)),
        )


@dataclass
class LdapUser:
    """One directory user as seen by the sync engine."""

    uid: str
    member_of: list[str] = field(default_factory=list)


def _attr_values(entry: Any, name: str) -> list[str]:
    """All values of ``name`` on an ldap3 entry (multi-valued safe)."""
    try:
        attr = entry[name]
    except (KeyError, TypeError, IndexError):
        return []
    values = getattr(attr, "values", None)
    if values:
        return [str(value) for value in values]
    value = getattr(attr, "value", None)
    if value is None:
        return []
    return [str(value)]


class LDAPClient:
    """A bound connection to the directory (lazy; call :meth:`bind`)."""

    def __init__(self, settings: LDAPSettings):
        self.settings = settings
        self._conn = None

    def bind(self) -> None:
        """Connect and (optionally) bind with the service credentials.

        Raises :class:`LDAPError` with the underlying message on failure.
        """
        from ldap3 import Connection, Server

        server = Server(self.settings.server)
        try:
            conn = Connection(
                server,
                user=self.settings.bind_user or None,
                password=self.settings.bind_password or None,
                auto_bind=False,
            )
            conn.open()
            if self.settings.use_tls:
                conn.start_tls()
            if not conn.bind():
                raise LDAPError(
                    f"bind refused: {conn.last_error or 'no result available'}"
                )
            self._conn = conn
        except LDAPError:
            self.close()
            raise
        except Exception as exc:  # noqa: BLE001 - surface any ldap3 failure
            self.close()
            raise LDAPError(f"bind failed: {exc}") from exc

    def list_users(self) -> list[LdapUser]:
        """Every user under ``search_base`` (filter ``(<uid_field>=*)``).

        Requests ``[uid_field, "memberOf"]``; users without a uid value are
        skipped. Raises :class:`LDAPError` on search failure.
        """
        if self._conn is None:
            self.bind()
        if not self.settings.search_base:
            raise LDAPError(
                "LDAP search base is not configured (AUTH_LDAP_SEARCH)"
            )
        try:
            self._conn.search(
                self.settings.search_base,
                f"({self.settings.uid_field}=*)",
                attributes=[self.settings.uid_field, "memberOf"],
            )
        except Exception as exc:  # noqa: BLE001 - fail loud, never mask
            raise LDAPError(f"search failed: {exc}") from exc
        users: list[LdapUser] = []
        for entry in self._conn.entries:
            uids = _attr_values(entry, self.settings.uid_field)
            if not uids:
                continue
            users.append(
                LdapUser(uid=uids[0], member_of=_attr_values(entry, "memberOf"))
            )
        return users

    def user_groups(self, uid: str) -> list[str]:
        """``memberOf`` DNs of one user (empty when the user is not found)."""
        if self._conn is None:
            self.bind()
        if not self.settings.search_base:
            raise LDAPError(
                "LDAP search base is not configured (AUTH_LDAP_SEARCH)"
            )
        try:
            self._conn.search(
                self.settings.search_base,
                f"({self.settings.uid_field}={uid})",
                attributes=["memberOf"],
            )
        except Exception as exc:  # noqa: BLE001 - fail loud, never mask
            raise LDAPError(f"search failed: {exc}") from exc
        if not self._conn.entries:
            return []
        return _attr_values(self._conn.entries[0], "memberOf")

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.unbind()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
            self._conn = None


__all__ = [
    "LDAPClient",
    "LDAPError",
    "LDAPSettings",
    "LdapUser",
]
