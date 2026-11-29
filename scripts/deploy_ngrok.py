#!/usr/bin/env python3
"""
On-Demand Mission Control WebUI + ngrok Tunnel Launcher (Cross-Platform).

Starts the stateful AetherGrid Mission Control HTTP/SSE server locally, waits
for `/api/status` readiness (avoiding 502s during large OSM graph ingestion),
exposes it via an ephemeral `ngrok http` tunnel, and cleanly terminates both
processes on Ctrl+C without leaving background daemons running.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = Path(__file__).resolve().parent / "ngrok.env"
VALID_MAPS = (
    "manhattan_large",
    "manhattan",
    "manhattan_midtown",
    "grid32",
    "grid50",
    "grid10",
)


def load_env_file(path: Path) -> Dict[str, str]:
    """Parses simple KEY=VALUE lines from an optional .env file."""
    vals: Dict[str, str] = {}
    if not path.is_file():
        return vals
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            vals[k] = v
    return vals


def wait_for_local_server(port: int, server_proc: subprocess.Popen, timeout_s: float) -> bool:
    """Polls local `/api/status` until Mission Control responds HTTP 200 or times out."""
    url = f"http://127.0.0.1:{port}/api/status"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if server_proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(0.5)
    return False


def fetch_ngrok_public_url(timeout_s: float = 15.0) -> Optional[str]:
    """Queries ngrok's local 4040 API for the active HTTPS public tunnel URL."""
    api_url = "http://127.0.0.1:4040/api/tunnels"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(api_url, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                tunnels = data.get("tunnels", [])
                https_urls = [t["public_url"] for t in tunnels if t.get("public_url", "").startswith("https://")]
                if https_urls:
                    return https_urls[0]
                if tunnels and tunnels[0].get("public_url"):
                    return tunnels[0]["public_url"]
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            pass
        time.sleep(0.5)
    return None


def terminate_proc(proc: Optional[subprocess.Popen], name: str) -> None:
    """Gracefully stops a child process without leaving orphan workers behind."""
    if proc is None or proc.poll() is not None:
        return
    print(f"[*] Stopping {name} (pid={proc.pid})...")
    try:
        proc.terminate()
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


def main() -> int:
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    pre_args, _ = pre_parser.parse_known_args()
    file_env = load_env_file(pre_args.env_file)

    def cfg(key: str, fallback: str = "") -> str:
        return os.environ.get(key) or file_env.get(key, fallback)

    parser = argparse.ArgumentParser(
        description="On-demand AetherGrid Mission Control WebUI + ngrok launcher"
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help="Optional KEY=VALUE config file (default: scripts/ngrok.env)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(cfg("AETHER_PORT", "8080")),
        help="Local Mission Control HTTP port (default: 8080)",
    )
    parser.add_argument(
        "--map",
        choices=VALID_MAPS,
        default=cfg("AETHER_MAP", "manhattan"),
        help="Network topology preset (default: manhattan)",
    )
    parser.add_argument(
        "--domain",
        type=str,
        default=cfg("NGROK_DOMAIN", ""),
        help="Optional static ngrok domain (e.g., my-app.ngrok-free.app)",
    )
    parser.add_argument(
        "--region",
        type=str,
        default=cfg("NGROK_REGION", ""),
        help="Optional ngrok region code (us, eu, ap, au, sa, jp, in)",
    )
    parser.add_argument(
        "--auth",
        type=str,
        default=cfg("NGROK_BASIC_AUTH", ""),
        help="Optional Basic Auth 'username:password' to protect public access",
    )
    parser.add_argument(
        "--authtoken",
        type=str,
        default=cfg("NGROK_AUTHTOKEN", ""),
        help="Optional ngrok authtoken override (never printed to logs)",
    )
    parser.add_argument(
        "--ready-timeout",
        type=float,
        default=60.0,
        help="Seconds to wait for OSM graph load & /api/status readiness (default: 60)",
    )
    parser.add_argument(
        "--no-tunnel",
        action="store_true",
        help="Run only local Mission Control server without starting ngrok",
    )
    args = parser.parse_args()

    ngrok_bin = shutil.which("ngrok")
    if not args.no_tunnel and not ngrok_bin:
        print("[!] `ngrok` executable not found in PATH.", file=sys.stderr)
        print("    Install it first:", file=sys.stderr)
        print("      - Arch/Linux : yay -S ngrok   (or download tarball from https://ngrok.com/download)", file=sys.stderr)
        print("      - macOS      : brew install ngrok/ngrok/ngrok", file=sys.stderr)
        print("      - Windows    : winget install ngrok.ngrok", file=sys.stderr)
        print("    Then run: ngrok config add-authtoken <YOUR_TOKEN>", file=sys.stderr)
        print("    Or pass `--no-tunnel` to verify the local WebUI only.", file=sys.stderr)
        return 1

    server_cmd = [
        sys.executable,
        "-m",
        "Aether.cli",
        "--mode",
        "web",
        "--port",
        str(args.port),
        "--map",
        args.map,
    ]
    print(f"[*] Launching AetherGrid Mission Control on port {args.port} (map={args.map})...")
    server_proc: Optional[subprocess.Popen] = None
    ngrok_proc: Optional[subprocess.Popen] = None

    def _handle_sig(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    try:
        server_proc = subprocess.Popen(server_cmd, cwd=str(REPO_ROOT))
        print(f"[*] Waiting up to {args.ready_timeout:.0f}s for /api/status readiness...")
        if not wait_for_local_server(args.port, server_proc, args.ready_timeout):
            print("[!] Mission Control server failed to become ready in time.", file=sys.stderr)
            return 1

        print(f"[+] Local Mission Control ready: http://127.0.0.1:{args.port}")

        if args.no_tunnel:
            print("[*] Running in local-only mode (--no-tunnel). Press Ctrl+C to stop.")
            return server_proc.wait()

        ngrok_cmd = [
            ngrok_bin,
            "http",
            f"http://127.0.0.1:{args.port}",
            "--host-header=127.0.0.1:" + str(args.port),
            "--log=stdout",
            "--log-level=warn",
        ]
        if args.domain:
            ngrok_cmd.extend(["--domain", args.domain])
        if args.region:
            ngrok_cmd.extend(["--region", args.region])
        if args.auth:
            ngrok_cmd.extend(["--basic-auth", args.auth])

        ngrok_env = os.environ.copy()
        if args.authtoken:
            ngrok_env["NGROK_AUTHTOKEN"] = args.authtoken

        ngrok_proc = subprocess.Popen(ngrok_cmd, env=ngrok_env, cwd=str(REPO_ROOT))
        public_url = fetch_ngrok_public_url(timeout_s=15.0)

        print("\n" + "=" * 72)
        if public_url:
            print(f"  [+] PUBLIC NGROK URL  : {public_url}")
        else:
            print("  [!] Tunnel started; check http://127.0.0.1:4040 for public URL")
        print(f"  [+] LOCAL WEBUI       : http://127.0.0.1:{args.port}")
        print(f"  [+] NGROK INSPECTOR   : http://127.0.0.1:4040")
        print(f"  [+] TOPOLOGY          : {args.map}")
        print("  [*] Press Ctrl+C to shut down both the WebUI and ngrok cleanly.")
        print("=" * 72 + "\n")

        while True:
            if server_proc.poll() is not None:
                print("[!] Mission Control server exited unexpectedly.", file=sys.stderr)
                return server_proc.returncode or 1
            if ngrok_proc.poll() is not None:
                print("[!] ngrok tunnel exited (check authtoken / domain / network).", file=sys.stderr)
                return ngrok_proc.returncode or 1
            time.sleep(0.5)

    except KeyboardInterrupt:
        print("\n[*] Shutdown requested.")
        return 0
    finally:
        terminate_proc(ngrok_proc, "ngrok")
        terminate_proc(server_proc, "Mission Control server")


if __name__ == "__main__":
    raise SystemExit(main())
