# MCP-ControlPanel 1.0.0

Minimal terminal-based launcher and process supervisor for local MCP services. **Linux, Python 3.10+, standard library only; zero third-party dependencies.**

## Start

```bash
python3 panel.py
```

The numbered menu lists registered services with their ports, status and process IDs. Choose **A** to register an MCP server by its absolute Python file path, port and optional JSON array of script arguments. Default port suggestion starts at **9999** and decreases to the next unregistered and currently free port. Registration starts the service. Select a service number for **Start / Stop / Restart / Delete**. Delete removes its registry entry, not its Python file, database, workspace or log.

Services run independently of the panel terminal session. Quitting the panel does **not** terminate servers. A subsequent launch reconnects to processes started by the panel using the Linux `/proc/<pid>/stat` start timestamp to avoid confusing reused PIDs. A service occupying a port without a matching managed PID is shown as `PORT BUSY` and is **never terminated** by the panel.

The panel stores its configuration in `registry.json` (created on first registration). Service logs go to `logs/<port>.log`. These local files are ignored by Git. Each service runs with the **same operating-system privileges as the panel**. Register only trusted Python scripts. There is intentionally no remote UI, shell command execution, port forwarding or automatic process import.

## Launch arguments and port convention

A service is launched as:

```text
<current Python interpreter> <absolute-script-path> [script arguments ...] <port>
```

The panel always appends the port **as the final positional argument**. MCP servers must follow that convention to be compatible. For example, FS-MCP requires one argument before the port: the absolute workspace path.

```text
Python file: /home/user/FS-MCP/fs_mcp.py
Port: 9999
Script arguments as JSON array: ["/home/user/workspace"]
```

**Important:** the existing FastAPI-based SymbolicMemoryMCP `server.py` is an ASGI application, not yet a standalone command-line server. The panel cannot launch it directly until that repository is updated to accept this startup convention. An existing MCP server that cannot accept the final port argument needs a small wrapper, or its own launcher changes.

## Scope

- CLI menu only: add, status, start, stop, restart, delete.
- Single panel instance protected by a Linux `flock` lock file.
- Atomic configuration file replacement (`os.replace` + file `fsync`).
- Logs stdout and stderr per port.
- No control over unrelated processes.
- Zero external dependencies.

### Known limitations

- Linux-only process identity verification (`/proc`).
- Services do not automatically start after an OS reboot; they are started through the panel.
- The status check tests the local listening TCP port, not the MCP initialize handshake.
- The port must be accepted as the final positional command-line argument.
- If a service spawns its own detached children, stopping the registered parent does not stop those children.
- The panel must run under a trusted local user account; no role or user separation is implemented.

## License

MIT. See [LICENSE](LICENSE).
