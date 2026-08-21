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
Workspace context resolution.

The reverse proxy rewrites ``/workspaces/{slug}/...`` to ``/...`` and adds the
``X-Workspace`` header. This resolver turns that header into the resolved
:class:`Workspace` (stored on ``flask.g.workspace``) and fails closed:

* unknown slug            -> 404
* hibernated workspace    -> 409 (reject traffic until un-hibernated)
* invalid slug characters -> 400 (defense against header injection)

Resolved rows are cached (default: in-memory TTL cache; production may inject
a Redis-backed cache) so the hot path is a cache lookup, not a query.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Protocol

from flask import g, request

from enterprise.workspaces.daos import WorkspaceDAO
from enterprise.workspaces.models import SLUG_PATTERN, Workspace, WorkspaceStatus

WORKSPACE_HEADER = "X-Workspace"

#: Attribute name on ``flask.g`` holding the resolved workspace.
G_ATTRIBUTE = "workspace"


class Cache(Protocol):
    """Minimal cache interface (in-memory TTL now, Redis later)."""

    def get(self, key: str) -> Any | None: ...

    def set(self, key: str, value: Any, ttl: int | None = None) -> None: ...

    def delete(self, key: str) -> None: ...


class TTLCache:
    """Thread-safe in-memory TTL cache used as the default backend."""

    def __init__(self, default_ttl: int = 60) -> None:
        self._default_ttl = default_ttl
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires, value = item
            if time.monotonic() > expires:
                self._data.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        with self._lock:
            self._data[key] = (
                time.monotonic() + (ttl if ttl is not None else self._default_ttl),
                value,
            )

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        """Drop every cached entry (tests call this between app rebuilds)."""
        with self._lock:
            self._data.clear()


class WorkspaceContextError(Exception):
    """Raised when the workspace context is invalid or forbidden."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class WorkspaceContextResolver:
    """Resolves the ``X-Workspace`` header to a :class:`Workspace`."""

    def __init__(self, cache: Cache | None = None) -> None:
        self._cache: Cache | None = cache if cache is not None else TTLCache()

    # -- pure logic (unit-testable without Flask) -------------------------

    def resolve_from_slug(self, slug: str) -> Workspace | None:
        """Resolve a slug to a Workspace, raising on invalid/hibernated input.

        Returns ``None`` only for a missing header (no workspace context).
        """
        if slug is None:
            return None
        if not isinstance(slug, str) or not re.match(SLUG_PATTERN, slug):
            raise WorkspaceContextError(
                400, f"Invalid workspace slug: {slug!r}"
            )
        cache_key = self._cache_key(slug)
        if self._cache is not None:
            cached = self._cache.get(cache_key)
            if cached is not None:
                workspace = WorkspaceDAO.get(cached)
            else:
                workspace = WorkspaceDAO.get_by_slug(slug)
                if workspace is not None and self._cache is not None:
                    # Cache the id, never the ORM instance: the host expires
                    # its session after every request, and a cached detached
                    # instance would fail attribute access on the next hit.
                    self._cache.set(cache_key, workspace.id)
        else:
            workspace = WorkspaceDAO.get_by_slug(slug)
        if workspace is None:
            raise WorkspaceContextError(404, f"Workspace not found: {slug}")
        if workspace.status == WorkspaceStatus.HIBERNATED:
            raise WorkspaceContextError(
                409, f"Workspace is hibernated: {slug}"
            )
        return workspace

    @staticmethod
    def _cache_key(slug: str) -> str:
        return f"ws:slug:{slug}"

    def invalidate(self, slug: str) -> None:
        """Drop a cached workspace row (call after workspace updates)."""
        if self._cache is not None:
            self._cache.delete(self._cache_key(slug))

    # -- Flask glue ---------------------------------------------------------

    def before_request(self) -> None:
        """Flask ``before_request`` hook: populates ``g.workspace``.

        Requests without the ``X-Workspace`` header run in picker mode
        (``g.workspace is None``); workspace-scoped requests fail closed.
        """
        slug = request.headers.get(WORKSPACE_HEADER)
        if not slug:
            g.workspace = None
            return
        g.workspace = self.resolve_from_slug(slug)


#: Module-level default resolver, configured once at extension startup.
resolver = WorkspaceContextResolver()


def current_workspace() -> Workspace | None:
    """Resolved workspace for the current request, if any."""
    return getattr(g, G_ATTRIBUTE, None)


__all__ = [
    "Cache",
    "G_ATTRIBUTE",
    "TTLCache",
    "WORKSPACE_HEADER",
    "WorkspaceContextError",
    "WorkspaceContextResolver",
    "current_workspace",
    "resolver",
]
