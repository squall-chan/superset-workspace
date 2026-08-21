# superset-ws

Command-line tool to manage Apache Superset **workspaces**, **user access**
and **assets as code**.

```bash
superset-ws --url https://superset.example.com --token wsk_... migrate
superset-ws workspaces list
superset-ws workspaces create prod-finance --title "Finance Production"
```

Planned commands (Phase 4): `plan`, `apply`, `diff`, `export`, `delete`,
`sync-roles`, `import-ownership` — driven by declarative YAML manifests.
