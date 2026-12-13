"""Live zero-capital airdrop MCP server.

Real EVM wallet management, live testnet execution and Binance market/account
lookups, exposed as MCP tools over stdio.

Design rules enforced here (not just documented):
  * The private key is read from ``.env`` and is never returned, logged or echoed.
  * Transactions are default-deny: only allow-listed testnet chain ids may be
    written to unless ``ALLOW_MAINNET_TX=true`` is set explicitly.
  * Every tool returns a JSON-serialisable dict, including ``ok`` and a machine
    readable ``error`` on failure, so the agent can recover instead of crashing.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, load_dotenv
from eth_account import Account
from web3 import Web3

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP
except ImportError:  # mcp 2.x renamed FastMCP to MCPServer with the same surface
    from mcp.server.mcpserver import MCPServer as FastMCP

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"
PROOFS_PATH = PROJECT_ROOT / "reports" / "airdrop_proofs.md"
USER_AGENT = "exelyn-airdrop-agent/1.0 (+https://github.com/EXELYN404/exelyn-airdrop-agent)"

load_dotenv(ENV_PATH, override=False)

# ---------------------------------------------------------------------------
# Network registry
# ---------------------------------------------------------------------------

DEFAULT_RPC = "https://sepolia.base.org"

NETWORKS: dict[int, dict[str, Any]] = {
    # --- incentivised / public testnets -----------------------------------
    11155111: {
        "name": "Ethereum Sepolia",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://ethereum-sepolia-rpc.publicnode.com",
        "explorer": "https://sepolia.etherscan.io",
        "faucets": ["https://cloud.google.com/application/web3/faucet/ethereum/sepolia"],
    },
    84532: {
        "name": "Base Sepolia",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://sepolia.base.org",
        "explorer": "https://sepolia.basescan.org",
        "faucets": ["https://www.alchemy.com/faucets/base-sepolia"],
    },
    421614: {
        "name": "Arbitrum Sepolia",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://sepolia-rollup.arbitrum.io/rpc",
        "explorer": "https://sepolia.arbiscan.io",
        "faucets": ["https://www.alchemy.com/faucets/arbitrum-sepolia"],
    },
    11155420: {
        "name": "Optimism Sepolia",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://sepolia.optimism.io",
        "explorer": "https://sepolia-optimism.etherscan.io",
        "faucets": ["https://www.alchemy.com/faucets/optimism-sepolia"],
    },
    80002: {
        "name": "Polygon Amoy",
        "kind": "testnet",
        "native": "POL",
        "rpc": "https://rpc-amoy.polygon.technology",
        "explorer": "https://amoy.polygonscan.com",
        "faucets": ["https://faucet.polygon.technology"],
    },
    97: {
        "name": "BNB Chain Testnet",
        "kind": "testnet",
        "native": "tBNB",
        "rpc": "https://data-seed-prebsc-1-s1.bnbchain.org:8545",
        "explorer": "https://testnet.bscscan.com",
        "faucets": ["https://testnet.bnbchain.org/faucet-smart"],
    },
    43113: {
        "name": "Avalanche Fuji",
        "kind": "testnet",
        "native": "AVAX",
        "rpc": "https://api.avax-test.network/ext/bc/C/rpc",
        "explorer": "https://testnet.snowtrace.io",
        "faucets": ["https://core.app/tools/testnet-faucet"],
    },
    59141: {
        "name": "Linea Sepolia",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://rpc.sepolia.linea.build",
        "explorer": "https://sepolia.lineascan.build",
        "faucets": ["https://faucet.link"],
    },
    534351: {
        "name": "Scroll Sepolia",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://sepolia-rpc.scroll.io",
        "explorer": "https://sepolia.scrollscan.com",
        "faucets": ["https://sepolia.scroll.io/faucet"],
    },
    5001: {
        "name": "Mantle Sepolia",
        "kind": "testnet",
        "native": "MNT",
        "rpc": "https://rpc.sepolia.mantle.xyz",
        "explorer": "https://explorer.sepolia.mantle.xyz",
        "faucets": ["https://faucet.testnet.mantle.xyz"],
    },
    17000: {
        "name": "Ethereum Holesky",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://ethereum-holesky-rpc.publicnode.com",
        "explorer": "https://holesky.etherscan.io",
        "faucets": ["https://cloud.google.com/application/web3/faucet/ethereum/holesky"],
    },
    560048: {
        "name": "Ethereum Hoodi",
        "kind": "testnet",
        "native": "ETH",
        "rpc": "https://ethereum-hoodi-rpc.publicnode.com",
        "explorer": "https://hoodi.etherscan.io",
        "faucets": ["https://cloud.google.com/application/web3/faucet/ethereum/hoodi"],
    },
    # --- mainnets: read-only by default, writes need ALLOW_MAINNET_TX ------
    1: {
        "name": "Ethereum Mainnet",
        "kind": "mainnet",
        "native": "ETH",
        "rpc": "https://ethereum-rpc.publicnode.com",
        "explorer": "https://etherscan.io",
        "faucets": [],
    },
    8453: {
        "name": "Base Mainnet",
        "kind": "mainnet",
        "native": "ETH",
        "rpc": "https://mainnet.base.org",
        "explorer": "https://basescan.org",
        "faucets": [],
    },
    42161: {
        "name": "Arbitrum One",
        "kind": "mainnet",
        "native": "ETH",
        "rpc": "https://arb1.arbitrum.io/rpc",
        "explorer": "https://arbiscan.io",
        "faucets": [],
    },
    56: {
        "name": "BNB Smart Chain",
        "kind": "mainnet",
        "native": "BNB",
        "rpc": "https://bsc-dataseed.binance.org",
        "explorer": "https://bscscan.com",
        "faucets": [],
    },
    10: {
        "name": "Optimism Mainnet",
        "kind": "mainnet",
        "native": "ETH",
        "rpc": "https://mainnet.optimism.io",
        "explorer": "https://optimistic.etherscan.io",
        "faucets": [],
    },
    137: {
        "name": "Polygon Mainnet",
        "kind": "mainnet",
        "native": "POL",
        "rpc": "https://polygon-rpc.com",
        "explorer": "https://polygonscan.com",
        "faucets": [],
    },
}

TESTNET_CHAIN_IDS = {cid for cid, meta in NETWORKS.items() if meta["kind"] == "testnet"}

# Public fallbacks, tried when the primary endpoint is down or rate limited.
# rpc.sepolia.org is kept as a legacy fallback: it started returning 404 in 2026.
RPC_FALLBACKS: dict[int, list[str]] = {
    11155111: ["https://rpc.sepolia.org", "https://sepolia.drpc.org"],
    84532: ["https://base-sepolia-rpc.publicnode.com"],
    421614: ["https://arbitrum-sepolia-rpc.publicnode.com"],
    11155420: ["https://optimism-sepolia-rpc.publicnode.com"],
    80002: ["https://polygon-amoy-bor-rpc.publicnode.com"],
    97: ["https://bsc-testnet-rpc.publicnode.com"],
    43113: ["https://avalanche-fuji-c-chain-rpc.publicnode.com"],
    59141: ["https://linea-sepolia-rpc.publicnode.com"],
    534351: ["https://scroll-sepolia-rpc.publicnode.com"],
    5001: ["https://mantle-sepolia-rpc.publicnode.com"],
    17000: ["https://rpc.holesky.ethpandaops.io"],
    560048: ["https://rpc.hoodi.ethpandaops.io"],
    1: ["https://eth.llamarpc.com"],
    8453: ["https://base-rpc.publicnode.com"],
    42161: ["https://arbitrum-one-rpc.publicnode.com"],
    56: ["https://bsc-rpc.publicnode.com"],
    10: ["https://optimism-rpc.publicnode.com"],
    137: ["https://polygon-bor-rpc.publicnode.com"],
}
for _chain_id, _urls in RPC_FALLBACKS.items():
    NETWORKS[_chain_id]["rpc_fallbacks"] = _urls

# Verified ERC-20 contracts for balance display. Addresses are canonical
# deployments; a failed call is skipped rather than fatal.
TOKENS: dict[int, list[dict[str, Any]]] = {
    11155111: [
        {"symbol": "USDC", "address": "0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238", "decimals": 6},
    ],
    84532: [
        {"symbol": "USDC", "address": "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "decimals": 6},
    ],
    1: [
        {"symbol": "USDC", "address": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "decimals": 6},
        {"symbol": "USDT", "address": "0xdAC17F958D2ee523a2206206994597C13D831ec7", "decimals": 6},
    ],
    8453: [
        {"symbol": "USDC", "address": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "decimals": 6},
    ],
    42161: [
        {"symbol": "USDC", "address": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", "decimals": 6},
    ],
    56: [
        {"symbol": "USDT", "address": "0x55d398326f99059fF775485246999027B3197955", "decimals": 18},
    ],
}

ERC20_ABI = [
    {
        "constant": True,
        "inputs": [{"name": "account", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "stateMutability": "view",
        "type": "function",
    },
]

# Official domains used for anti-phishing checks. Subdomains are accepted.
OFFICIAL_DOMAINS = {
    "galxe.com",
    "zealy.io",
    "layer3.xyz",
    "cryptorank.io",
    "dropstab.com",
    "coinmarketcap.com",
    "coingecko.com",
    "binance.com",
    "airdropalert.com",
    "alphadrops.net",
}

SUSPICIOUS_TLDS = (".tk", ".ml", ".ga", ".cf", ".gq", ".zip", ".mov", ".top", ".click", ".rest")

PAID_COST_MARKERS = (
    "deposit",
    "paid_mint",
    "paid mint",
    "mint_fee",
    "mainnet_gas",
    "mainnet gas",
    "purchase",
    "buy",
    "stake_eth",
    "requires_eth",
)

mcp = FastMCP(
    "exelyn-live-airdrop",
    instructions=(
        "Zero-capital Web3 airdrop hunter. Generates and uses a real EVM wallet, "
        "reads live balances, broadcasts REAL transactions on testnets only "
        "(mainnet writes require ALLOW_MAINNET_TX=true), and checks Binance "
        "listings/prices/deposit addresses. Never print private keys."
    ),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _redact(value: str | None, keep: int = 4) -> str:
    """Never let key material reach a log or tool result."""
    if not value:
        return ""
    value = str(value)
    if len(value) <= keep * 2:
        return "***"
    return f"{value[:keep]}...{value[-keep:]}"


def _error(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, "checked_at": _now(), **extra}


def _normalize_private_key(raw: str) -> str:
    key = (raw or "").strip().strip('"').strip("'")
    if not key:
        raise ValueError("empty private key")
    if not key.startswith("0x"):
        key = "0x" + key
    if not re.fullmatch(r"0x[0-9a-fA-F]{64}", key):
        raise ValueError("private key must be 32 bytes of hex")
    return key


def _write_env_values(updates: dict[str, str], path: Path | None = None) -> Path:
    """Atomically upsert keys in .env while preserving comments and ordering."""
    target = path or ENV_PATH
    lines: list[str] = []
    if target.exists():
        lines = target.read_text(encoding="utf-8").splitlines()

    pending = dict(updates)
    out: list[str] = []
    for line in lines:
        match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if match and match.group(1) in pending:
            key = match.group(1)
            out.append(f"{key}={pending.pop(key)}")
        else:
            out.append(line)
    for key, value in pending.items():
        out.append(f"{key}={value}")

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    os.chmod(target, 0o600)
    return target


def _env_value(key: str) -> str:
    value = os.getenv(key, "")
    if value:
        return value.strip()
    return (dotenv_values(ENV_PATH).get(key) or "").strip() if ENV_PATH.exists() else ""


def _gitignored(path: Path) -> bool:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "check-ignore", "-q", str(path)],
            cwd=PROJECT_ROOT,
            capture_output=True,
            timeout=10,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def _load_account() -> tuple[Any, bool]:
    """Return (account, created). Only the public address may be surfaced."""
    raw = _env_value("AIRDROP_PRIVATE_KEY")
    if raw:
        try:
            key = _normalize_private_key(raw)
            return Account.from_key(key), False
        except Exception as exc:
            raise ValueError(
                "AIRDROP_PRIVATE_KEY in .env is malformed; fix or clear it to regenerate"
            ) from exc

    account = Account.create()
    key_hex = account.key.hex()
    if not key_hex.startswith("0x"):
        key_hex = "0x" + key_hex
    _write_env_values({"AIRDROP_PRIVATE_KEY": key_hex})
    os.environ["AIRDROP_PRIVATE_KEY"] = key_hex
    return account, True


def _resolve_network(rpc_url: str | None) -> tuple[int | None, dict[str, Any], str]:
    url = (rpc_url or _env_value("DEFAULT_TESTNET_RPC") or DEFAULT_RPC).strip()
    for chain_id, meta in NETWORKS.items():
        if meta["rpc"].rstrip("/") == url.rstrip("/"):
            return chain_id, meta, url
    return (
        None,
        {"name": "custom RPC", "kind": "unknown", "native": "ETH", "explorer": "", "faucets": []},
        url,
    )


def _candidate_rpcs(rpc_url: str) -> list[str]:
    """Primary endpoint first, then the registry fallbacks for that network."""
    url = rpc_url.strip()
    candidates = [url]
    for meta in NETWORKS.values():
        known = [meta["rpc"], *meta.get("rpc_fallbacks", [])]
        if url.rstrip("/") in {item.rstrip("/") for item in known}:
            candidates.extend(item for item in known if item.rstrip("/") != url.rstrip("/"))
            break
    seen: set[str] = set()
    return [item for item in candidates if not (item in seen or seen.add(item))]


def _connect(rpc_url: str, timeout: int = 25) -> Web3:
    last: Exception | None = None
    for url in _candidate_rpcs(rpc_url):
        try:
            w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": timeout}))
            if w3.is_connected():
                return w3
        except Exception as exc:
            last = exc
    raise ConnectionError(f"RPC unreachable: {rpc_url} (tried fallbacks) {last or ''}".strip())


def _endpoint(w3: Web3) -> str:
    provider = getattr(w3, "provider", None)
    return str(getattr(provider, "endpoint_uri", "") or "")


def _retry(fn: Callable[[], Any], attempts: int = 3, delay: float = 1.2) -> Any:
    last: Exception | None = None
    for index in range(attempts):
        try:
            return fn()
        except Exception as exc:
            last = exc
            if index + 1 < attempts:
                time.sleep(delay * (index + 1))
    raise last  # type: ignore[misc]


def _is_blocked_chain(chain_id: int) -> bool:
    if _flag("ALLOW_MAINNET_TX"):
        return False
    if chain_id in TESTNET_CHAIN_IDS:
        return False
    meta = NETWORKS.get(chain_id)
    return not (meta and meta["kind"] == "testnet")


def _format_units(wei: int, decimals: int = 18) -> str:
    return f"{Decimal(wei) / (Decimal(10) ** decimals):.6f}"


def _parse_calldata(calldata_hex: str | None) -> bytes:
    if not calldata_hex or calldata_hex.strip() in {"", "0x"}:
        return b""
    raw = calldata_hex.strip()
    if not raw.startswith("0x"):
        raw = "0x" + raw
    if not re.fullmatch(r"0x([0-9a-fA-F]{2})*", raw):
        raise ValueError("calldata_hex must be even-length hex, optionally 0x-prefixed")
    return bytes.fromhex(raw[2:])


def _http_json(url: str, timeout: int = 15) -> dict[str, Any]:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _binance_public(path: str, timeout: int = 15) -> dict[str, Any]:
    """Binance spot public market data. data-api mirror is geo-friendly."""
    hosts = ("https://api.binance.com", "https://data-api.binance.vision")
    last: Exception | None = None
    for host in hosts:
        try:
            return _http_json(f"{host}{path}", timeout=timeout)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                payload = {"code": exc.code, "msg": body[:200]}
            if payload.get("code") == -1121:  # invalid symbol == not listed
                return payload
            last = exc
        except Exception as exc:
            last = exc
    raise ConnectionError(f"Binance public API unreachable: {last}")


def _normalize_symbol(token_symbol: str) -> str:
    symbol = (token_symbol or "").strip().upper().replace("-", "").replace("_", "")
    if "/" in symbol:
        symbol = symbol.split("/")[0]
    if symbol.endswith("USDT") and len(symbol) > 4:
        symbol = symbol[:-4]
    if not re.fullmatch(r"[A-Z0-9]{2,15}", symbol):
        raise ValueError(f"invalid token symbol: {token_symbol!r}")
    return symbol


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
            )
        previous = current
    return previous[-1]


def _domain_from_url(url: str) -> str:
    from urllib.parse import urlparse

    parsed = urlparse(url if "://" in url else f"https://{url}")
    return (parsed.hostname or "").lower()


# ---------------------------------------------------------------------------
# Tools — wallet
# ---------------------------------------------------------------------------


@mcp.tool()
def init_real_airdrop_wallet() -> dict[str, Any]:
    """Generate and persist a real EVM wallet if none exists; return only the 0x address.

    The private key is written to .env with 0600 permissions and is never returned,
    logged or printed. Safe to call repeatedly: an existing wallet is reused.
    """
    try:
        account, created = _load_account()
    except Exception as exc:
        return _error(str(exc))

    return {
        "ok": True,
        "address": account.address,
        "created": created,
        "key_stored_in": str(ENV_PATH),
        "key_permissions": oct(ENV_PATH.stat().st_mode & 0o777) if ENV_PATH.exists() else None,
        "gitignored": _gitignored(ENV_PATH),
        "private_key_exposed": False,
        "funding_next_steps": {
            "faucets": {
                meta["name"]: meta["faucets"] for meta in NETWORKS.values() if meta["faucets"]
            },
            "note": "Paste the address above into each faucet. Never send real funds.",
        },
        "checked_at": _now(),
    }


@mcp.tool()
def get_wallet_address() -> dict[str, Any]:
    """Return the public 0x wallet address, creating the wallet if it does not exist."""
    try:
        account, created = _load_account()
    except Exception as exc:
        return _error(str(exc))
    return {"ok": True, "address": account.address, "created": created, "checked_at": _now()}


# ---------------------------------------------------------------------------
# Tools — live balances
# ---------------------------------------------------------------------------


@mcp.tool()
def get_live_balances(rpc_url: str = "") -> dict[str, Any]:
    """Query real native + ERC-20 balances for the airdrop wallet on one chain.

    Args:
        rpc_url: Chain RPC. Defaults to DEFAULT_TESTNET_RPC (.env), then Base Sepolia.
    """
    _, meta, url = _resolve_network(rpc_url)
    try:
        account, _ = _load_account()
        w3 = _connect(url)
        live_chain = int(_retry(lambda: w3.eth.chain_id))
    except Exception as exc:
        return _error(str(exc), rpc_url=url, network=meta.get("name"))

    registry_meta = NETWORKS.get(live_chain, meta)
    try:
        native_wei = int(_retry(lambda: w3.eth.get_balance(account.address)))
    except Exception as exc:
        return _error(f"balance query failed: {exc}", rpc_url=url, chain_id=live_chain)

    tokens: list[dict[str, Any]] = []
    for token in TOKENS.get(live_chain, []):
        try:
            contract = w3.eth.contract(
                address=Web3.to_checksum_address(token["address"]), abi=ERC20_ABI
            )
            raw = int(
                _retry(lambda c=contract: c.functions.balanceOf(account.address).call(), attempts=2)
            )
            tokens.append(
                {
                    "symbol": token["symbol"],
                    "address": token["address"],
                    "balance": _format_units(raw, token["decimals"]),
                    "raw": str(raw),
                }
            )
        except Exception as exc:
            tokens.append(
                {"symbol": token["symbol"], "address": token["address"], "error": str(exc)[:160]}
            )

    explorer = registry_meta.get("explorer", "")
    return {
        "ok": True,
        "address": account.address,
        "network": registry_meta.get("name", meta.get("name")),
        "kind": registry_meta.get("kind", "unknown"),
        "chain_id": live_chain,
        "rpc_url": url,
        "rpc_used": _endpoint(w3),
        "native": {
            "symbol": registry_meta.get("native", "ETH"),
            "balance": _format_units(native_wei),
            "raw": str(native_wei),
        },
        "tokens": tokens,
        "explorer": f"{explorer}/address/{account.address}" if explorer else None,
        "faucets": registry_meta.get("faucets", []),
        "checked_at": _now(),
    }


@mcp.tool()
def get_all_live_balances() -> dict[str, Any]:
    """Sweep native balances across every registered testnet (read-only, best effort)."""
    try:
        account, _ = _load_account()
    except Exception as exc:
        return _error(str(exc))

    results: list[dict[str, Any]] = []
    for chain_id, meta in NETWORKS.items():
        if meta["kind"] != "testnet":
            continue
        try:
            w3 = _connect(meta["rpc"], timeout=12)
            wei = int(w3.eth.get_balance(account.address))
            results.append(
                {
                    "network": meta["name"],
                    "chain_id": chain_id,
                    "balance": _format_units(wei),
                    "symbol": meta["native"],
                    "funded": wei > 0,
                }
            )
        except Exception as exc:
            results.append(
                {"network": meta["name"], "chain_id": chain_id, "error": str(exc)[:120]}
            )
    return {
        "ok": True,
        "address": account.address,
        "testnets": results,
        "funded_networks": [r["network"] for r in results if r.get("funded")],
        "checked_at": _now(),
    }


# ---------------------------------------------------------------------------
# Tools — real testnet execution
# ---------------------------------------------------------------------------


@mcp.tool()
def send_live_testnet_tx(
    rpc_url: str,
    to_address: str,
    calldata_hex: str = "0x",
    value_wei: int = 0,
    gas_limit: int = 0,
    wait_for_receipt: bool = True,
    receipt_timeout: int = 120,
) -> dict[str, Any]:
    """Sign and broadcast a REAL transaction on a testnet using free faucet gas.

    Mainnet writes are blocked unless ALLOW_MAINNET_TX=true. The private key never
    leaves this process.

    Args:
        rpc_url: Testnet RPC endpoint.
        to_address: Destination 0x address (contract for quests).
        calldata_hex: ABI-encoded calldata, e.g. 0xa0712d68...
        value_wei: Native value to send, in wei. Keep 0 for quest interactions.
        gas_limit: Manual gas limit; 0 means estimate.
        wait_for_receipt: Block until mined (recommended for proof).
        receipt_timeout: Seconds to wait for the receipt.
    """
    _, meta, url = _resolve_network(rpc_url)
    try:
        account, _ = _load_account()
        w3 = _connect(url)
        live_chain = int(_retry(lambda: w3.eth.chain_id))
    except Exception as exc:
        return _error(str(exc), rpc_url=url)

    if _is_blocked_chain(live_chain):
        return _error(
            "mainnet transaction blocked by zero-capital policy",
            chain_id=live_chain,
            hint="set ALLOW_MAINNET_TX=true only if you deliberately intend to spend real funds",
        )

    try:
        to_checksum = Web3.to_checksum_address(to_address)
        data = _parse_calldata(calldata_hex)
        value = int(value_wei)
        if value < 0:
            raise ValueError("value_wei must be >= 0")
    except Exception as exc:
        return _error(f"invalid transaction input: {exc}")

    balance = int(w3.eth.get_balance(account.address))
    if value > balance:
        return _error(
            "insufficient testnet balance for value transfer",
            balance_wei=str(balance),
            required_wei=str(value),
            faucets=NETWORKS.get(live_chain, meta).get("faucets", []),
        )

    try:
        nonce = int(w3.eth.get_transaction_count(account.address, "pending"))
        tx: dict[str, Any] = {
            "chainId": live_chain,
            "nonce": nonce,
            "to": to_checksum,
            "value": value,
            "data": data,
        }
        if gas_limit > 0:
            tx["gas"] = int(gas_limit)
        else:
            try:
                tx["gas"] = int(w3.eth.estimate_gas({**tx, "from": account.address})) * 12 // 10
            except Exception:
                tx["gas"] = 300_000

        latest = w3.eth.get_block("latest")
        if latest.get("baseFeePerGas") is not None:
            try:
                priority = int(w3.eth.max_priority_fee)
            except Exception:
                priority = w3.to_wei(1, "gwei")
            tx["maxPriorityFeePerGas"] = priority
            tx["maxFeePerGas"] = int(latest["baseFeePerGas"]) * 2 + priority
            tx["type"] = 2
        else:
            tx["gasPrice"] = int(w3.eth.gas_price)
    except Exception as exc:
        return _error(f"failed to build transaction: {exc}")

    try:
        signed = account.sign_transaction(tx)
        raw_tx = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction", None)
        tx_hash = w3.eth.send_raw_transaction(raw_tx)
    except Exception as exc:
        return _error(f"broadcast failed: {exc}", chain_id=live_chain)

    tx_hex = tx_hash.hex()
    if not tx_hex.startswith("0x"):
        tx_hex = "0x" + tx_hex
    explorer = NETWORKS.get(live_chain, meta).get("explorer", "")
    result: dict[str, Any] = {
        "ok": True,
        "broadcast": True,
        "tx_hash": tx_hex,
        "chain_id": live_chain,
        "network": NETWORKS.get(live_chain, meta).get("name", meta.get("name")),
        "rpc_used": _endpoint(w3),
        "from": account.address,
        "to": to_checksum,
        "value_wei": str(value),
        "calldata_bytes": len(data),
        "explorer": f"{explorer}/tx/{tx_hex}" if explorer else None,
        "checked_at": _now(),
    }

    if wait_for_receipt:
        deadline = time.time() + max(15, int(receipt_timeout))
        while time.time() < deadline:
            try:
                receipt = w3.eth.get_transaction_receipt(tx_hash)
            except Exception:
                receipt = None
            if receipt:
                result["receipt"] = {
                    "status": int(receipt.get("status", 0)),
                    "block_number": int(receipt.get("blockNumber", 0)),
                    "gas_used": int(receipt.get("gasUsed", 0)),
                }
                result["confirmed"] = True
                break
            time.sleep(3)
        else:
            result["confirmed"] = False
            result["note"] = "receipt not seen before timeout; check the explorer"

    return result


# ---------------------------------------------------------------------------
# Tools — Binance
# ---------------------------------------------------------------------------


@mcp.tool()
def check_binance_listing_and_price(token_symbol: str) -> dict[str, Any]:
    """Check if a token is listed on Binance and fetch its live USDT price (no API key)."""
    try:
        symbol = _normalize_symbol(token_symbol)
    except ValueError as exc:
        return _error(str(exc))

    pair = f"{symbol}USDT"
    try:
        ticker = _binance_public(f"/api/v3/ticker/24hr?symbol={pair}")
    except Exception as exc:
        return _error(str(exc), pair=pair)

    if ticker.get("code") == -1121 or "lastPrice" not in ticker:
        return {
            "ok": True,
            "listed": False,
            "symbol": symbol,
            "pair": pair,
            "reason": "symbol not found on Binance spot",
            "checked_at": _now(),
        }

    def _f(key: str) -> float | None:
        try:
            return float(ticker[key])
        except (KeyError, TypeError, ValueError):
            return None

    return {
        "ok": True,
        "listed": True,
        "symbol": symbol,
        "pair": pair,
        "price_usdt": _f("lastPrice"),
        "change_24h_pct": _f("priceChangePercent"),
        "high_24h": _f("highPrice"),
        "low_24h": _f("lowPrice"),
        "volume_24h_base": _f("volume"),
        "volume_24h_usdt": _f("quoteVolume"),
        "source": "binance-spot-public",
        "checked_at": _now(),
    }


@mcp.tool()
def get_binance_deposit_address(coin: str, network: str = "") -> dict[str, Any]:
    """Fetch the user's real Binance deposit address (requires BINANCE_API_KEY/SECRET).

    Args:
        coin: Asset ticker, e.g. USDC.
        network: Binance network code, e.g. BEP20, ERC20, BASE, ARB. Empty uses the default.
    """
    api_key = _env_value("BINANCE_API_KEY")
    api_secret = _env_value("BINANCE_API_SECRET")
    if not api_key or not api_secret:
        return _error(
            "Binance API credentials missing",
            hint="add BINANCE_API_KEY and BINANCE_API_SECRET to .env to enable withdrawals",
        )

    try:
        import ccxt
    except ImportError:
        return _error("ccxt is not installed; run pip install -r requirements.txt")

    try:
        exchange = ccxt.binance(
            {"apiKey": api_key, "secret": api_secret, "enableRateLimit": True, "timeout": 20000}
        )
        params = {"network": network.upper()} if network else {}
        payload = exchange.fetch_deposit_address(coin.strip().upper(), params)
    except Exception as exc:
        return _error(f"binance deposit address lookup failed: {exc}")

    return {
        "ok": True,
        "coin": coin.strip().upper(),
        "network": payload.get("network") or network or "default",
        "address": payload.get("address"),
        "tag": payload.get("tag") or None,
        "checked_at": _now(),
    }


@mcp.tool()
def get_binance_account_status() -> dict[str, Any]:
    """Report whether Binance keys are configured and, if so, spot balances (read-only)."""
    api_key = _env_value("BINANCE_API_KEY")
    api_secret = _env_value("BINANCE_API_SECRET")
    configured = bool(api_key and api_secret)
    result: dict[str, Any] = {
        "ok": True,
        "configured": configured,
        "api_key_preview": _redact(api_key, 4) if api_key else None,
        "checked_at": _now(),
    }
    if not configured:
        result["hint"] = "public listing/price checks work without keys; balances need keys"
        return result

    try:
        import ccxt

        exchange = ccxt.binance(
            {"apiKey": api_key, "secret": api_secret, "enableRateLimit": True, "timeout": 20000}
        )
        balance = exchange.fetch_balance()
        totals = {
            asset: float(amount)
            for asset, amount in (balance.get("total") or {}).items()
            if amount and float(amount) > 0
        }
        result["spot_balances"] = totals
    except Exception as exc:
        result["ok"] = False
        result["error"] = f"balance lookup failed: {exc}"
    return result


# ---------------------------------------------------------------------------
# Tools — campaign screening & proof ledger
# ---------------------------------------------------------------------------


@mcp.tool()
def screen_campaign(project: str, url: str, cost_model: str = "free") -> dict[str, Any]:
    """Screen a campaign for zero-capital eligibility and phishing risk before acting.

    Args:
        project: Campaign / project name.
        url: Official campaign URL.
        cost_model: free | testnet | faucet | quest | waitlist | airdrop |
                    deposit | paid_mint | mainnet_gas | purchase
    """
    reasons: list[str] = []
    blocked = False

    normalized_cost = (cost_model or "").strip().lower()
    if any(marker in normalized_cost for marker in PAID_COST_MARKERS):
        blocked = True
        reasons.append(f"rejected: cost model '{cost_model}' requires real capital")

    domain = _domain_from_url(url)
    if not domain:
        blocked = True
        reasons.append("rejected: unparseable URL")
    elif not url.lower().startswith("https://"):
        blocked = True
        reasons.append("rejected: campaign URL is not HTTPS")

    if domain.startswith("xn--") or ".xn--" in domain:
        blocked = True
        reasons.append("rejected: punycode domain (homograph phishing risk)")
    if domain.endswith(SUSPICIOUS_TLDS):
        blocked = True
        reasons.append(f"rejected: suspicious TLD on '{domain}'")

    verified = False
    if domain:
        for official in OFFICIAL_DOMAINS:
            if domain == official or domain.endswith("." + official):
                verified = True
                break
        if not verified:
            for official in OFFICIAL_DOMAINS:
                if _levenshtein(domain, official) <= 2:
                    blocked = True
                    reasons.append(f"rejected: '{domain}' looks like a lookalike of '{official}'")
                    break
            if not blocked:
                reasons.append(
                    f"warning: '{domain}' is not in the trusted-domain list; verify manually"
                )

    return {
        "ok": True,
        "project": project,
        "url": url,
        "domain": domain,
        "cost_model": cost_model,
        "allowed": not blocked,
        "verified_domain": verified,
        "reasons": reasons or ["accepted: zero-cost campaign on a trusted domain"],
        "checked_at": _now(),
    }


@mcp.tool()
def record_airdrop_proof(
    project: str,
    campaign_type: str,
    wallet_address: str,
    proof: str,
    estimated_tge_reward: str = "unknown",
    status: str = "completed",
) -> dict[str, Any]:
    """Append a verifiable row to reports/airdrop_proofs.md.

    Args:
        project: Project name.
        campaign_type: Incentivized Testnet | Faucet | Galxe Quest | Zealy Quest | Waitlist.
        wallet_address: Public 0x address used.
        proof: On-chain tx hash, quest link or waitlist confirmation.
        estimated_tge_reward: Expected TGE allocation, e.g. "~$50-200".
        status: completed | pending | claimed | rejected.
    """
    try:
        address = Web3.to_checksum_address(wallet_address)
    except Exception:
        return _error("wallet_address is not a valid EVM address")

    PROOFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "| Project Name | Type | Public Wallet Address | On-Chain TX Hash / Quest Proof "
        "| Estimated TGE Reward | Status | Recorded (UTC) |\n"
        "|---|---|---|---|---|---|---|\n"
    )
    if not PROOFS_PATH.exists():
        PROOFS_PATH.write_text(
            "# Airdrop Proof Ledger\n\n"
            "Every executed zero-capital campaign is recorded here with verifiable proof.\n"
            "Private keys and API secrets must never appear in this file.\n\n" + header,
            encoding="utf-8",
        )

    def cell(value: str) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ").strip()

    row = (
        f"| {cell(project)} | {cell(campaign_type)} | {address} | {cell(proof)} "
        f"| {cell(estimated_tge_reward)} | {cell(status)} | {_now()} |\n"
    )
    with PROOFS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(row)

    return {
        "ok": True,
        "recorded": True,
        "ledger": str(PROOFS_PATH),
        "row": row.strip(),
        "checked_at": _now(),
    }


@mcp.tool()
def list_airdrop_proofs() -> dict[str, Any]:
    """Return the current proof ledger as markdown plus its file path."""
    if not PROOFS_PATH.exists():
        return {"ok": True, "exists": False, "ledger": str(PROOFS_PATH), "markdown": ""}
    return {
        "ok": True,
        "exists": True,
        "ledger": str(PROOFS_PATH),
        "markdown": PROOFS_PATH.read_text(encoding="utf-8"),
    }


# ---------------------------------------------------------------------------
# Tools — discovery
# ---------------------------------------------------------------------------


@mcp.tool()
def list_supported_networks() -> dict[str, Any]:
    """List registered testnets/mainnets with RPCs, explorers and faucets."""
    return {
        "ok": True,
        "default_rpc": _env_value("DEFAULT_TESTNET_RPC") or DEFAULT_RPC,
        "allow_mainnet_tx": _flag("ALLOW_MAINNET_TX"),
        "testnets": [
            {
                "chain_id": cid,
                "name": meta["name"],
                "native": meta["native"],
                "rpc": meta["rpc"],
                "explorer": meta["explorer"],
                "faucets": meta["faucets"],
            }
            for cid, meta in NETWORKS.items()
            if meta["kind"] == "testnet"
        ],
        "mainnets_read_only": [
            {"chain_id": cid, "name": meta["name"], "rpc": meta["rpc"]}
            for cid, meta in NETWORKS.items()
            if meta["kind"] == "mainnet"
        ],
        "checked_at": _now(),
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
