"""Private Windows console bridge for an owned Ollama acceptance daemon only."""

import ctypes
import json
import signal
import subprocess
import sys
from pathlib import Path


def main() -> None:
    if sys.platform != "win32":
        raise ValueError("Ollama console bridge requires Windows")
    executable = Path(sys.argv[1]).resolve(strict=True)
    if executable.name.lower() != "ollama.exe":
        raise ValueError("Expected installed ollama.exe")
    # Parent creates a new, hidden console for this bridge. The daemon gets its
    # own group in that console, so CTRL_BREAK never reaches the user's console.
    child = subprocess.Popen(
        [str(executable), "serve"],
        cwd=executable.parent,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    signal.signal(signal.SIGBREAK, lambda *_: None)
    if sys.stdin.readline().strip() != "shutdown":
        raise RuntimeError("Missing shutdown command")
    sent = bool(ctypes.windll.kernel32.GenerateConsoleCtrlEvent(1, child.pid))
    print("AEGIS_CONSOLE_SIGNAL " + json.dumps({"sent": sent, "pid": child.pid}), flush=True)
    try:
        code = child.wait(timeout=30)
    except subprocess.TimeoutExpired:
        # Stay alive so the owner can terminate this *owned* tree on its 35 s
        # deadline; exiting the bridge here could orphan a still-running daemon.
        print("AEGIS_CONSOLE_CLEANUP_REQUIRED", flush=True)
        code = child.wait()
    print("AEGIS_CONSOLE_EXIT " + json.dumps({"exit_code": code}), flush=True)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
