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
 * Console app shell: header with the context switcher, picker when no
 * workspace is active, tabbed administration views once inside a workspace.
 */

import React, { useEffect, useState } from "react";
import { Button, ConfigProvider, Layout, Tabs, Typography, theme } from "antd";
import { WorkspaceContext, me } from "../src/api";
import { getCurrentWorkspace, setCurrentWorkspace } from "../src/store";
import Assets from "./components/Assets";
import Members from "./components/Members";
import Picker from "./components/Picker";
import Settings from "./components/Settings";
import TeamPanel from "./components/TeamPanel";
import WorkspaceList from "./components/WorkspaceList";
import "./components/picker.css";

const { Header, Content } = Layout;

//: Superset's THEME_DEFAULT / THEME_DARK seed tokens (config.py). The host
//: feeds these exact seeds into antd; the console mirrors them so derived
//: tokens match the host theme in both color schemes.
const SUPERSET_THEME_TOKENS = {
  colorPrimary: "#2893B3",
  colorLink: "#2893B3",
  colorError: "#e04355",
  colorWarning: "#fcc700",
  colorSuccess: "#5ac189",
  colorInfo: "#66bcfe",
  fontFamily: "Inter, Helvetica, Arial, sans-serif",
  fontWeightStrong: 500,
};

//: Follow the OS color scheme like the host SPA ("system" theme mode).
function consoleTheme() {
  const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  return {
    token: SUPERSET_THEME_TOKENS,
    algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm,
  };
}

function ConsoleHeader({
  current,
  onBack,
  onOpen,
}: {
  current: string | null;
  onBack: () => void;
  onOpen: () => void;
}) {
  // Inside the ConfigProvider so the tokens follow the active theme.
  const { token } = theme.useToken();
  return (
    <Header
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        background: token.colorBgContainer,
        borderBottom: `1px solid ${token.colorSplit}`,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
        <img
          src="/static/assets/images/superset-logo-horiz.png"
          alt="Apache Superset"
          height={24}
          style={{ display: "block" }}
        />
        <Typography.Title
          level={4}
          style={{ margin: 0, color: token.colorText }}
        >
          Workspaces
        </Typography.Title>
      </div>
      {current !== null && (
        <div style={{ display: "flex", gap: 8 }}>
          <Button type="primary" onClick={onOpen}>
            Open workspace
          </Button>
          <Button onClick={onBack}>Back to workspaces</Button>
        </div>
      )}
    </Header>
  );
}

export default function App() {
  const [ctx, setCtx] = useState<WorkspaceContext | null>(null);
  const [current, setCurrent] = useState<string | null>(() => {
    if (new URLSearchParams(window.location.search).has("login")) {
      // Post-login landing: always start at workspace selection, dropping
      // any workspace a previous session on this browser had active.
      setCurrentWorkspace(null);
      history.replaceState(null, "", "/workspaces/");
      return null;
    }
    return getCurrentWorkspace();
  });
  //: ``?team=<slug>`` renders the team panel instead of the picker. Declared
  //: after ``current`` so a post-login landing (which clears the URL) never
  //: bounces into a team view.
  const [teamSlug, setTeamSlug] = useState<string | null>(
    () => new URLSearchParams(window.location.search).get("team"),
  );
  const [pickerView, setPickerView] = useState<"picker" | "list">("picker");

  useEffect(() => {
    me()
      .then((c) => setCtx(c.result))
      .catch(() => setCtx({ workspaces: [], teams: [] }));
  }, []);

  const myRole =
    ctx?.workspaces.find((w) => w.slug === current)?.role ?? "viewer";

  const refreshCtx = () => {
    me()
      .then((c) => setCtx(c.result))
      .catch(() => setCtx({ workspaces: [], teams: [] }));
  };

  const switchContext = (value: string | null) => {
    if (value === null) {
      setCurrentWorkspace(null);
      window.location.reload();
      return;
    }
    setCurrentWorkspace(value);
    window.location.href = "/superset/welcome/";
  };

  //: Team panel back: drop ``?team`` and fall back to the picker. The
  //: workspace context (ws.current) is deliberately left untouched.
  const closeTeamPanel = () => {
    history.replaceState(null, "", "/workspaces/");
    setTeamSlug(null);
  };

  const tabItems =
    current === null
      ? []
      : [
          {
            key: "members",
            label: "Members",
            children: <Members slug={current} role={myRole} />,
          },
          {
            key: "assets",
            label: "Assets",
            children: <Assets slug={current} role={myRole} />,
          },
          {
            key: "settings",
            label: "Settings",
            children: <Settings slug={current} role={myRole} />,
          },
        ];

  return (
    <ConfigProvider theme={consoleTheme()}>
      <Layout>
        <ConsoleHeader
          current={teamSlug !== null ? null : current}
          onBack={() => switchContext(null)}
          onOpen={() => switchContext(current)}
        />
        <Content style={{ padding: 24 }}>
          {teamSlug !== null ? (
            <TeamPanel slug={teamSlug} onBack={closeTeamPanel} />
          ) : current === null ? (
            pickerView === "picker" ? (
              <Picker
                ctx={ctx}
                onCreate={(slug) => switchContext(slug)}
                onViewAll={() => setPickerView("list")}
                onRefresh={refreshCtx}
              />
            ) : (
              <WorkspaceList
                ctx={ctx}
                onBack={() => setPickerView("picker")}
              />
            )
          ) : (
            <Tabs items={tabItems} />
          )}
        </Content>
      </Layout>
    </ConfigProvider>
  );
}
