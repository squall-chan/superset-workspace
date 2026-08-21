/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

/**
 * Workspaces extension entry point (Phase 2).
 *
 * Wires the ``X-Workspace`` fetch interceptor, the instance shell (redirect
 * gate + back button), and contributes commands for workspace
 * administration. The standalone console at ``/workspaces/`` supersedes the
 * in-SQL Lab panel, so no view registration is made here.
 */

import React from "react";
import { commands } from "@apache-superset/core";
import { installFetchInterceptor, workspacesUrl, createWorkspace } from "./api";
import { installInstanceShell } from "./instance";
import { notifyRefresh, setCurrentWorkspace } from "./store";

installFetchInterceptor();
installInstanceShell();

commands.registerCommand(
  {
    id: "enterprise.workspaces.create",
    title: "Create workspace",
    icon: "PlusOutlined",
    description: "Create a workspace and switch to it",
  },
  async () => {
    const slug = window.prompt("Workspace slug (e.g. prod-finance)");
    if (!slug) return;
    const title = window.prompt("Workspace title", slug);
    if (!title) return;
    try {
      await createWorkspace(slug, title);
      setCurrentWorkspace(slug);
      notifyRefresh();
      window.location.href = "/superset/welcome/";
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    }
  },
);

commands.registerCommand(
  {
    id: "enterprise.workspaces.switch",
    title: "Switch workspace",
    icon: "SwapOutlined",
    description: "Set the active workspace for this session",
  },
  async () => {
    const slug = window.prompt("Workspace slug to activate");
    if (slug === null) return;
    setCurrentWorkspace(slug || null);
    // The host nav and the instance shell key off the workspace state; a
    // full page load is required for the new context to take effect.
    window.location.href = slug ? "/superset/welcome/" : "/workspaces/";
  },
);

commands.registerCommand(
  {
    id: "enterprise.workspaces.open",
    title: "Open Workspaces console",
    icon: "ApartmentOutlined",
    description: "Open the Workspaces console",
  },
  async () => {
    window.open("/workspaces/");
  },
);

export { workspacesUrl };
