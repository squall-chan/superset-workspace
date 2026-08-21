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
 * Members tab: member list with role management (port of the Phase 1 panel
 * logic). Viewers get a read-only list.
 */

import React, { useCallback, useEffect, useState } from "react";
import {
  Button,
  Form,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Typography,
  message,
} from "antd";

import { addMember, deleteMember, listMembers, Member, patchMember } from "../../src/api";

const ROLES = ["viewer", "editor", "admin"];

interface MembersProps {
  slug: string;
  role: string;
}

export default function Members({ slug, role }: MembersProps) {
  const [members, setMembers] = useState<Member[]>([]);
  const [username, setUsername] = useState("");
  const [newRole, setNewRole] = useState("viewer");
  const [busy, setBusy] = useState(false);

  // Member management is admin-only (matches the API gate): editors and
  // viewers get a read-only list.
  const canMutate = role === "admin";

  const refresh = useCallback(async () => {
    try {
      setMembers((await listMembers(slug)).result);
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  }, [slug]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleAdd = async () => {
    if (!username.trim()) {
      message.warning("Enter the username of an existing Superset user first.");
      return;
    }
    setBusy(true);
    try {
      await addMember(slug, username.trim(), newRole);
      setUsername("");
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleRoleChange = async (member: Member, nextRole: string) => {
    try {
      await patchMember(member.id, nextRole);
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  };

  const handleRemove = async (member: Member) => {
    try {
      await deleteMember(member.id);
      await refresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  };

  const columns = [
    {
      title: "Username",
      dataIndex: "username",
      render: (_: unknown, m: Member) => m.username ?? String(m.id),
    },
    {
      title: "Email",
      dataIndex: "email",
      render: (v: string | null) => v ?? "-",
    },
    {
      title: "Role",
      dataIndex: "role",
      render: (_: unknown, m: Member) => (
        <Select
          size="small"
          style={{ width: 120 }}
          value={m.role}
          disabled={!canMutate}
          onChange={(nextRole) => handleRoleChange(m, nextRole)}
          options={ROLES.map((r) => ({ value: r, label: r }))}
        />
      ),
    },
    {
      title: "",
      key: "actions",
      render: (_: unknown, m: Member) =>
        canMutate ? (
          <Popconfirm
            title={`Remove ${m.username ?? m.id}?`}
            onConfirm={() => handleRemove(m)}
          >
            <Button size="small" danger>
              Remove
            </Button>
          </Popconfirm>
        ) : null,
    },
  ];

  return (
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
          value={newRole}
          disabled={!canMutate}
          onChange={setNewRole}
          options={ROLES.map((r) => ({ value: r, label: r }))}
        />
        <Button type="primary" onClick={handleAdd} loading={busy} disabled={!canMutate}>
          Add member
        </Button>
      </Space>
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        The username must exactly match an existing Superset user (create users in
        Superset's user management first). Roles: viewer (read-only), editor
        (create/edit content + SQL Lab), admin (manage this workspace).
      </Typography.Paragraph>
      <Table
        rowKey="id"
        columns={columns}
        dataSource={members}
        pagination={false}
        size="small"
      />
    </div>
  );
}
