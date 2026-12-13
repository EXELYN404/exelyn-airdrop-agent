#!/usr/bin/env python3
"""Speak real MCP JSON-RPC to the airdrop server over stdio and assert it works.

This is the protocol-level test: it starts the server as a subprocess, performs
the initialize handshake, lists tools and calls one read-only tool.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVER = PROJECT_ROOT / "mcp_servers" / "live_airdrop_mcp.py"
TIMEOUT = 30


def main() -> int:
    proc = subprocess.Popen(
        [sys.executable, str(SERVER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        cwd=PROJECT_ROOT,
    )
    lines: queue.Queue[str] = queue.Queue()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)

    threading.Thread(target=reader, daemon=True).start()

    def send(payload: dict) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload) + "\n")
        proc.stdin.flush()

    def receive(request_id: int) -> dict:
        while True:
            line = lines.get(timeout=TIMEOUT)
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == request_id:
                return message

    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke-test", "version": "1.0"},
                },
            }
        )
        init = receive(1)
        server_info = init.get("result", {}).get("serverInfo", {})
        print(f"initialize OK: {server_info.get('name')} {server_info.get('version', '')}")

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = receive(2).get("result", {}).get("tools", [])
        names = sorted(tool["name"] for tool in tools)
        print(f"tools/list OK: {len(names)} tools")
        for name in names:
            print(f"  - {name}")

        required = {
            "init_real_airdrop_wallet",
            "get_live_balances",
            "send_live_testnet_tx",
            "check_binance_listing_and_price",
            "get_binance_deposit_address",
        }
        missing = required - set(names)
        if missing:
            print(f"FAILED: missing required tools: {sorted(missing)}")
            return 1

        send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_supported_networks", "arguments": {}},
            }
        )
        call = receive(3)
        content = call.get("result", {}).get("content", [])
        payload = json.loads(content[0]["text"]) if content else {}
        print(f"tools/call OK: {len(payload.get('testnets', []))} testnets registered")
        return 0 if payload.get("ok") else 1
    except queue.Empty:
        print("FAILED: timed out waiting for the MCP server")
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
