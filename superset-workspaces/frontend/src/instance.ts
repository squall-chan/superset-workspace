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
 * Instance shell (Phase 2).
 *
 * The host SPA is the *instance* UI: it only renders content once a
 * workspace is active. Two responsibilities:
 *
 * 1. Redirect gate: host pages without an active workspace send the user
 *    to the console at ``/workspaces/`` (the picker is the only layer).
 * 2. Back button: a "Back to workspaces" button in the host header (right
 *    column, next to the user menu) clears the workspace and returns to the
 *    console. The server nav (nav.py) keys off the ``ws_current`` cookie,
 *    which ``setCurrentWorkspace(null)`` clears.
 * 3. Workspace title: the active workspace's name is shown in the header
 *    right after the Superset brand (Preset-style), resolved from ``/me``.
 *
 * Workspace administration (members/assets/settings) lives in the console:
 * the picker card menu offers "Manage" (admin-only), which opens the admin
 * panel at ``/workspaces/`` while keeping the workspace active.
 */

import { getCurrentWorkspace, setCurrentWorkspace } from "./store";
import { me } from "./api";

const CONSOLE_PATH = "/workspaces/";
const BACK_BUTTON_ID = "ws-back-button";
const TITLE_ID = "ws-title";

function isHostPage(pathname: string): boolean {
  return (
    !pathname.startsWith(CONSOLE_PATH) &&
    !pathname.startsWith("/login") &&
    !pathname.startsWith("/static") &&
    !pathname.startsWith("/api/")
  );
}

function waitForHeader(cb: () => void, attempts = 20): void {
  if (document.querySelector("#main-menu")) {
    cb();
  } else if (attempts > 0) {
    window.setTimeout(() => waitForHeader(cb, attempts - 1), 250);
  }
}

function antButtonClasses(): string[] {
  // Superset styles its antd buttons through emotion-hashed classes
  // (``css-*``/``superset-*``) that only exist on real buttons; copy them
  // from a live link-style button (e.g. "View All »") so the back button
  // always matches the loaded theme.
  const buttons = Array.from(
    document.querySelectorAll<HTMLElement>("button.ant-btn"),
  );
  const link = buttons.find((b) =>
    b.className.includes("superset-button-link"),
  );
  const source = link ?? buttons[0];
  if (source) {
    return source.className.split(/\s+/).filter(Boolean);
  }
  return ["ant-btn", "ant-btn-link"];
}

function upgradeButtonClasses(btn: HTMLButtonElement, id: string): void {
  // The header renders before the page content, so a theme reference
  // button may not exist yet; poll briefly and adopt its classes.
  const upgrade = (attempts: number) => {
    if (document.getElementById(id) !== btn) {
      return;
    }
    const classes = antButtonClasses();
    if (classes.length > 2) {
      btn.className = classes.join(" ");
      return;
    }
    if (attempts > 0) {
      window.setTimeout(() => upgrade(attempts - 1), 400);
    }
  };
  upgrade(15);
}

function injectBackButton(): void {
  waitForHeader(() => {
    if (document.getElementById(BACK_BUTTON_ID)) {
      return;
    }
    const header = document.querySelector<HTMLElement>("#main-menu");
    const rightCol = header?.querySelector<HTMLElement>(
      ".ant-col:last-child > div",
    );
    const host = rightCol ?? header;
    if (!host) {
      return;
    }
    const btn = document.createElement("button");
    btn.id = BACK_BUTTON_ID;
    btn.type = "button";
    btn.textContent = "Back to workspaces";
    btn.className = antButtonClasses().join(" ");
    btn.style.cursor = "pointer";
    btn.style.marginRight = "8px";
    btn.onclick = () => {
      setCurrentWorkspace(null);
      window.location.href = CONSOLE_PATH;
    };
    host.insertBefore(btn, host.firstChild);
    upgradeButtonClasses(btn, BACK_BUTTON_ID);
  });
}

function injectWorkspaceTitle(slug: string): void {
  // Preset-style workspace name in the header: a span right after the
  // Superset brand link in the top-left column. Renders the slug instantly
  // (no flicker), then replaces it with the authoritative title from
  // ``/me`` when it arrives; the slug stays on failure.
  waitForHeader(() => {
    if (document.getElementById(TITLE_ID)) {
      return;
    }
    const header = document.querySelector<HTMLElement>("#main-menu");
    const brand = header?.querySelector<HTMLElement>(
      'span[aria-describedby="brand-tooltip"]',
    );
    if (!brand) {
      return;
    }
    const title = document.createElement("span");
    title.id = TITLE_ID;
    title.textContent = slug;
    // Center vertically like the header's menu items (the column is a flex
    // row; antd horizontal menu items center their content) and use the
    // welcome page's section-title theme ("Home": 18px / 500).
    title.style.display = "flex";
    title.style.alignItems = "center";
    title.style.marginLeft = "12px";
    title.style.fontSize = "18px";
    title.style.fontWeight = "500";
    title.style.whiteSpace = "nowrap";
    brand.insertAdjacentElement("afterend", title);
    void resolveWorkspaceTitle(title, slug);
  });
}

async function resolveWorkspaceTitle(
  el: HTMLElement,
  slug: string,
): Promise<void> {
  try {
    const { result } = await me();
    const ws = result.workspaces.find((w) => w.slug === slug);
    if (ws?.title) {
      el.textContent = ws.title;
    }
  } catch {
    // keep the slug fallback
  }
}

function ensureWorkspaceCookie(slug: string): void {
  // The server renders the nav categories from the ``ws_current`` cookie.
  // The cookie can be lost (browser restart, tab restore, direct URL entry)
  // while localStorage still holds the workspace — the page then renders
  // picker-mode nav with no Dashboards/Charts/Datasets/SQL. Re-write the
  // cookie and reload once so the server re-renders with the workspace nav.
  const marker = "ws.navfix";
  if (document.cookie.includes("ws_current=")) {
    return;
  }
  try {
    if (sessionStorage.getItem(marker)) {
      return; // already healed once; avoid a reload loop
    }
    sessionStorage.setItem(marker, "1");
  } catch {
    return;
  }
  setCurrentWorkspace(slug);
  window.location.reload();
}

export function installInstanceShell(): void {
  if (!isHostPage(window.location.pathname)) {
    return;
  }
  const current = getCurrentWorkspace();
  if (!current) {
    // Picker mode: host lists are empty by design; force the console.
    window.location.replace(CONSOLE_PATH);
    return;
  }
  ensureWorkspaceCookie(current);
  injectBackButton();
  injectWorkspaceTitle(current);
}
