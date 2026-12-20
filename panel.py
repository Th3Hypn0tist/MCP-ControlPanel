#!/usr/bin/env python3
"""MCP Control Panel 1.2.0: local, dependency-free MCP process supervisor."""
from __future__ import annotations

import argparse
import re
import json
import fcntl
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from contextlib import contextmanager

VERSION = '1.2.0'
DEFAULT_START_PORT = 9999
REGISTRY_VERSION = 2


def base_dir() -> Path:
    return Path(__file__).resolve().parent


def registry_path() -> Path:
    return base_dir() / 'registry.json'


def logs_dir() -> Path:
    return base_dir() / 'logs'


def load_registry() -> dict:
    path = registry_path()
    if not path.exists():
        return {'version': REGISTRY_VERSION, 'instances': [], 'sources': {}}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('version') != REGISTRY_VERSION or not isinstance(data.get('instances'), list):
        raise ValueError('Unsupported or invalid registry.json')
    return data


def save_registry(registry: dict) -> None:
    path = registry_path()
    temporary = path.with_suffix('.json.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(registry, stream, indent=2, ensure_ascii=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def pid_alive(pid: int | None) -> bool:
    if type(pid) is not int or pid < 1:
        return False
    try:
        os.kill(pid, 0)
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            if f.read().split(') ', 1)[1][0] == 'Z':
                return False
        return True
    except (ProcessLookupError, FileNotFoundError):
        return False
    except PermissionError:
        return True


def process_fingerprint(pid: int) -> str | None:
    """Linux /proc starttime prevents accidentally signaling a reused PID."""
    try:
        raw = Path(f'/proc/{pid}/stat').read_text(encoding='ascii')
        return raw.rsplit(') ', 1)[1].split()[19]
    except (FileNotFoundError, PermissionError, IndexError, OSError):
        return None


def owned_pid(service: dict) -> int | None:
    pid = service.get('pid')
    fingerprint = service.get('starttime')
    if pid_alive(pid) and fingerprint and fingerprint == process_fingerprint(pid):
        return pid
    return None


def endpoint_alive(port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout):
            return True
    except OSError:
        return False


def status(service: dict) -> str:
    if owned_pid(service):
        return 'RUNNING' if endpoint_alive(service['port']) else 'STARTING'
    if endpoint_alive(service['port']):
        return 'PORT BUSY'
    return 'STOPPED'


def suggest_port(registry: dict) -> int:
    reserved = {s['port'] for s in registry['instances']}
    for port in range(DEFAULT_START_PORT, 1023, -1):
        if port not in reserved and not endpoint_alive(port):
            return port
    raise RuntimeError('No free MCP ports available')


def add_service(registry: dict, file: str, port: int, args: list[str] | None = None, *, source: str, name: str) -> dict:
    path = Path(file).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix != '.py':
        raise ValueError('Expected an existing Python .py file')
    if not 1024 <= port <= 65535:
        raise ValueError('Port must be 1024..65535')
    if any(item['port'] == port for item in registry['instances']):
        raise ValueError('Port is already registered')
    if endpoint_alive(port):
        raise ValueError('Port is already occupied')
    service = {'source': source, 'name': name, 'file': str(path), 'port': port, 'args': list(args or []), 'pid': None, 'starttime': None}
    registry['instances'].append(service)
    save_registry(registry)
    return service


def start_service(service: dict, registry: dict) -> None:
    if owned_pid(service):
        raise ValueError('Service is already running')
    if endpoint_alive(service['port']):
        raise ValueError('Port occupied by another process')
    path = Path(service['file'])
    if not path.is_file():
        raise FileNotFoundError(f'Python file missing: {path}')
    logs_dir().mkdir(exist_ok=True)
    logfile = logs_dir() / f"{service['port']}.log"
    # Python file + optional script arguments + port as final positional parameter.
    # FS-MCP requires workspace as an optional argument before the port.
    command = [sys.executable, str(path), *service.get('args', []), str(service['port'])]
    with logfile.open('ab') as stream:
        process = subprocess.Popen(command, cwd=str(path.parent), stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    service['pid'] = process.pid
    service['starttime'] = process_fingerprint(process.pid)
    save_registry(registry)



def stop_service(service: dict, registry: dict, timeout: float = 5.0) -> None:
    pid = owned_pid(service)
    if pid is None:
        if endpoint_alive(service['port']):
            raise ValueError('Port owned by an unmanaged process; refusing to stop it')
        service['pid'] = None
        service['starttime'] = None
        save_registry(registry)
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while owned_pid(service) and time.monotonic() < deadline:
        time.sleep(0.1)
    if owned_pid(service):
        os.kill(pid, signal.SIGKILL)
    service['pid'] = None
    service['starttime'] = None
    save_registry(registry)



def restart_service(service: dict, registry: dict) -> None:
    stop_service(service, registry)
    start_service(service, registry)


def delete_service(service: dict, registry: dict) -> None:
    stop_service(service, registry)
    registry['instances'].remove(service)
    save_registry(registry)



def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True, stderr=subprocess.STDOUT).strip()

def manifest(root):
    m=json.loads((root/"mcp.json").read_text())
    if m.get("manifest_version")!="1.0.0" or m.get("runtime")!="python3" or m.get("dependencies")!=[]:
        raise ValueError("Unsupported manifest")
    if not re.fullmatch(r"[A-Za-z0-9_-]+",m["id"]):
        raise ValueError("Invalid service ID")
    entry=(root/m["entrypoint"]).resolve()
    if not entry.is_relative_to(root.resolve()) or not entry.is_file() or entry.suffix!=".py":
        raise ValueError("Invalid entrypoint")
    return m,entry

@contextmanager
def single_panel():
    lock_file = base_dir() / '.panel.lock'
    with lock_file.open('a+b') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another control panel instance is already running')
        yield


def main() -> None:
    parser = argparse.ArgumentParser(description='Local MCP process control panel')
    parser.add_argument('--version', action='version', version=VERSION)
    parser.parse_args()
    try:
        with single_panel():
            import runpy
            runpy.run_path(str(base_dir() / 'MCP-ControlPanel.py'))['run'](sys.modules[__name__])
    except (KeyboardInterrupt, EOFError):
        print('\nExiting; MCP services remain running.')


if __name__ == '__main__':
    main()
