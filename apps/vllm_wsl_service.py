"""WSL-only controller for one isolated pilot, identity-checked before signals.

Run this file with WSL Python; vLLM and CUDA dependencies stay outside the project
environment. Credentials are generated locally, mode 0600, never printed.
"""

import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def process_matches(state: dict[str, Any], proc: Path = Path("/proc")) -> bool:
    pid = state.get("pid")
    if type(pid) is not int or pid <= 0 or not isinstance(state.get("start_ticks"), str):
        return False
    try:
        fields = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        return fields[0] != "Z" and fields[19] == state["start_ticks"]
    except (FileNotFoundError, IndexError, ValueError):
        return False


def command(base: Path, memory: float) -> list[str]:
    if not 0.40 <= memory <= 0.65:
        raise ValueError("Pilot GPU budget must be within 40–65 percent")
    return [
        str(base / "venv/bin/vllm"),
        "serve",
        "--model",
        str(base / "model"),
        "--served-model-name",
        "aegis-qwen3-4b",
        "--host",
        "127.0.0.1",
        "--port",
        "18080",
        "--gpu-memory-utilization",
        str(memory),
        "--max-model-len",
        "2048",
        "--max-num-seqs",
        "2",
        "--max-num-batched-tokens",
        "512",
        "--enforce-eager",
        "--api-server-count",
        "1",
        "--shutdown-timeout",
        "60",
        "--enable-request-id-headers",
        "--enable-log-requests",
        "--max-log-len",
        "0",
    ]


def start(base: Path, memory: float) -> dict[str, Any]:
    state_path = base / "service-state.json"
    if state_path.exists() and process_matches(json.loads(state_path.read_text())):
        raise ValueError("Owned pilot is already running")
    credential = base / "api-key"
    if not credential.exists():
        fd = os.open(credential, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(secrets.token_urlsafe(32))
    env = dict(os.environ)
    env["VLLM_API_KEY"] = credential.read_text().strip()
    env["VLLM_LOGGING_LEVEL"] = "INFO"
    env["PATH"] = str(base / "venv/bin") + os.pathsep + env.get("PATH", "")
    arguments = command(base, memory)
    log = base / f"serve-{time.time_ns()}.log"
    with log.open("xb") as output:
        child = subprocess.Popen(
            arguments,
            cwd=base,
            env=env,
            start_new_session=True,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    ticks = (Path("/proc") / str(child.pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
    state = {
        "pid": child.pid,
        "start_ticks": ticks,
        "log": str(log),
        "command": arguments,
        "base_url": "http://127.0.0.1:18080",
        "key_path": str(credential),
        "forced_stop": False,
    }
    state_path.write_text(json.dumps(state, indent=2) + "\n")
    return state


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "status", "signal", "stop", "kill"])
    parser.add_argument("--root", type=Path, default=Path.home() / ".local/share/aegis-vllm-pilot")
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.50)
    args = parser.parse_args()
    if os.name != "posix" or not Path("/proc").is_dir():
        parser.error("Run this controller in WSL/Linux")
    base = args.root.resolve(strict=True)
    state_path = base / "service-state.json"
    if args.action == "start":
        print(json.dumps(start(base, args.gpu_memory_utilization)))
        return
    state = json.loads(state_path.read_text())
    alive = process_matches(state)
    if args.action == "status":
        print(json.dumps({**state, "alive": alive}))
        return
    if not alive:
        print(json.dumps({"already_exited": True, "pid": state["pid"]}))
        return
    if args.action == "kill":
        if sys.platform == "win32":
            raise ValueError("Process-group cleanup is WSL/Linux-only")
        else:
            if os.getpgid(state["pid"]) != state["pid"]:
                raise ValueError("Owned pilot no longer owns its process group")
            os.killpg(state["pid"], signal.SIGKILL)
        state["forced_stop"] = True
        state_path.write_text(json.dumps(state, indent=2) + "\n")
    else:
        # Signal the owner only: signalling its engine workers too would bypass
        # native graceful drain and invalidate the acceptance test.
        os.kill(state["pid"], signal.SIGTERM)
        if args.action == "stop":
            deadline = time.monotonic() + 75
            while process_matches(state) and time.monotonic() < deadline:
                time.sleep(0.1)
            if process_matches(state):
                raise TimeoutError("Native grace period exceeded; no automatic forced stop")
    print(
        json.dumps(
            {
                "pid": state["pid"],
                "alive": process_matches(state),
                "forced_stop": args.action == "kill",
            }
        )
    )


if __name__ == "__main__":
    main()
