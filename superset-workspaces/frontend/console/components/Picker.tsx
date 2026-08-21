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
 * Workspace picker: list the user's workspaces (all workspaces for
 * superusers) or create one. Opening a workspace enters the instance.
 * Cards mirror the welcome-page dashboard cards, with a hover "more"
 * menu (Edit/Delete) for admins.
 */

import React, { useState } from "react";
import {
  Button,
  Card,
  Col,
  Dropdown,
  Empty,
  Form,
  Input,
  Modal,
  Row,
  Typography,
  message,
} from "antd";
import {
  CheckCircleOutlined,
  MoreOutlined,
  PauseCircleOutlined,
  PlusOutlined,
} from "@ant-design/icons";
import {
  WorkspaceContext,
  createWorkspace,
  deleteWorkspace,
  patchWorkspace,
} from "../../src/api";
import { getCurrentWorkspace, setCurrentWorkspace } from "../../src/store";

interface PickerProps {
  ctx: WorkspaceContext | null;
  onCreate: (slug: string) => void;
  onViewAll: () => void;
  onRefresh: () => void;
}

//: Number of workspace cards shown on the picker before "View All".
const PICKER_CARD_LIMIT = 6;

function openWorkspace(slug: string): void {
  setCurrentWorkspace(slug);
  window.location.href = "/superset/welcome/";
}

function manageWorkspace(slug: string): void {
  // Keep the workspace active so the console renders the admin panel
  // (Members/Assets/Settings) instead of the picker.
  setCurrentWorkspace(slug);
  window.location.href = "/workspaces/";
}

function manageTeam(slug: string): void {
  window.location.href = `/workspaces/?team=${slug}`;
}

