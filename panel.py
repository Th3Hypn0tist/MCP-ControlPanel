#!/usr/bin/env python3
"""MCP Control Panel 1.3.0: local, dependency-free MCP process supervisor."""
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
import uuid
from pathlib import Path
from contextlib import contextmanager

VERSION = '1.3.0'
DEFAULT_START_PORT = 9999
REGISTRY_VERSION = 2
_children = {}


def base_dir() -> Path:
    return Path(__file__).resolve().parent


def registry_path() -> Path:
    return base_dir() / 'registry.json'


def logs_dir() -> Path:
    return base_dir() / 'logs'


class RegistryError(ValueError):
    pass


def load_registry() -> dict:
    path = registry_path()
    if not path.exists():
        return {'version': REGISTRY_VERSION, 'instances': [], 'sources': {}}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RegistryError(f'Cannot read registry.json: {exc}') from None
    if not isinstance(data, dict) or data.get('version') != REGISTRY_VERSION or not isinstance(data.get('instances'), list) or not isinstance(data.get('sources'), dict):
        raise RegistryError('Unsupported or invalid registry.json.')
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
    for child_pid, child in list(_children.items()):
        if child.poll() is not None:
            _children.pop(child_pid, None)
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
    if not name.strip():
        raise ValueError('Instance name is required')
    if source not in registry['sources']:
        raise ValueError('Unknown source')
    service = {'id': uuid.uuid4().hex, 'source': source, 'name': name, 'file': str(path), 'port': port, 'args': list(args or []), 'pid': None, 'starttime': None}
    registry['instances'].append(service)
    try:
        save_registry(registry)
    except Exception:
        registry['instances'].remove(service)
        raise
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
    logfile = logs_dir() / f"{service.get('id', service['port'])}.log"
    # Python file + optional script arguments + port as final positional parameter.
    # FS-MCP requires workspace as an optional argument before the port.
    command = [sys.executable, str(path), *service.get('args', []), str(service['port'])]
    with logfile.open('ab') as stream:
        process = subprocess.Popen(command, cwd=str(path.parent), stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    _children[process.pid] = process
    service['pid'] = process.pid
    service['starttime'] = process_fingerprint(process.pid)
    try:
        if not service['starttime']:
            raise RuntimeError('Process exited before registration')
        save_registry(registry)
        deadline = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < deadline:
            if endpoint_alive(service['port'], timeout=.2):
                return
            time.sleep(.1)
        raise RuntimeError('Startup failed; inspect instance logs')
    except Exception:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        _children.pop(process.pid, None)
        service.update(pid=None, starttime=None)
        save_registry(registry)
        raise


def stop_service(service: dict, registry: dict, timeout: float = 5.0) -> None:
    pid = owned_pid(service)
    if pid is None:
        if endpoint_alive(service['port']):
            raise ValueError('Port owned by an unmanaged process; refusing to stop it')
        service['pid'] = None
        service['starttime'] = None
        save_registry(registry)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + timeout
    while owned_pid(service) and time.monotonic() < deadline:
        time.sleep(0.1)
    if owned_pid(service):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 3
        while owned_pid(service) and time.monotonic() < deadline:
            time.sleep(.05)
        if owned_pid(service):
            raise RuntimeError('Process did not stop')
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



def edit_service(service, registry, *, name, port, args, restart=False):
    if not name.strip():
        raise ValueError('Instance name is required')
    if not 1024 <= port <= 65535 or any(x is not service and x['port'] == port for x in registry['instances']):
        raise ValueError('Invalid or duplicate port')
    if port != service['port'] and endpoint_alive(port):
        raise ValueError('Port occupied')
    running = bool(owned_pid(service))
    if running and not restart:
        raise ValueError('Use Save & Restart for a running instance')
    previous = service.copy()
    if running:
        stop_service(service, registry)
    try:
        service.update(name=name, port=port, args=list(args))
        save_registry(registry)
        if running:
            start_service(service, registry)
    except Exception as error:
        if owned_pid(service):
            stop_service(service, registry)
        service.clear()
        service.update(previous, pid=None, starttime=None)
        save_registry(registry)
        if running:
            try:
                start_service(service, registry)
            except Exception as recovery:
                raise RuntimeError(f'{error}; rollback restart failed: {recovery}') from error
        raise


def remove_source(registry, key):
    if any(x['source'] == key for x in registry['instances']):
        raise ValueError('Delete the source instances first')
    source = registry['sources'].pop(key)
    try:
        save_registry(registry)
    except Exception:
        registry['sources'][key] = source
        raise
    # Keep checkout and all data on disk.


def update_source(registry, key, new):
    source = registry['sources'][key]
    root = Path(source['checkout'])
    if git(root, 'status', '--porcelain'):
        raise ValueError('Local source changes')
    old = git(root, 'rev-parse', 'HEAD')
    if old == new:
        return
    git(root, 'merge-base', '--is-ancestor', old, new)
    old_manifest, _ = manifest(root)
    instances = [x for x in registry['instances'] if x['source'] == key]
    running = [x for x in instances if owned_pid(x)]
    previous = source.copy()
    snapshots = [(x, x.copy()) for x in instances]
    try:
        for x in running:
            stop_service(x, registry)
        git(root, 'merge', '--ff-only', new)
        m, entry = manifest(root)
        if m['id'] != key or m.get('arguments', []) != old_manifest.get('arguments', []):
            raise ValueError('Manifest arguments changed')
        source.update(file=str(entry), version=m['version'], revision=new)
        for x in instances:
            x.update(file=str(entry))
        save_registry(registry)
        for x in running:
            start_service(x, registry)
    except Exception as error:
        try:
            for x in running:
                if owned_pid(x):
                    stop_service(x, registry)
            if git(root, 'rev-parse', 'HEAD') != old:
                git(root, 'reset', '--keep', old)
            source.clear()
            source.update(previous)
            for x, snapshot in snapshots:
                x.clear()
                x.update(snapshot, pid=None, starttime=None)
            save_registry(registry)
            failures = []
            for x in running:
                try:
                    start_service(x, registry)
                except Exception as e:
                    failures.append(f"{x['name']}: {e}")
            if failures:
                raise RuntimeError('; '.join(failures))
        except Exception as recovery:
            raise RuntimeError(f'{error}; rollback failed: {recovery}') from error
        raise


def instance_arguments(specs, values, checkout):
    if len(specs) != len(values):
        raise ValueError('Argument count does not match manifest')
    result = []
    for spec, value in zip(specs, values):
        if spec.get('required') and not value.strip():
            raise ValueError(f"{spec['name']} is required")
        if spec.get('type') == 'choice' and value not in spec.get('choices', []):
            raise ValueError(f"Invalid choice for {spec['name']}")
        if spec.get('type') == 'path' and value:
            path = Path(value).expanduser().resolve()
            if path.is_relative_to(Path(checkout).resolve()):
                raise ValueError('Data must be outside source checkout')
            value = str(path)
        result.append(value)
    return result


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

class PanelAlreadyRunning(RuntimeError):
    pass


@contextmanager
def single_panel():
    lock_file = base_dir() / '.panel.lock'
    with lock_file.open('a+b') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PanelAlreadyRunning('Another control panel instance is already running.') from None
        yield


def main() -> None:
    parser = argparse.ArgumentParser(description='Local MCP process control panel')
    parser.add_argument('--version', action='version', version=VERSION)
    parser.parse_args()
    try:
        with single_panel():
            import runpy
            runpy.run_path(str(base_dir() / 'MCP-ControlPanel.py'))['run'](sys.modules[__name__])
    except RegistryError as exc:
        print(f'\nMCP-ControlPanel: {exc}', file=sys.stderr)
        print('Check registry.json. For an obsolete registry, back it up and move it aside before restarting.', file=sys.stderr)
        print('Existing MCP servers are unaffected. No registry data was changed.\n', file=sys.stderr)
        raise SystemExit(1) from None
    except PanelAlreadyRunning as exc:
        print(f'\nMCP-ControlPanel: {exc}', file=sys.stderr)
        print('Close the existing panel before opening a new one. MCP servers are unaffected.\n', file=sys.stderr)
        raise SystemExit(1) from None
    except (KeyboardInterrupt, EOFError):
        print('\nExiting; MCP services remain running.')


if __name__ == '__main__':
    main()

