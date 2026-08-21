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
 * Team panel: member/workspace/settings administration for one team.
 * Reached from the picker's team section via ``?team=<slug>``. Mutations
 * are team-admin-only (``team_role == "admin"``); other members get a
 * read-only view. The active workspace context is left untouched.
 */

import React, { useCallback, useEffect, useState } from "react";
import {
  Button,
  Card,
  Descriptions,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Tabs,
  Typography,
  message,
} from "antd";

import {
  TeamDetail,
  TeamMember,
  addTeamMember,
  createTeamWorkspace,
  getTeam,
  listTeams,
  removeTeamMember,
  updateTeam,
} from "../../src/api";
import { setCurrentWorkspace } from "../../src/store";

//: Team roles (TeamRole) and workspace roles (MembershipRole) as selectable
//: options — mirrors the API's allowed values.
const TEAM_ROLES = ["admin", "member"];
const WORKSPACE_ROLES = ["viewer", "editor", "admin"];

interface TeamPanelProps {
  slug: string;
  onBack: () => void;
}

export default function TeamPanel({ slug, onBack }: TeamPanelProps) {
  const [detail, setDetail] = useState<TeamDetail | null>(null);
  const [role, setRole] = useState("member");
  const [busy, setBusy] = useState(false);

  // Members tab
  const [username, setUsername] = useState("");
  const [teamRole, setTeamRole] = useState("member");
  const [defaultRole, setDefaultRole] = useState<string | undefined>(undefined);

  // Workspaces tab
  const [wsSlug, setWsSlug] = useState("");
  const [wsTitle, setWsTitle] = useState("");

  // Settings tab
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [defaultWorkspaceRole, setDefaultWorkspaceRole] = useState<string | null>(null);

  // Team mutations are admin-only (matches the API gate): members get a
  // read-only panel.
  const canMutate = role === "admin";

  const refresh = useCallback(async () => {
    try {
      const [teamDetail, teams] = await Promise.all([getTeam(slug), listTeams()]);
      setDetail(teamDetail.result);
      setTitle(teamDetail.result.title);
      setDescription(teamDetail.result.description ?? "");
      setDefaultWorkspaceRole(teamDetail.result.default_workspace_role ?? null);
      setRole(teams.result.find((t) => t.slug === slug)?.role ?? "member");
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  }, [slug]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleAddMember = async () => {
    if (!username.trim()) {
      message.warning("Enter the username of an existing Superset user first.");
      return;
    }
    setBusy(true);
    try {
      await addTeamMember(slug, username.trim(), teamRole, defaultRole);
      setUsername("");
      setDefaultRole(undefined);
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleRemoveMember = async (member: TeamMember) => {
    setBusy(true);
    try {
      await removeTeamMember(slug, member.user_id);
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleCreateWorkspace = async () => {
    if (!wsSlug.trim()) {
      message.warning("Enter a workspace ID first.");
      return;
    }
    setBusy(true);
    try {
      await createTeamWorkspace(slug, wsSlug.trim(), wsTitle.trim() || undefined);
      setWsSlug("");
      setWsTitle("");
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleSaveSettings = async () => {
    if (!title.trim()) return;
    setBusy(true);
    try {
      await updateTeam(slug, {
        title: title.trim(),
        description: description.trim() || null,
        default_workspace_role: defaultWorkspaceRole ?? undefined,
      });
      message.success("Team updated");
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const membersColumns = [
    {
      title: "Username",
      dataIndex: "username",
      render: (v: string | null, m: TeamMember) => v ?? String(m.user_id),
    },
    {
      title: "Email",
      dataIndex: "email",
      render: (v: string | null | undefined) => v ?? "-",
    },
    {
      title: "Team role",
      dataIndex: "team_role",
    },
    {
      title: "Source",
      dataIndex: "source",
    },
    {
      title: "",
      key: "actions",
      render: (_: unknown, m: TeamMember) =>
        canMutate ? (
          <Popconfirm
            title={`Remove ${m.username ?? m.user_id} from ${detail?.title ?? slug}?`}
            onConfirm={() => handleRemoveMember(m)}
          >
            <Button size="small" danger>
              Remove
            </Button>
          </Popconfirm>
        ) : null,
    },
  ];

  const tabItems = [
    {
      key: "members",
      label: "Members",
      children: (
        <div>
          <Typography.Title level={5}>Members — {slug}</Typography.Title>
          <Space style={{ marginBottom: 8 }}>
            <Input
              placeholder="username (exact match)"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              disabled={!canMutate}
              style={{ width: 200 }}
            />
            <Select
              style={{ width: 120 }}
              value={teamRole}
              disabled={!canMutate}
              onChange={setTeamRole}
              options={TEAM_ROLES.map((r) => ({ value: r, label: r }))}
            />
            <Select
              style={{ width: 180 }}
              value={defaultRole}
              disabled={!canMutate}
              onChange={setDefaultRole}
              placeholder="Default workspace role"
              allowClear
              options={WORKSPACE_ROLES.map((r) => ({ value: r, label: r }))}
            />
            <Button
              type="primary"
              onClick={handleAddMember}
              loading={busy}
              disabled={!canMutate}
            >
              Add member
            </Button>
          </Space>
          <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
            The username must exactly match an existing Superset user. Team
            roles: member or admin. The optional default workspace role is
            applied to team members when workspaces are provisioned under this
            team.
          </Typography.Paragraph>
          <Table
            rowKey="user_id"
            columns={membersColumns}
            dataSource={detail?.members ?? []}
            pagination={false}
            size="small"
          />
        </div>
      ),
    },
    {
      key: "workspaces",
      label: "Workspaces",
      children: (
        <div>
          <Typography.Title level={5}>Workspaces — {slug}</Typography.Title>
          <Space style={{ marginBottom: 8 }}>
            <Input
              placeholder="workspace ID"
              value={wsSlug}
              disabled={!canMutate}
              onChange={(e) => setWsSlug(e.target.value)}
              style={{ width: 200 }}
            />
            <Input
              placeholder="title (optional)"
              value={wsTitle}
              disabled={!canMutate}
              onChange={(e) => setWsTitle(e.target.value)}
              style={{ width: 200 }}
            />
            <Button
              type="primary"
              onClick={handleCreateWorkspace}
              loading={busy}
              disabled={!canMutate}
            >
              Create workspace
            </Button>
          </Space>
          <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
            New workspaces are provisioned under this team: every team member
            is joined with the team's default workspace role.
          </Typography.Paragraph>
          <Table
            rowKey="slug"
            dataSource={detail?.workspaces ?? []}
            pagination={false}
            size="small"
            columns={[
              {
                title: "Title",
                dataIndex: "title",
              },
              {
                title: "Workspace ID",
                dataIndex: "slug",
              },
              {
                title: "",
                key: "open",
                render: (_: unknown, w: { slug: string }) => (
                  <Button
                    type="primary"
                    size="small"
                    onClick={() => {
                      setCurrentWorkspace(w.slug);
                      window.location.href = "/superset/welcome/";
                    }}
                  >
                    Open
                  </Button>
                ),
              },
            ]}
          />
        </div>
      ),
    },
    {
      key: "settings",
      label: "Settings",
      children: (
        <div>
          <Typography.Title level={5}>Settings — {slug}</Typography.Title>
          <Card size="small" style={{ maxWidth: 560 }}>
            <Descriptions column={1} size="small" style={{ marginBottom: 16 }}>
              <Descriptions.Item label="Default workspace role">
                {detail?.default_workspace_role ?? "viewer (unset)"}
              </Descriptions.Item>
            </Descriptions>
            <Space direction="vertical" style={{ width: "100%" }}>
              <Input
                placeholder="Title"
                value={title}
                disabled={!canMutate}
                onChange={(e) => setTitle(e.target.value)}
              />
              <Input.TextArea
                placeholder="Description (optional)"
                value={description}
                disabled={!canMutate}
                autoSize={{ minRows: 2, maxRows: 4 }}
                onChange={(e) => setDescription(e.target.value)}
              />
              <div>
                <span style={{ marginRight: 8 }}>Default workspace role:</span>
                <Select
                  style={{ width: 160 }}
                  value={defaultWorkspaceRole}
                  disabled={!canMutate}
                  onChange={setDefaultWorkspaceRole}
                  placeholder="viewer"
                  allowClear
                  options={WORKSPACE_ROLES.map((r) => ({
                    value: r,
                    label: r,
                  }))}
                />
              </div>
              <Space>
                <Button
                  type="primary"
                  onClick={handleSaveSettings}
                  loading={busy}
                  disabled={!canMutate}
                >
                  Save
                </Button>
              </Space>
            </Space>
          </Card>
        </div>
      ),
    },
  ];

  return (
    <div style={{ maxWidth: 960, margin: "0 auto" }}>
      <Space
        style={{
          display: "flex",
          justifyContent: "space-between",
          width: "100%",
          marginBottom: 16,
        }}
      >
        <Typography.Title level={4} style={{ margin: 0 }}>
          {detail ? `${detail.title} — team` : slug}
        </Typography.Title>
        <Button onClick={onBack}>Back to workspaces</Button>
      </Space>
      <Tabs items={tabItems} />
    </div>
  );
}