function relTime(iso: string): string {
  const diff = Math.max(0, Date.now() - new Date(iso).getTime());
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} minute${mins > 1 ? "s" : ""} ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours} hour${hours > 1 ? "s" : ""} ago`;
  const days = Math.floor(hours / 24);
  return `${days} day${days > 1 ? "s" : ""} ago`;
}

interface EditTarget {
  slug: string;
  title: string;
  description: string;
}

export default function Picker({
  ctx,
  onCreate,
  onViewAll,
  onRefresh,
}: PickerProps) {
  const [creatingOpen, setCreatingOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [form] = Form.useForm();
  const [editTarget, setEditTarget] = useState<EditTarget | null>(null);
  const [editForm] = Form.useForm();
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const workspaces = ctx?.workspaces ?? [];
  const teams = ctx?.teams ?? [];
  const visible = workspaces.slice(0, PICKER_CARD_LIMIT);

  //: Group the visible cards by owning team; the /me payload carries each
  //: workspace's ``team`` so no extra per-team fetches are needed.
  const grouped = new Map<string, (typeof visible)[number][]>(
    teams.map((t) => [t.slug, []]),
  );
  const ungrouped: (typeof visible)[number][] = [];
  for (const w of visible) {
    if (w.team && grouped.has(w.team.slug)) grouped.get(w.team.slug)!.push(w);
    else ungrouped.push(w);
  }

  const handleCreate = async (values: { slug: string; title?: string }) => {
    setCreating(true);
    try {
      await createWorkspace(values.slug, values.title || values.slug);
      setCreatingOpen(false);
      onCreate(values.slug);
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
      setCreating(false);
    }
  };

  const openEdit = (w: (typeof workspaces)[number]) => {
    editForm.setFieldsValue({
      title: w.title,
      description: w.description ?? "",
    });
    setEditTarget({
      slug: w.slug,
      title: w.title,
      description: w.description ?? "",
    });
  };

  const handleEditSave = async (values: {
    title: string;
    description?: string;
  }) => {
    if (!editTarget) return;
    setBusy(true);
    try {
      await patchWorkspace(editTarget.slug, {
        title: values.title,
        description: values.description?.trim() || null,
      });
      message.success("Workspace updated");
      setEditTarget(null);
      onRefresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    try {
      await deleteWorkspace(deleteTarget);
      message.success(`Workspace deleted: ${deleteTarget}`);
      setDeleteTarget(null);
      if (getCurrentWorkspace() === deleteTarget) {
        setCurrentWorkspace(null);
        window.location.reload();
        return;
      }
      onRefresh();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const renderCard = (w: (typeof visible)[number]) => (
    <Col key={w.slug} xs={24} sm={12} lg={8}>
      <Card
        className="ws-card"
        hoverable
        onClick={() => openWorkspace(w.slug)}
      >
        <Card.Meta
          title={
            <div className="ws-card-title-row">
              <span className="ws-card-title">{w.title}</span>
              <span
                className="ws-card-chip"
                style={
                  w.status === "hibernated"
                    ? { color: "#d46b08" }
                    : undefined
                }
              >
                {w.status === "hibernated" ? (
                  <PauseCircleOutlined />
                ) : (
                  <CheckCircleOutlined />
                )}
                <span>{w.status}</span>
              </span>
              {w.role === "admin" && (
                <span
                  className="ws-card-actions"
                  onClick={(e) => e.stopPropagation()}
                >
                  <Dropdown
                    trigger={["hover"]}
                    menu={{
                      items: [
                        {
                          key: "manage",
                          label: "Manage",
                          onClick: () => manageWorkspace(w.slug),
                        },
                        {
                          key: "edit",
                          label: "Edit",
                          onClick: () => openEdit(w),
                        },
                        {
                          key: "delete",
                          label: "Delete",
                          danger: true,
                          onClick: () => setDeleteTarget(w.slug),
                        },
                      ],
                    }}
                  >
                    <Button
                      type="text"
                      size="small"
                      icon={<MoreOutlined />}
                      aria-label="more"
                    />
                  </Dropdown>
                </span>
              )}
            </div>
          }
          description={
            <div className="ws-card-footer">
              {w.created_on
                ? `Created ${relTime(w.created_on)} · ${w.role}`
                : w.role}
            </div>
          }
        />
      </Card>
    </Col>
  );

  return (
    <div style={{ maxWidth: 960, margin: "0 auto" }}>
      <div className="ws-section-header">
        <span className="ws-section-title">Your workspaces</span>
        <div className="ws-section-actions">
          {workspaces.length > 0 && (
            <Button type="link" onClick={onViewAll}>
              View All »
            </Button>
          )}
          <Button
            className="ws-secondary-btn"
            icon={<PlusOutlined />}
            onClick={() => setCreatingOpen(true)}
          >
            Create workspace
          </Button>
        </div>
      </div>
      {ctx && workspaces.length === 0 && (
        <Empty description="No workspaces yet" />
      )}
      {teams.map((team) => {
        const cards = grouped.get(team.slug) ?? [];
        if (cards.length === 0 && team.role !== "admin") return null;
        return (
          <div key={team.slug} className="ws-picker-section">
            <div className="ws-section-header">
              <span className="ws-section-title">{team.title}</span>
              <div className="ws-section-actions">
                {team.role === "admin" && (
                  <Button type="link" onClick={() => manageTeam(team.slug)}>
                    Manage
                  </Button>
                )}
              </div>
            </div>
            {cards.length > 0 && (
              <Row gutter={[16, 16]}>{cards.map(renderCard)}</Row>
            )}
          </div>
        );
      })}
      {ungrouped.length > 0 && (
        <div key="ungrouped" className="ws-picker-section">
          <div className="ws-section-header">
            <span className="ws-section-title">Ungrouped</span>
          </div>
          <Row gutter={[16, 16]}>{ungrouped.map(renderCard)}</Row>
        </div>
      )}
      <Modal
        title="Create workspace"
        open={creatingOpen}
        onOk={() => form.submit()}
        onCancel={() => setCreatingOpen(false)}
        okText="Create and open"
        confirmLoading={creating}
        destroyOnClose
      >
        <Form form={form} onFinish={handleCreate} layout="vertical">
          <Form.Item
            name="slug"
            label="Workspace ID"
            extra="Unique identifier used in URLs and API calls (lowercase letters, numbers and hyphens)."
            rules={[
              {
                required: true,
                pattern: /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/,
              },
            ]}
          >
            <Input placeholder="e.g. prod-finance" />
          </Form.Item>
          <Form.Item name="title" label="Title">
            <Input placeholder="Production Finance" />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title="Edit workspace"
        open={editTarget !== null}
        onOk={() => editForm.submit()}
        onCancel={() => setEditTarget(null)}
        okText="Save"
        confirmLoading={busy}
        destroyOnClose
      >
        <Form form={editForm} onFinish={handleEditSave} layout="vertical">
          <Form.Item
            name="title"
            label="Title"
            rules={[{ required: true, message: "Title is required" }]}
          >
            <Input />
          </Form.Item>
          <Form.Item name="description" label="Description">
            <Input.TextArea rows={3} />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title="Delete workspace"
        open={deleteTarget !== null}
        onOk={handleDeleteConfirm}
        onCancel={() => setDeleteTarget(null)}
        okText="Delete"
        okButtonProps={{ danger: true }}
        confirmLoading={busy}
      >
        <Typography.Text>
          Delete workspace "{deleteTarget}"? All linked assets are unlinked;
          this cannot be undone.
        </Typography.Text>
      </Modal>
    </div>
  );
}
