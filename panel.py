#!/usr/bin/env python3
"""MCP Control Panel 1.0.0: local, dependency-free MCP process supervisor."""
from __future__ import annotations

import argparse
import re
import shutil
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
        return {'version': REGISTRY_VERSION, 'services': [], 'sources': {}}
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data,dict) and data.get('version') == 1:
        data['sources']={}
        for service in data['services']:
            key=service.get('id') or service['file']
            data['sources'][key]={k:service[k] for k in ('id','name','file','repository','checkout','revision','version') if k in service}
            service['source']=key
        data['version']=2
        save_registry(data)
    if not isinstance(data, dict) or data.get('version') != REGISTRY_VERSION or not isinstance(data.get('services'), list):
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
    reserved = {s['port'] for s in registry['services']}
    for port in range(DEFAULT_START_PORT, 1023, -1):
        if port not in reserved and not endpoint_alive(port):
            return port
    raise RuntimeError('No free MCP ports available')


def add_service(registry: dict, file: str, port: int, args: list[str] | None = None) -> dict:
    path = Path(file).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix != '.py':
        raise ValueError('Expected an existing Python .py file')
    if not 1024 <= port <= 65535:
        raise ValueError('Port must be 1024..65535')
    if any(item['port'] == port for item in registry['services']):
        raise ValueError('Port is already registered')
    if endpoint_alive(port):
        raise ValueError('Port is already occupied')
    service = {'name': path.parent.name or path.stem, 'file': str(path), 'port': port, 'args': list(args or []), 'pid': None, 'starttime': None}
    registry['services'].append(service)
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
    print(f"Started PID {process.pid}; log: {logfile}")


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
    print('Stopped')


def restart_service(service: dict, registry: dict) -> None:
    stop_service(service, registry)
    start_service(service, registry)


def delete_service(service: dict, registry: dict) -> None:
    stop_service(service, registry)
    registry['services'].remove(service)
    save_registry(registry)
    print('Registration deleted. Source code, databases and logs are untouched.')


def print_services(registry: dict) -> None:
    print(f'\n MCP CONTROL PANEL {VERSION}')
    print(' ' + '─' * 72)
    print(f'  {"#":<4}{"SERVICE":<27}{"PORT":<9}{"STATUS":<16}PID')
    print(' ' + '─' * 72)
    for number, service in enumerate(registry['services'], 1):
        s = status(service)
        pid = owned_pid(service)
        print(f'  {number:<4}{service["name"][:26]:<27}{service["port"]:<9}{s:<16}{pid or "-"}')
    print(' ' + '─' * 72)
    print('  A  Add MCP    Q  Quit')


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True, stderr=subprocess.STDOUT).strip()

def install_root():
    config = base_dir() / "config.json"
    if config.exists():
        return Path(json.loads(config.read_text())["install_root"])
    root = Path(input(f"MCP installation directory [{base_dir() / 'MCP'}]: ").strip() or base_dir() / "MCP").expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"install_root":str(root)},indent=2))
    return root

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

def add_repository(registry,url):
    match=re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?",url)
    if not match or any(x in (".","..") for x in match.groups()):
        raise ValueError("Expected GitHub repository URL")
    root=install_root()/match.group(2)
    if root.exists():
        raise ValueError("Installation directory already exists")
    if input("Install and run trusted repository code? [y/N]: ").lower()!="y":
        return
    subprocess.run(["git","clone","--",url,str(root)],check=True)
    m,entry=manifest(root)
    if any(x.get("id")==m["id"] for x in registry["services"]):
        raise ValueError("Duplicate service ID")
    suggested=suggest_port(registry)
    port=int(input(f"Port [{suggested}]: ").strip() or suggested)
    args=[]
    for arg in m.get("arguments",[]):
        value=input(arg["name"]+": ").strip()
        if arg.get("required") and not value:
            raise ValueError("Required argument missing")
        if arg.get("type")=="path" and value:
            value=str(Path(value).expanduser().resolve())
            if Path(value).is_relative_to(root.resolve()):
                raise ValueError("Persistent data must be outside repository")
        args.append(value)
    service=add_service(registry,str(entry),port,args)
    service.update(id=m["id"],name=m["name"],version=m["version"],repository=url,checkout=str(root),revision=git(root,"rev-parse","HEAD"))
    save_registry(registry)
    start_service(service,registry)

