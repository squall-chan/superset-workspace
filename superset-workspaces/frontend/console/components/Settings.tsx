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
 * Settings tab: rename/describe a workspace, hibernate or activate it, and
 * delete it. Mutations are admin-only; other members get a read-only view.
 *
 * Hibernating or deleting clears the active context and returns to the
 * picker — the resolver rejects requests for hibernated workspaces, so the
 * session cannot stay inside one.
 */

import React, { useCallback, useEffect, useState } from "react";
import {
  Button,
  Card,
  Descriptions,
  Input,
  Popconfirm,
  Space,
  Tag,
  Typography,
  message,
} from "antd";

import {
  deleteWorkspace,
  listWorkspaces,
  patchWorkspace,
  Workspace,
} from "../../src/api";
import { setCurrentWorkspace } from "../../src/store";

interface SettingsProps {
  slug: string;
  role: string;
}

export default function Settings({ slug, role }: SettingsProps) {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  const canMutate = role === "admin";

  const refresh = useCallback(async () => {
    try {
      const found = (await listWorkspaces()).result.find((w) => w.slug === slug);
      setWorkspace(found ?? null);
      setTitle(found?.title ?? "");
      setDescription(found?.description ?? "");
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  }, [slug]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const handleSave = async () => {
    if (!title.trim()) return;
    setBusy(true);
    try {
      const updated = (
        await patchWorkspace(slug, { title: title.trim(), description: description.trim() || null })
      ).result;
      setWorkspace(updated);
      message.success("Workspace updated");
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleHibernate = async () => {
    setBusy(true);
    try {
      await patchWorkspace(slug, { status: "hibernated" });
      setCurrentWorkspace(null);
      window.location.reload();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  const handleActivate = async () => {
    setBusy(true);
    try {
      const updated = (
        await patchWorkspace(slug, { status: "active" })
      ).result;
      setWorkspace(updated);
      message.success("Workspace activated");
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    setBusy(true);
    try {
      await deleteWorkspace(slug);
      setCurrentWorkspace(null);
      window.location.reload();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  const hibernated = workspace?.status === "hibernated";

  return (
    <div>
      <Typography.Title level={5}>Settings — {slug}</Typography.Title>
      <Card size="small" style={{ maxWidth: 560 }}>
        <Descriptions column={1} size="small" style={{ marginBottom: 16 }}>
          <Descriptions.Item label="Status">
            <Tag color={hibernated ? "orange" : "green"}>
              {workspace?.status ?? "unknown"}
            </Tag>
          </Descriptions.Item>
          <Descriptions.Item label="Created">
            {workspace?.created_on
              ? new Date(workspace.created_on).toLocaleString()
              : "-"}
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
          <Space>
            <Button type="primary" onClick={handleSave} loading={busy} disabled={!canMutate}>
              Save
            </Button>
            {hibernated ? (
              <Button onClick={handleActivate} loading={busy} disabled={!canMutate}>
                Activate
              </Button>
            ) : (
              <Popconfirm
                title="Hibernate this workspace?"
                description="The workspace is deactivated and cannot be entered until reactivated."
                onConfirm={handleHibernate}
              >
                <Button loading={busy} disabled={!canMutate}>
                  Hibernate
                </Button>
              </Popconfirm>
            )}
            <Popconfirm
              title={`Delete workspace ${slug}?`}
              description="All linked assets are unlinked; this cannot be undone."
              onConfirm={handleDelete}
            >
              <Button danger loading={busy} disabled={!canMutate}>
                Delete workspace
              </Button>
            </Popconfirm>
          </Space>
        </Space>
      </Card>
    </div>
  );
}
