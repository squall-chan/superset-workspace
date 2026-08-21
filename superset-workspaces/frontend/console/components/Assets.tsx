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
 * Assets tab: workspace inventory (linked assets) + cross-workspace sharing
 * via the admin-only link/unlink endpoints. Viewers see the inventory only.
 */

import React, { useCallback, useEffect, useState } from "react";
import {
  Button,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Typography,
  message,
} from "antd";

import {
  Asset,
  linkAsset,
  listAssets,
  listAvailableAssets,
  unlinkAsset,
} from "../../src/api";

const ASSET_TYPES = [
  "dashboard",
  "chart",
  "dataset",
  "database",
  "saved_query",
];

interface AssetsProps {
  slug: string;
  role: string;
}

export default function Assets({ slug, role }: AssetsProps) {
  const [assetType, setAssetType] = useState("dashboard");
  const [assets, setAssets] = useState<Asset[]>([]);
  const [available, setAvailable] = useState<{ id: number; name: string }[]>([]);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);

  const canMutate = role !== "viewer";

  const refreshInventory = useCallback(async () => {
    try {
      setAssets((await listAssets(slug, assetType)).result);
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  }, [slug, assetType]);

  const searchAvailable = async () => {
    setBusy(true);
    try {
      setAvailable(
        (await listAvailableAssets(slug, assetType, query || undefined)).result,
      );
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    refreshInventory();
  }, [refreshInventory]);

  const handleLink = async (id: number) => {
    try {
      await linkAsset(slug, assetType, id);
      await refreshInventory();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  };

  const handleUnlink = async (asset: Asset) => {
    try {
      await unlinkAsset(slug, asset.type, asset.id);
      await refreshInventory();
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  };

  const inventoryColumns = [
    { title: "Type", dataIndex: "type" },
    { title: "Id", dataIndex: "id" },
    {
      title: "Linked on",
      dataIndex: "created_on",
      render: (v: string | undefined) => (v ? new Date(v).toLocaleString() : "-"),
    },
    {
      title: "",
      key: "actions",
      render: (_: unknown, asset: Asset) =>
        canMutate ? (
          <Popconfirm
            title={`Unlink ${asset.type}#${asset.id}?`}
            onConfirm={() => handleUnlink(asset)}
          >
            <Button size="small" danger>
              Unlink
            </Button>
          </Popconfirm>
        ) : null,
    },
  ];

  const availableColumns = [
    { title: "Name", dataIndex: "name" },
    { title: "Id", dataIndex: "id" },
    {
      title: "",
      key: "actions",
      render: (_: unknown, row: { id: number; name: string }) =>
        canMutate ? (
          <Button size="small" type="primary" onClick={() => handleLink(row.id)}>
            Link
          </Button>
        ) : null,
    },
  ];

  return (
    <div>
      <Typography.Title level={5}>Assets — {slug}</Typography.Title>
      <Space style={{ marginBottom: 16 }}>
        <Select
          style={{ width: 160 }}
          value={assetType}
          onChange={setAssetType}
          options={ASSET_TYPES.map((t) => ({ value: t, label: t }))}
        />
        {canMutate && (
          <>
            <Input
              placeholder="search name"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              style={{ width: 200 }}
            />
            <Button onClick={searchAvailable} loading={busy}>
              Search available
            </Button>
          </>
        )}
      </Space>
      <Typography.Text strong>Linked assets</Typography.Text>
      <Table
        rowKey={(a) => `${a.type}:${a.id}`}
        columns={inventoryColumns}
        dataSource={assets}
        pagination={false}
        size="small"
        style={{ marginTop: 8, marginBottom: 24 }}
      />
      {canMutate && (
        <>
          <Typography.Text strong>Available assets</Typography.Text>
          <Table
            rowKey="id"
            columns={availableColumns}
            dataSource={available}
            pagination={false}
            size="small"
            style={{ marginTop: 8 }}
          />
        </>
      )}
    </div>
  );
}
