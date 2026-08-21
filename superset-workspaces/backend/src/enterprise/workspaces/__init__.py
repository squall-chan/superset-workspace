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

"""Workspaces extension for Apache Superset (Phase 0).

Importing this package is side-effect free: it only carries models, DAOs and
helpers. Registration (REST endpoints, context middleware) happens in
:mod:`enterprise.workspaces.entrypoint`, which the Superset host imports at
startup — that keeps the package importable in tools like ``superset-ws``
that only need the data layer.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
