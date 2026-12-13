#!/usr/bin/env python3
"""End-to-end verification for exelyn-airdrop-agent.

Checks, in order:
  1. .env exists, is git-ignored and is 0600.
  2. A real wallet exists (generated on first run) and its key is never printed.
  3. Live RPC connectivity on Base Sepolia + Ethereum Sepolia.
  4. Binance public price lookup (no API key).
  5. .openhands/mcp_config.json is generated with the absolute project path.

Exit code 0 only when every critical check passes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from mcp_servers import live_airdrop_mcp as airdrop  # noqa: E402

ENV_PATH = PROJECT_ROOT / ".env"
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"
MCP_EXAMPLE = PROJECT_ROOT / "mcp_config.example.json"
MCP_TARGET = PROJECT_ROOT / ".openhands" / "mcp_config.json"


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def check_env_file() -> dict:
    section("1. .env & secret hygiene")
    if not ENV_PATH.exists():
        shutil.copyfile(ENV_EXAMPLE, ENV_PATH)
        os.chmod(ENV_PATH, 0o600)
        print("created .env from .env.example")
    mode = oct(ENV_PATH.stat().st_mode & 0o777)
    if ENV_PATH.stat().st_mode & 0o077:
        os.chmod(ENV_PATH, 0o600)
        mode = "0o600 (fixed)"

    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(ENV_PATH)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        check=False,
    ).returncode == 0
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", ".env"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        check=False,
    ).returncode == 0
    print(f".env mode: {mode}")
    print(f".env git-ignored: {ignored}")
    print(f".env tracked by git: {tracked}")
    return {"ok": ignored and not tracked, "mode": mode, "gitignored": ignored, "tracked": tracked}


def check_wallet() -> dict:
    section("2. Real airdrop wallet")
    result = airdrop.init_real_airdrop_wallet()
    if not result.get("ok"):
        print(f"FAILED: {result.get('error')}")
        return {"ok": False, "error": result.get("error")}

    stored = airdrop._env_value("AIRDROP_PRIVATE_KEY")
    leaked = bool(stored) and stored in json.dumps(result)
    print(f"address: {result['address']}")
    print(f"created_now: {result['created']}")
    print(f"private_key_exposed_in_output: {leaked}")
    return {
        "ok": not leaked and result["address"].startswith("0x") and len(result["address"]) == 42,
        "address": result["address"],
        "created": result["created"],
    }


def check_rpc() -> dict:
    section("3. Live RPC connectivity")
    targets = {
        "Base Sepolia": "https://sepolia.base.org",
        "Ethereum Sepolia": "https://rpc.sepolia.org",
    }
    results = {}
    for name, rpc in targets.items():
        try:
            w3 = airdrop._connect(rpc, timeout=15)
            chain_id = w3.eth.chain_id
            block = w3.eth.block_number
            print(f"{name}: chain_id={chain_id} block={block} OK")
            results[name] = {"ok": True, "chain_id": chain_id, "block": block}
        except Exception as exc:
            print(f"{name}: FAILED ({exc})")
            results[name] = {"ok": False, "error": str(exc)}
    return {"ok": any(item["ok"] for item in results.values()), "networks": results}


def check_balances(address: str) -> dict:
    section("4. Live wallet balances (Base Sepolia)")
    result = airdrop.get_live_balances("https://sepolia.base.org")
    if result.get("ok"):
        native = result["native"]
        print(f"{address}: {native['balance']} {native['symbol']} (chain {result['chain_id']})")
    else:
        print(f"FAILED: {result.get('error')}")
    return {"ok": bool(result.get("ok")), "balance": result.get("native")}


def check_binance() -> dict:
    section("5. Binance public market data")
    listed = airdrop.check_binance_listing_and_price("BTC")
    unlisted = airdrop.check_binance_listing_and_price("NOTAREALCOIN")
    print(f"BTC listed={listed.get('listed')} price={listed.get('price_usdt')} USDT")
    print(f"NOTAREALCOIN listed={unlisted.get('listed')}")
    return {
        "ok": bool(listed.get("ok") and listed.get("listed") and unlisted.get("listed") is False),
        "btc_price": listed.get("price_usdt"),
    }


def check_mcp_config() -> dict:
    section("6. MCP registration")
    MCP_TARGET.parent.mkdir(parents=True, exist_ok=True)
    template = MCP_EXAMPLE.read_text()
    rendered = template.replace("__PROJECT_ROOT__", str(PROJECT_ROOT))
    MCP_TARGET.write_text(rendered)
    data = json.loads(rendered)
    servers = sorted(data.get("mcpServers", {}).keys())
    print(f"wrote {MCP_TARGET.relative_to(PROJECT_ROOT)} with servers: {', '.join(servers)}")
    return {"ok": "live-airdrop" in servers, "servers": servers}


def main() -> int:
    print("exelyn-airdrop-agent — setup verification")
    print(f"project: {PROJECT_ROOT}")

    env = check_env_file()
    wallet = check_wallet()
    rpc = check_rpc()
    balances = check_balances(wallet["address"]) if wallet.get("address") else {"ok": False}
    binance = check_binance()
    mcp_config = check_mcp_config()

    summary = {
        "env_hygiene": env,
        "wallet": wallet,
        "rpc": rpc,
        "balances": balances,
        "binance": binance,
        "mcp_config": mcp_config,
    }
    critical_ok = all(
        [env["ok"], wallet.get("ok"), rpc["ok"], binance["ok"], mcp_config["ok"]]
    )
    summary["ok"] = critical_ok

    section("SUMMARY")
    print(json.dumps(summary, indent=2))
    print("\nREADY" if critical_ok else "\nNOT READY — see failures above")
    return 0 if critical_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