def update_service(service,registry):
    if not service.get("checkout"):
        raise ValueError("Not a Git-managed service")
    root=Path(service["checkout"])
    if git(root,"status","--porcelain"):
        raise ValueError("Local changes: update refused")
    git(root,"fetch")
    old=git(root,"rev-parse","HEAD")
    new=git(root,"rev-parse","@{upstream}")
    if old==new:
        print("Already current")
        return
    if input(f"Update {old[:8]} -> {new[:8]}? [y/N]: ").lower()!="y":
        return
    running=bool(owned_pid(service))
    previous=service.copy()
    stop_service(service,registry)
    try:
        git(root,"merge","--ff-only",new)
        m,entry=manifest(root)
        if m["id"]!=service["id"] or len(m.get("arguments",[]))!=len(service["args"]):
            raise ValueError("Manifest configuration changed")
        service.update(file=str(entry),version=m["version"],revision=new)
        save_registry(registry)
        if running:
            start_service(service,registry)
            deadline=time.monotonic()+10
            while time.monotonic()<deadline and owned_pid(service) and not endpoint_alive(service["port"]):
                time.sleep(.2)
            if not owned_pid(service) or not endpoint_alive(service["port"]):
                raise RuntimeError("Updated service failed startup")
    except Exception:
        stop_service(service,registry)
        git(root,"reset","--keep",old)
        service.update(previous,pid=None,starttime=None)
        save_registry(registry)
        if running:
            start_service(service,registry)
        raise

def add_interactive(registry: dict) -> None:
    file = input('GitHub repository or Python file: ').strip()
    if file.startswith('https://github.com/'):
        return add_repository(registry,file)
    if not file:
        return
    suggested = suggest_port(registry)
    response = input(f'Port [{suggested}]: ').strip()
    port = int(response) if response else suggested
    # Keep argument splitting predictable; extra arguments are provided as one JSON array.
    response = input('Script arguments as JSON array [ [] ]: ').strip()
    args = json.loads(response) if response else []
    if not isinstance(args, list) or not all(isinstance(s, str) for s in args):
        raise ValueError('Arguments must be a JSON string array')
    service = add_service(registry, file, port, args)
    print(f'Registered {service["name"]}.')
    start_service(service, registry)


def service_menu(service: dict, registry: dict) -> None:
    while service in registry['services']:
        print(f'\n {service["name"]}  {service["port"]}  {status(service)}')
        print(f' Python: {service["file"]}')
        print(' 1 Start    2 Stop    3 Restart    4 Update    5 Delete    0 Back')
        action = input(' Select: ').strip()
        try:
            if action == '1':
                start_service(service, registry)
            elif action == '2':
                stop_service(service, registry)
            elif action == '3':
                restart_service(service, registry)
            elif action == '4':
                update_service(service,registry)
            elif action == '5':
                if input('Oletko varma?! [y/N]: ').lower() == 'y':
                    delete_service(service, registry)
                    return
            elif action == '0':
                return
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as error:
            print('ERROR:', error)


def run_menu() -> None:
    install_root()
    registry = load_registry()
    while True:
        print_services(registry)
        action = input(' Select: ').strip()
        if action.lower() == 'q':
            return
        if action.lower() == 'a':
            try:
                add_interactive(registry)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as error:
                print('ERROR:', error)
        elif action.isdigit() and 1 <= int(action) <= len(registry['services']):
            service_menu(registry['services'][int(action) - 1], registry)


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
