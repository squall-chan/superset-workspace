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
 * "View All" workspace list: every workspace the caller may see, with
 * server-side pagination. Reached from the picker's "View All »" button.
 */

import React, { useCallback, useEffect, useState } from "react";
import { Button, Space, Table, Tag, Typography, message } from "antd";
import { Workspace, WorkspaceContext, listWorkspaces } from "../../src/api";
import { setCurrentWorkspace } from "../../src/store";

interface WorkspaceListProps {
  ctx: WorkspaceContext | null;
  onBack: () => void;
}

const PAGE_SIZE = 8;

const ROLE_TAG_COLORS: Record<string, string> = {
  admin: "gold",
  editor: "geekblue",
  viewer: "default",
};

export default function WorkspaceList({ ctx, onBack }: WorkspaceListProps) {
  const [data, setData] = useState<Workspace[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(PAGE_SIZE);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listWorkspaces(page, pageSize);
      setData(res.result);
      setTotal(res.count ?? 0);
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize]);

  useEffect(() => {
    load();
  }, [load]);

  const myRole = (slug: string): string | null =>
    ctx?.workspaces.find((w) => w.slug === slug)?.role ?? null;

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
          All workspaces
        </Typography.Title>
        <Button onClick={onBack}>Back to picker</Button>
      </Space>
      <Table<Workspace>
        rowKey="slug"
        loading={loading}
        dataSource={data}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          onChange: (nextPage, nextPageSize) => {
            setPage(nextPage);
            setPageSize(nextPageSize);
          },
        }}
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
            title: "Status",
            dataIndex: "status",
            render: (status: string) => (
              <Tag color={status === "hibernated" ? "orange" : "green"}>
                {status}
              </Tag>
            ),
          },
          {
            title: "Role",
            key: "role",
            render: (_, w) => {
              const role = myRole(w.slug);
              return role ? (
                <Tag color={ROLE_TAG_COLORS[role] ?? "default"}>{role}</Tag>
              ) : (
                "-"
              );
            },
          },
          {
            title: "",
            key: "open",
            render: (_, w) => (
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
  );
}
