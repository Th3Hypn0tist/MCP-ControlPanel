# MCP-ControlPanel 1.3.0

A local curses control panel for small, standalone MCP servers. Linux, Python 3.10+ and Git; no third-party Python packages.

## Start

```bash
python3 MCP-ControlPanel.py
```

- **Catalog:** Enter installs a selected catalog entry. R refreshes the catalog from GitHub without installing or updating any server. The downloaded catalog is cached locally; the tracked catalog remains unchanged.
- **Sources:** A installs from a trusted GitHub URL, N creates an instance, U fetches and applies a fast-forward source update, D unregisters an unused source (keeps its checkout).
- **Instances:** E edits the selected instance, S starts, T stops, R restarts, D deletes the registry entry, L opens its logs. A opens the Sources tab.
- Tab changes tab. Up/Down selects. Q exits; running MCP servers remain running.

On first install, choose an installation directory. Each source is cloned once and can supply multiple independent instances. An existing checkout can be registered again if its origin matches the requested URL. Each instance has its own name, port, arguments and log. Port suggestions start at 9999 and decrease.

In the parameter form, Tab/Up/Down changes field, Left/Right moves within a field, F4 opens a path browser (Enter opens/selects, F2 selects the current directory), F2 saves, Esc cancels. New instances are saved stopped; start them explicitly. A running instance uses **Save & Restart**, restoring its previous configuration and attempting to restart it if the new configuration fails.

## Example: two FS-MCP instances

Install FS-MCP from Catalog, then use N twice in Sources.

| Parameter | GitHub history | Development |
|---|---|---|
| Name | github-ro | development-rw |
| Port | 9999 | 9998 |
| workspace | /home/user/github-ro | /home/user/development |
| access | R | RW |

Select R, W (create-only), or RW using Left/Right in the access field. No FS-MCP JSON configuration is needed. For backup repositories, use an operating-system read-only bind mount in addition to the FS-MCP read-only configuration. The panel does not modify filesystem permissions or provide a sandbox.

For SymbolicMemoryMCP, the database path is its per-instance parameter. A new database filename can be typed directly.

## Source contract

A compatible repository includes an `mcp.json` manifest:

```json
{
  "manifest_version": "1.0.0",
  "id": "EXAMPLE",
  "name": "Example MCP",
  "version": "1.0.0",
  "entrypoint": "server.py",
  "runtime": "python3",
  "dependencies": [],
  "arguments": [
    {"name": "database", "type": "path", "required": true}
  ]
}
```

Arguments are positional, in manifest order. A choice argument uses type choice and a choices array of allowed strings. The panel appends the port last:

```text
python3 /absolute/source/server.py /absolute/data/database.sqlite 9999
```

Keep data and configuration paths outside the source checkout. The panel rejects paths inside that checkout. To update a source, its working tree must be clean. The panel stops its running instances, updates the shared checkout once and restarts those instances. If the manifest's argument contract changes or startup fails, it attempts to restore the previous revision and running instances. Local modifications are not overwritten. Removing a source requires deleting its instances first; neither action deletes source files or data.

To add a tool to the shared catalog, add its unique ID, name and GitHub URL to the `sources` array in `catalog.json`.

## Local state and boundaries

- `registry.json`: version 2 sources and instances, atomically replaced. Prototype version 1 registries are not migrated.
- `config.json`: installation directory.
- `catalog.cache.json`: locally refreshed catalog.
- `logs/<instance-id>.log`: stdout and stderr, retained across port changes.
- A single panel session is enforced by Linux flock.
- Process ownership is checked using Linux PID and /proc start time. Unmanaged processes are not terminated.
- Status and startup checks verify a loopback TCP listener, not an MCP handshake. Start waits up to 10 seconds.
- No automatic boot startup, no remote access or privilege separation. Services run with the local user's privileges. Install only trusted repositories. Detached child processes are not supervised.

## Tests

```bash
python3 -m unittest -v test_panel.py
```

MIT license.
