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
 * API client for the Workspaces extension.
 *
 * A page-level fetch interceptor attaches the current workspace as the
 * ``X-Workspace`` header on same-origin API calls (architecture §9), so every
 * part of the UI — including non-extension calls — is scoped once a workspace
 * is selected. The helper below adds typed convenience on top.
 */

import { getCurrentWorkspace } from "./store";

export type WorkspaceStatus = "active" | "hibernated";

export interface Workspace {
  id: number;
  slug: string;
  title: string;
  description?: string | null;
  status: WorkspaceStatus;
  created_on?: string;
}

export interface Member {
  id: number;
  workspace_slug: string;
  username: string | null;
  email?: string | null;
  role: string;
}

export interface Team {
  slug: string;
  title: string;
  description?: string | null;
  role?: string;
  workspace_count?: number;
}

export interface TeamMember {
  user_id: number;
  username: string | null;
  email?: string | null;
  team_role: string;
  source: string;
}

export interface TeamDetail extends Team {
  members: TeamMember[];
  workspaces: { slug: string; title: string }[];
  default_workspace_role?: string | null;
}

export interface WorkspaceContext {
  workspaces: {
    slug: string;
    title: string;
    description?: string | null;
    role: string;
    status: WorkspaceStatus;
    created_on: string;
    team?: { slug: string; title: string } | null;
  }[];
  teams: Team[];
}

export interface Asset {
  type: string;
  id: number;
  created_on?: string;
}

const WORKSPACES_BASE = "/extensions/enterprise/workspaces";

export function workspacesUrl(path = ""): string {
  return `${WORKSPACES_BASE}${path}`;
}

function isApiUrl(url: string): boolean {
  const path = url.replace(window.location.origin, "");
  return (
    path.startsWith("/api/v1/") ||
    path.startsWith("/extensions/") ||
    path === "/api/v1"
  );
}

export function installFetchInterceptor(): void {
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const resolved = new URL(url, window.location.origin).href;
    const slug = getCurrentWorkspace();
    if (
      slug &&
      resolved.startsWith(window.location.origin) &&
      isApiUrl(resolved)
    ) {
      const headers = new Headers(init?.headers);
      if (!headers.has("X-Workspace")) {
        headers.set("X-Workspace", slug);
      }
      init = { ...init, headers };
    }
    return originalFetch(input, init);
  };
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Record<string, string | number | undefined>;
}

export async function request<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const query = options.query
    ? Object.entries(options.query)
        .filter(([, v]) => v !== undefined)
        .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
        .join("&")
    : "";
  const url = query ? `${path}?${query}` : path;
  const init: RequestInit = { method: options.method ?? "GET" };
  const headers = new Headers({ Accept: "application/json" });
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    init.body = JSON.stringify(options.body);
  }
  init.headers = headers;
  const response = await fetch(url, init);
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const payload = await response.json();
      const raw = payload?.message;
      if (typeof raw === "string") message = raw;
      else if (raw) message = JSON.stringify(raw);
    } catch {
      /* non-JSON error body; keep the default message */
    }
    throw new ApiError(response.status, message);
  }
  return (await response.json()) as T;
}

export function listWorkspaces(
  page = 1,
  perPage = 50,
): Promise<{ result: Workspace[]; count?: number }> {
  return request(`${workspacesUrl()}/`, {
    query: { page, per_page: perPage },
  });
}

export function createWorkspace(
  slug: string,
  title: string,
): Promise<{ result: Workspace }> {
  return request(workspacesUrl("/"), {
    method: "POST",
    body: { slug, title },
  });
}

export function patchWorkspace(
  slug: string,
  patch: { title?: string; description?: string | null; status?: WorkspaceStatus },
): Promise<{ result: Workspace }> {
  return request(workspacesUrl(`/${slug}`), {
    method: "PATCH",
    body: patch,
  });
}

export function deleteWorkspace(slug: string): Promise<{ message?: string }> {
  return request(workspacesUrl(`/${slug}`), { method: "DELETE" });
}

export function listMembers(
  workspaceSlug: string,
): Promise<{ result: Member[] }> {
  return request(workspacesUrl("/members"), {
    query: { workspace_slug: workspaceSlug },
  });
}

export function addMember(
  workspaceSlug: string,
  username: string,
  role: string,
): Promise<{ result: Member }> {
  return request(workspacesUrl("/members"), {
    method: "POST",
    body: { workspace_slug: workspaceSlug, username, role },
  });
}

export function patchMember(
  membershipId: number,
  role: string,
): Promise<{ result: Member }> {
  return request(workspacesUrl(`/members/${membershipId}`), {
    method: "PATCH",
    body: { role },
  });
}

export function deleteMember(membershipId: number): Promise<{ message?: string }> {
  return request(workspacesUrl(`/members/${membershipId}`), {
    method: "DELETE",
  });
}

export function me(): Promise<{ result: WorkspaceContext }> {
  return request(workspacesUrl("/me"));
}

export function listTeams(): Promise<{ result: Team[] }> {
  return request(workspacesUrl("/teams"));
}

export function getTeam(slug: string): Promise<{ result: TeamDetail }> {
  return request(workspacesUrl(`/teams/${slug}`));
}

export function createTeam(
  slug: string,
  title: string,
  description?: string | null,
): Promise<{ result: Team }> {
  return request(workspacesUrl("/teams"), {
    method: "POST",
    body: { slug, title, description },
  });
}

export function updateTeam(
  slug: string,
  patch: {
    title?: string;
    description?: string | null;
    default_workspace_role?: string;
  },
): Promise<{ result: Team }> {
  return request(workspacesUrl(`/teams/${slug}`), {
    method: "PATCH",
    body: patch,
  });
}

export function addTeamMember(
  slug: string,
  username: string,
  teamRole: string,
  defaultWorkspaceRole?: string,
): Promise<{ result: TeamMember }> {
  return request(workspacesUrl(`/teams/${slug}/members`), {
    method: "POST",
    body: {
      username,
      team_role: teamRole,
      default_workspace_role: defaultWorkspaceRole,
    },
  });
}

export function removeTeamMember(
  slug: string,
  userId: number,
): Promise<{ message?: string }> {
  return request(workspacesUrl(`/teams/${slug}/members/${userId}`), {
    method: "DELETE",
  });
}

export function createTeamWorkspace(
  slug: string,
  wsSlug: string,
  title?: string,
): Promise<{ result: Workspace }> {
  return request(workspacesUrl(`/teams/${slug}/workspaces`), {
    method: "POST",
    body: { slug: wsSlug, title },
  });
}

export function listAssets(
  slug: string,
  type?: string,
): Promise<{ result: Asset[] }> {
  return request(workspacesUrl(`/${slug}/assets`), { query: { type } });
}

export function listAvailableAssets(
  slug: string,
  type: string,
  q?: string,
): Promise<{ result: { id: number; name: string }[] }> {
  return request(workspacesUrl(`/${slug}/assets/available`), {
    query: { type, q },
  });
}

export function linkAsset(
  slug: string,
  type: string,
  id: number,
): Promise<{ result: Asset }> {
  return request(workspacesUrl(`/${slug}/assets/link`), {
    method: "POST",
    body: { type, id },
  });
}

export function unlinkAsset(
  slug: string,
  type: string,
  id: number,
): Promise<{ message?: string }> {
  return request(workspacesUrl(`/${slug}/assets/link`), {
    method: "DELETE",
    query: { type, id },
  });
}
