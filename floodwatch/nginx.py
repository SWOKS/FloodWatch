"""Start the loopback-only single-worker Nginx used by live observation."""

import subprocess
import sys

from .replay import PROJECT_DIR
from floodwatch.core.coverage import NGINX_COMMAND, nginx_config


SOURCE = "local-nginx"
URL = "http://127.0.0.1:8094"
PORT = 8094
CONTAINER = "floodwatch-v11-nginx"
OWNER_LABEL = "org.floodwatch.workspace"
ROOT = PROJECT_DIR / ".demo-state" / "live"
CONFIG = ROOT / "nginx-main.conf"
LOGS = ROOT / "logs"


def docker(*args, capture=False, check=True):
    return subprocess.run(["docker", *args], check=check, text=True, capture_output=capture)


def start():
    existing = docker("container", "inspect", CONTAINER, capture=True, check=False)
    if existing.returncode == 0:
        raise SystemExit(f"Контейнер {CONTAINER} уже существует")
    LOGS.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(nginx_config(SOURCE), encoding="utf-8")
    docker(
        "run", "--detach", "--rm", "--name", CONTAINER,
        "--label", f"{OWNER_LABEL}={PROJECT_DIR}", "--publish", f"127.0.0.1:{PORT}:80",
        "--volume", f"{CONFIG}:/etc/nginx/floodwatch.conf:ro,Z",
        "--volume", f"{LOGS}:/var/log/floodwatch:Z",
        "--entrypoint", NGINX_COMMAND[0], "nginx:stable-alpine", *NGINX_COMMAND[1:],
    )
    print(f"Nginx запущен на {URL}")


def stop():
    owner = docker(
        "container", "inspect", "--format", '{{index .Config.Labels "org.floodwatch.workspace"}}',
        CONTAINER, capture=True, check=False,
    )
    if owner.returncode != 0:
        print("Контейнер Nginx отсутствует")
    elif owner.stdout.strip() != str(PROJECT_DIR):
        raise SystemExit(f"Контейнер {CONTAINER} принадлежит другому рабочему дереву")
    else:
        docker("stop", CONTAINER)


if __name__ == "__main__":
    commands = {"start": start, "stop": stop}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        raise SystemExit("Использование: python -m floodwatch.nginx {start|stop}")
    commands[sys.argv[1]]()
