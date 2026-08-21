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

"""Full-page Workspaces console (Phase 1.5).

Serves a standalone HTML shell at ``GET /workspaces/``; the React bundle is
served by *this* extension at ``/extensions/enterprise/workspaces/console.js``
(and ``console.css``), authentication-only (any logged-in user — including
LDAP-provisioned users holding only FAB's ``Public`` role).

The host's generic extension static endpoint (``/api/v1/extensions/...``) is
``@protect()``-gated on the ``Extensions`` permission, which ``Public`` lacks,
so serving the assets from the extension itself is what keeps the picker
renderable for every authenticated user. Asset bytes are read from the loaded
extension's ``frontend`` mapping (``superset.extensions.utils.get_extensions``)
or, failing that, deterministically from the ``.supx`` bundle file. No host
SPA, no Module Federation, no ``window.superset``.
"""

from __future__ import annotations

import os
import traceback
import zipfile
from pathlib import Path

CONSOLE_ASSET_URL = "/extensions/enterprise/workspaces/console.js"

CONSOLE_CSS_URL = "/extensions/enterprise/workspaces/console.css"

_ASSET_MIMETYPES = {
    "console.js": "text/javascript",
    "console.css": "text/css",
}

#: Static per bundle — read once, then served from memory.
_ASSET_CACHE: dict[str, bytes] = {}

_BUNDLE_CANDIDATES = (
    Path("/app/extensions/workspaces-0.1.0.supx"),
    Path("/app/extensions/workspaces.supx"),
)

_CONSOLE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Workspaces</title>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<style>
  html, body { margin: 0; padding: 0; }
  #root { min-height: 100vh; }
</style>
</head>
<body>
<div id="root"></div>
<link rel="stylesheet" href="{{ console_css_url }}"/>
<script {% if csp_nonce is defined %}nonce="{{ csp_nonce() }}"{% endif %} src="{{ console_asset_url }}"></script>
</body>
</html>
"""


def _page():
    """Console HTML shell (module-level so re-registration stays idempotent)."""
    from flask import Response, render_template_string

    return Response(
        render_template_string(
            _CONSOLE_HTML,
            console_asset_url=CONSOLE_ASSET_URL,
            console_css_url=CONSOLE_CSS_URL,
        ),
        mimetype="text/html",
    )


def _login_required(view, *, json_401: bool = False):
    """FAB-4 ``login_required`` equivalent (FAB 5.6 removed it).

    The host populates ``g.user`` during its before-request handling;
    anonymous visitors are redirected to the host login page. With
    ``json_401=True`` (asset/API routes) anonymous callers instead get a
    JSON 401 mirroring ``workspaces.py``'s auth-only gate.
    """
    from functools import wraps

    from flask import g, jsonify, redirect, request

    @wraps(view)
    def _wrapped(*args, **kwargs):
        user = getattr(g, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            if json_401:
                return jsonify(message="Authentication required"), 401
            return redirect(request.url_root + "login/")
        return view(*args, **kwargs)

    return _wrapped


def _read_loaded_frontend(filename: str) -> bytes | None:
    """Read an asset from the loaded extension's ``frontend`` mapping.

    The host's discovery stores frontend files keyed by the path matched by
    its frontend regex; accept both the bare filename and the
    ``frontend/dist/<name>`` relative path. Fail-soft: the host may not be
    present (tests) or may restructure internals.
    """
    try:
        from superset.extensions.utils import get_extensions
    except Exception:  # noqa: BLE001 - host module not importable
        return None
    try:
        for ext in get_extensions():
            frontend = getattr(ext, "frontend", None)
            if not isinstance(frontend, dict):
                continue
            for key in (filename, f"frontend/dist/{filename}"):
                data = frontend.get(key)
                if isinstance(data, (bytes, bytearray)):
                    return bytes(data)
    except Exception:  # noqa: BLE001 - never break the console page
        return None
    return None


def _find_bundle_path() -> Path | None:
    """Locate the ``.supx`` bundle file (deterministic zip fallback)."""
    try:
        from superset.extensions.utils import get_extensions
    except Exception:  # noqa: BLE001
        pass
    else:
        try:
            for ext in get_extensions():
                path = getattr(ext, "source_base_path", None) or getattr(
                    ext, "source_path", None
                )
                if path and Path(path).is_file():
                    return Path(path)
        except Exception:  # noqa: BLE001 - never break the console page
            pass
    env_path = os.environ.get("WORKSPACES_BUNDLE")
    if env_path:
        path = Path(env_path)
        if path.is_file():
            return path
    for candidate in _BUNDLE_CANDIDATES:
        if candidate.is_file():
            return candidate
    extensions_dir = Path("/app/extensions")
    if extensions_dir.is_dir():
        bundles = sorted(extensions_dir.glob("*.supx"))
        if bundles:
            return bundles[0]
    return None


def _read_bundle_entry(filename: str) -> bytes | None:
    """Read ``frontend/dist/<filename>`` out of the ``.supx`` zip."""
    path = _find_bundle_path()
    if path is None:
        return None
    try:
        with zipfile.ZipFile(path) as bundle:
            for entry in (f"frontend/dist/{filename}", filename):
                try:
                    return bundle.read(entry)
                except KeyError:
                    continue
    except Exception:  # noqa: BLE001 - corrupt/unreadable bundle
        return None
    return None


def _load_asset_bytes(filename: str) -> bytes | None:
    """Asset bytes, cached after first load (static per bundle)."""
    data = _ASSET_CACHE.get(filename)
    if data is not None:
        return data
    data = _read_loaded_frontend(filename)
    if data is None:
        data = _read_bundle_entry(filename)
    if data is not None:
        _ASSET_CACHE[filename] = data
    return data


def _asset_view(filename: str):
    """Authenticated asset view (auth-only; JSON 401 for anonymous)."""
    mimetype = _ASSET_MIMETYPES[filename]

    def _view():
        from flask import Response

        data = _load_asset_bytes(filename)
        if data is None:
            return Response(status=404)
        return Response(data, mimetype=mimetype)

    return _login_required(_view, json_401=True)


_console_js_view = _asset_view("console.js")

_console_css_view = _asset_view("console.css")


_console_view = _login_required(_page)

_CONSOLE_REGISTERED = False


def register_console(app=None) -> bool:
    """Register ``GET /workspaces/`` on the Flask app (idempotent, fail-soft)."""
    global _CONSOLE_REGISTERED
    if _CONSOLE_REGISTERED and app is None:
        return True
    try:
        if app is None:
            from superset.extensions import appbuilder

            app = appbuilder.app

        app.add_url_rule(
            "/workspaces/",
            "enterprise_workspaces_console",
            _console_view,
            methods=("GET",),
        )
        app.add_url_rule(
            "/extensions/enterprise/workspaces/console.js",
            "enterprise_workspaces_console_js",
            _console_js_view,
            methods=("GET",),
        )
        app.add_url_rule(
            "/extensions/enterprise/workspaces/console.css",
            "enterprise_workspaces_console_css",
            _console_css_view,
            methods=("GET",),
        )
    except Exception:  # noqa: BLE001 - never break host boot
        traceback.print_exc()
        return False
    _CONSOLE_REGISTERED = True
    return True


__all__ = ["CONSOLE_ASSET_URL", "CONSOLE_CSS_URL", "register_console"]
