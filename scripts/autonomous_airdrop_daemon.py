#!/usr/bin/env python3
"""24/7 autonomous zero-capital airdrop hunter.

One cycle:
  1. wallet  — load or create the real EVM wallet, prove signing works offline
  2. balances — live native balances on the configured testnets
  3. discover — public RSS feeds + curated zero-cost campaigns (+ optional Playwright)
  4. faucets  — API adapter, Playwright adapter, or prefilled manual claim URL
  5. check-in — one real 0-value self-transfer per chain per day (needs faucet gas)
  6. Binance  — listing/price monitor with on-chain balance check for cash-out
  7. report   — append a timestamped section to AIRDROP_TRACKER.md

Hard guarantees:
  * ALLOW_MAINNET_TX stays false; writes go through the MCP server's testnet guard.
  * The private key is never logged or written outside .env.
  * Every phase is isolated: one failing feed or RPC never aborts the run.

Usage:
    python scripts/autonomous_airdrop_daemon.py --once
    python scripts/autonomous_airdrop_daemon.py --once --dry-run
    python scripts/autonomous_airdrop_daemon.py --loop --interval 14400
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from eth_account import Account  # noqa: E402
from web3 import Web3  # noqa: E402

from mcp_servers import live_airdrop_mcp as mcp  # noqa: E402

TRACKER_PATH = PROJECT_ROOT / "AIRDROP_TRACKER.md"
CONFIG_PATH = PROJECT_ROOT / "config" / "airdrop_daemon.json"
STATE_DIR = PROJECT_ROOT / ".state"
STATE_PATH = STATE_DIR / "daemon_state.json"
LOCK_PATH = STATE_DIR / "daemon.lock"
LOG_DIR = PROJECT_ROOT / "logs"

DEFAULT_CONFIG: dict[str, Any] = {
    "balance_networks": ["https://sepolia.base.org"],
    "checkin": {
        "enabled": True,
        "networks": ["https://sepolia.base.org"],
        "value_wei": 0,
        "gas_limit": 21000,
        "max_per_day": 1,
    },
    "faucets": [],
    "discovery": {
        "rss_feeds": [],
        "keywords": ["airdrop", "testnet", "faucet", "waitlist", "quest"],
        "max_items_per_feed": 40,
        "max_reported": 20,
        "curated_campaigns": [],
        "playwright": {"enabled": False, "urls": [], "timeout_ms": 30000},
    },
    "tracked_tokens": [],
}

CAPITAL_MARKERS = ("deposit", "paid", "purchase", "buy ", "minimum balance", "stake eth")

log = logging.getLogger("airdrop-daemon")


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def day_key(moment: datetime | None = None) -> str:
    return (moment or utcnow()).date().isoformat()


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if key.startswith("$"):
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        return DEFAULT_CONFIG
    data = json.loads(path.read_text(encoding="utf-8"))
    return deep_merge(DEFAULT_CONFIG, data)


def md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def http_get(url: str, timeout: int = 20) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; exelyn-airdrop-agent/1.1)",
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


# ---------------------------------------------------------------------------
# State & lock
# ---------------------------------------------------------------------------


def read_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"checkins": {}, "seen_campaigns": [], "runs": 0}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"checkins": {}, "seen_campaigns": [], "runs": 0}


def write_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state["seen_campaigns"] = state.get("seen_campaigns", [])[-500:]
    tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def acquire_lock():
    """Exclusive, non-blocking lock. Returns the handle or None if already held."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handle = LOCK_PATH.open("w")
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (ImportError, BlockingIOError, OSError):
        handle.close()
        return None
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def setup_logging(verbose: bool = False) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(LOG_DIR / "daemon.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
        force=True,
    )


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def parse_rss(payload: bytes) -> list[dict[str, str]]:
    root = ET.fromstring(payload)
    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        description = re.sub(r"<[^>]+>", " ", item.findtext("description") or "")
        if title and link:
            items.append(
                {
                    "title": title,
                    "link": link,
                    "published": (item.findtext("pubDate") or "").strip(),
                    "summary": " ".join(description.split())[:280],
                }
            )
    return items


def match_keywords(text: str, keywords: list[str]) -> list[str]:
    lowered = text.lower()
    return [keyword for keyword in keywords if keyword.lower() in lowered]


def campaign_fingerprint(link: str) -> str:
    return hashlib.sha1(link.strip().lower().encode("utf-8")).hexdigest()[:16]


def campaign_cost_model(title: str, summary: str) -> str:
    text = f"{title} {summary}".lower()
    if any(marker in text for marker in CAPITAL_MARKERS):
        return "paid_or_deposit"
    if "faucet" in text:
        return "faucet"
    if "waitlist" in text:
        return "waitlist"
    if "testnet" in text:
        return "testnet"
    if "quest" in text or "galxe" in text or "zealy" in text:
        return "quest"
    return "airdrop"


def discover_rss(config: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    discovery = config["discovery"]
    keywords = discovery["keywords"]
    excludes = [pattern.lower() for pattern in discovery.get("exclude_url_patterns", [])]
    seen = set(state.get("seen_campaigns", []))
    found: list[dict[str, Any]] = []

    for feed in discovery.get("rss_feeds", []):
        try:
            items = parse_rss(http_get(feed))
        except Exception as exc:
            log.warning("feed failed %s: %s", feed, exc)
            continue
        for item in items[: int(discovery.get("max_items_per_feed", 40))]:
            if any(pattern in item["link"].lower() for pattern in excludes):
                continue
            hits = match_keywords(f"{item['title']} {item['summary']}", keywords)
            if not hits:
                continue
            fingerprint = campaign_fingerprint(item["link"])
            cost = campaign_cost_model(item["title"], item["summary"])
            screening = mcp.screen_campaign(item["title"][:80], item["link"], cost)
            found.append(
                {
                    "project": item["title"][:90],
                    "type": cost,
                    "automation": "research",
                    "url": item["link"],
                    "source": feed,
                    "published": item["published"],
                    "matched": ", ".join(hits[:4]),
                    "screening": screening,
                    "is_new": fingerprint not in seen,
                    "fingerprint": fingerprint,
                }
            )
            seen.add(fingerprint)
    state["seen_campaigns"] = sorted(seen)
    return found


def discover_curated(config: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for entry in config["discovery"].get("curated_campaigns", []):
        screening = mcp.screen_campaign(
            entry.get("project", ""), entry.get("url", ""), entry.get("cost_model", "free")
        )
        results.append(
            {
                "project": entry.get("project", ""),
                "type": entry.get("type", entry.get("cost_model", "")),
                "automation": entry.get("automation", "manual"),
                "url": entry.get("url", ""),
                "source": "curated",
                "published": "",
                "matched": "curated",
                "screening": screening,
                "is_new": False,
                "fingerprint": campaign_fingerprint(entry.get("url", "")),
            }
        )
    return results


def discover_playwright(config: dict[str, Any]) -> list[dict[str, Any]]:
    settings = config["discovery"].get("playwright", {})
    if not settings.get("enabled") or not settings.get("urls"):
        return []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.warning("playwright not installed; skipping browser discovery")
        return []

    keywords = config["discovery"]["keywords"]
    found: list[dict[str, Any]] = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            for url in settings["urls"]:
                try:
                    page.goto(url, timeout=int(settings.get("timeout_ms", 30000)))
                    body = page.inner_text("body")[:20000]
                    hits = match_keywords(body, keywords)
                    screening = mcp.screen_campaign(url, url, "quest")
                    if hits:
                        found.append(
                            {
                                "project": page.title()[:90] or url,
                                "type": "scraped",
                                "url": url,
                                "source": "playwright",
                                "published": "",
                                "matched": ", ".join(hits[:4]),
                                "screening": screening,
                                "is_new": True,
                                "fingerprint": campaign_fingerprint(url),
                            }
                        )
                except Exception as exc:
                    log.warning("playwright failed %s: %s", url, exc)
            browser.close()
    except Exception as exc:
        log.warning("playwright unavailable: %s", exc)
    return found


# ---------------------------------------------------------------------------
# Wallet, balances, check-in
# ---------------------------------------------------------------------------


def signing_self_test() -> dict[str, Any]:
    """Prove the key can sign without broadcasting anything."""
    account, _ = mcp._load_account()
    tx = {
        "chainId": 84532,
        "nonce": 0,
        "to": account.address,
        "value": 0,
        "gas": 21000,
        "maxFeePerGas": 1_000_000_000,
        "maxPriorityFeePerGas": 100_000_000,
        "type": 2,
    }
    signed = account.sign_transaction(tx)
    raw = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction", None)
    recovered = Account.recover_transaction(raw)
    return {"ok": recovered == account.address, "recovered": recovered}


def collect_balances(config: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for rpc in config.get("balance_networks", []):
        result = mcp.get_live_balances(rpc)
        results.append(result)
        if result.get("ok"):
            log.info(
                "balance %s: %s %s",
                result.get("network"),
                result["native"]["balance"],
                result["native"]["symbol"],
            )
        else:
            log.warning("balance failed %s: %s", rpc, result.get("error"))
    return results


def already_checked_in(tracker_text: str, chain_id: int, day: str) -> bool:
    return f"<!-- checkin:{chain_id}:{day} -->" in tracker_text


def run_checkins(
    config: dict[str, Any], tracker_text: str, dry_run: bool
) -> list[dict[str, Any]]:
    settings = config.get("checkin", {})
    if not settings.get("enabled", True):
        return [{"status": "disabled"}]

    account, _ = mcp._load_account()
    results: list[dict[str, Any]] = []
    day = day_key()

    for rpc in settings.get("networks", []):
        chain_id, meta, _ = mcp._resolve_network(rpc)
        name = meta.get("name", rpc)
        entry: dict[str, Any] = {"network": name, "chain_id": chain_id, "rpc": rpc, "day": day}

        if chain_id is None:
            entry["status"] = "unknown_network"
            results.append(entry)
            continue
        if already_checked_in(tracker_text, chain_id, day):
            entry["status"] = "already_done_today"
            results.append(entry)
            continue

        balance = mcp.get_live_balances(rpc)
        if not balance.get("ok"):
            entry["status"] = "rpc_error"
            entry["error"] = balance.get("error")
            results.append(entry)
            continue

        native_wei = int(balance["native"]["raw"])
        entry["balance"] = balance["native"]["balance"]
        if native_wei == 0:
            entry["status"] = "awaiting_faucet_funds"
            entry["faucets"] = balance.get("faucets", [])
            results.append(entry)
            continue
        if dry_run:
            entry["status"] = "dry_run_skipped"
            results.append(entry)
            continue

        tx = mcp.send_live_testnet_tx(
            rpc_url=rpc,
            to_address=account.address,
            calldata_hex="0x",
            value_wei=int(settings.get("value_wei", 0)),
            gas_limit=int(settings.get("gas_limit", 21000)),
            wait_for_receipt=True,
            receipt_timeout=90,
        )
        if tx.get("ok"):
            entry["status"] = "confirmed" if tx.get("confirmed") else "broadcast_pending"
            entry["tx_hash"] = tx.get("tx_hash")
            entry["explorer"] = tx.get("explorer")
            log.info("check-in %s: %s", name, tx.get("tx_hash"))
        else:
            entry["status"] = "failed"
            entry["error"] = tx.get("error")
            log.warning("check-in %s failed: %s", name, tx.get("error"))
        results.append(entry)
    return results


# ---------------------------------------------------------------------------
# Faucets
# ---------------------------------------------------------------------------


def prefill_address(url: str, address: str) -> str:
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}address={address}"


def claim_faucet(faucet: dict[str, Any], address: str, dry_run: bool) -> dict[str, Any]:
    mode = faucet.get("mode", "manual")
    entry: dict[str, Any] = {
        "name": faucet.get("name", "faucet"),
        "chain_id": faucet.get("chain_id"),
        "mode": mode,
        "url": prefill_address(faucet.get("url", ""), address),
        "note": faucet.get("note", ""),
    }

    if faucet.get("enabled", True) is False:
        entry["status"] = "skipped_requires_capital"
        return entry

    if dry_run or mode == "manual":
        entry["status"] = "manual_required"
        return entry

    if mode == "api":
        api = faucet.get("api", {})
        endpoint = api.get("url") or faucet.get("url")
        payload = json.dumps(api.get("payload", {"address": address})).replace("{address}", address)
        request = urllib.request.Request(
            endpoint,
            data=payload.encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "exelyn-airdrop-agent/1.1"},
            method=api.get("method", "POST"),
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                body = response.read().decode("utf-8", "replace")[:300]
                entry["status"] = "claimed" if 200 <= response.status < 300 else "failed"
                entry["response"] = body
        except Exception as exc:
            entry["status"] = "failed"
            entry["error"] = str(exc)[:200]
        return entry

    if mode == "playwright":
        entry.update(_claim_with_playwright(faucet, address))
        return entry

    entry["status"] = "unknown_mode"
    return entry


def _claim_with_playwright(faucet: dict[str, Any], address: str) -> dict[str, Any]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"status": "playwright_missing"}

    timeout = int(faucet.get("timeout_ms", 30000))
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(faucet["url"], timeout=timeout)
            filled = False
            for handle in page.query_selector_all("input"):
                placeholder = (handle.get_attribute("placeholder") or "").lower()
                if "address" in placeholder or "wallet" in placeholder:
                    handle.fill(address)
                    filled = True
                    break
            if not filled:
                browser.close()
                return {"status": "manual_required", "reason": "no address input found"}

            for label in ("Faucet", "Send", "Claim", "Request"):
                button = page.get_by_role("button", name=re.compile(label, re.I))
                if button.count():
                    button.first.click(timeout=10000)
                    break
            page.wait_for_timeout(5000)
            body = page.inner_text("body").lower()
            browser.close()
            if "captcha" in body or "recaptcha" in body or "hcaptcha" in body:
                return {"status": "blocked_by_captcha"}
            if "success" in body or "sent" in body or "received" in body:
                return {"status": "claimed"}
            return {"status": "manual_required", "reason": "outcome unclear"}
    except Exception as exc:
        return {"status": "failed", "error": str(exc)[:200]}


# ---------------------------------------------------------------------------
# Binance monitor
# ---------------------------------------------------------------------------


def classify_token(listed: bool | None, balance: float | None) -> str:
    if listed and balance and balance > 0:
        return "READY_TO_CASH_OUT"
    if listed:
        return "LISTED_NO_BALANCE"
    if listed is None:
        return "UNKNOWN"
    return "NOT_LISTED"


def token_balance(token: dict[str, Any]) -> float | None:
    chain_id = token.get("chain_id")
    contract = token.get("contract")
    if not chain_id or not contract or chain_id not in mcp.NETWORKS:
        return None
    try:
        account, _ = mcp._load_account()
        w3 = mcp._connect(mcp.NETWORKS[chain_id]["rpc"], timeout=15)
        erc20 = w3.eth.contract(address=Web3.to_checksum_address(contract), abi=mcp.ERC20_ABI)
        raw = int(erc20.functions.balanceOf(account.address).call())
        return raw / (10 ** int(token.get("decimals", 18)))
    except Exception as exc:
        log.debug("token balance failed %s: %s", token.get("symbol"), exc)
        return None


def monitor_tokens(config: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for token in config.get("tracked_tokens", []):
        symbol = token.get("symbol", "")
        market = mcp.check_binance_listing_and_price(symbol)
        listed = market.get("listed") if market.get("ok") else None
        balance = token_balance(token)
        status = classify_token(listed, balance)
        results.append(
            {
                "symbol": symbol,
                "project": token.get("project", ""),
                "listed": listed,
                "price_usdt": market.get("price_usdt"),
                "change_24h": market.get("change_24h_pct"),
                "wallet_balance": balance,
                "status": status,
            }
        )
        if status == "READY_TO_CASH_OUT":
            log.warning("CASH-OUT READY: %s balance=%s", symbol, balance)
    return results


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def _ensure_tracker() -> str:
    if not TRACKER_PATH.exists():
        TRACKER_PATH.write_text(
            "# AIRDROP TRACKER — Autonomous Zero-Capital Hunter\n\n"
            "Generated automatically by `scripts/autonomous_airdrop_daemon.py`.\n"
            "Never contains private keys or API secrets — public addresses and tx hashes only.\n",
            encoding="utf-8",
        )
    return TRACKER_PATH.read_text(encoding="utf-8")


def render_report(run: dict[str, Any]) -> str:
    lines: list[str] = []
    stamp = run["started_at"]
    lines.append(
        f"\n---\n\n<!-- run:{stamp} -->\n<!-- fp:{run['fingerprint']} -->\n"
        f"## Run {stamp.replace('T', ' ')[:19]} UTC\n"
    )
    lines.append(
        f"**Mode:** {run['mode']} · **Wallet:** `{run['address']}` · "
        f"**Mainnet writes:** {'ENABLED' if run['allow_mainnet'] else 'disabled'} · "
        f"**Duration:** {run['duration_s']}s\n"
    )

    lines.append("### Wallet & balances\n")
    lines.append("| Network | Chain ID | Native Balance | Status |")
    lines.append("|---|---|---|---|")
    for item in run["balances"]:
        if item.get("ok"):
            lines.append(
                f"| {md_cell(item.get('network'))} | {item.get('chain_id')} | "
                f"{item['native']['balance']} {item['native']['symbol']} | OK |"
            )
        else:
            lines.append(
                f"| {md_cell(item.get('network', 'unknown'))} | - | - | "
                f"{md_cell(item.get('error'))} |"
            )
    lines.append("")

    lines.append("### Daily on-chain check-in\n")
    lines.append("| Network | Status | TX Hash | Explorer |")
    lines.append("|---|---|---|---|")
    for item in run["checkins"]:
        if item.get("status") == "disabled":
            lines.append("| all | disabled in config | - | - |")
            continue
        lines.append(
            f"| {md_cell(item.get('network'))} | {md_cell(item.get('status'))} | "
            f"{md_cell(item.get('tx_hash', '-'))} | {md_cell(item.get('explorer', '-'))} |"
        )
    lines.append("")
    for item in run["checkins"]:
        if item.get("chain_id") and item.get("status") in {"confirmed", "broadcast_pending"}:
            lines.append(f"<!-- checkin:{item['chain_id']}:{item['day']} -->")
    lines.append("")

    lines.append("### Faucets\n")
    lines.append("| Faucet | Chain ID | Mode | Status | Claim URL |")
    lines.append("|---|---|---|---|---|")
    for item in run["faucets"]:
        lines.append(
            f"| {md_cell(item['name'])} | {item.get('chain_id', '-')} | {md_cell(item['mode'])} | "
            f"{md_cell(item['status'])} | {md_cell(item['url'])} |"
        )
    lines.append("")

    lines.append("### Discovered zero-cost campaigns\n")
    lines.append("| Project | Type | Mode | Allowed | New | Source | Link |")
    lines.append("|---|---|---|---|---|---|---|")
    for item in run["campaigns"][: int(run["max_reported"])]:
        allowed = "yes" if item["screening"].get("allowed") else "no"
        lines.append(
            f"| {md_cell(item['project'][:70])} | {md_cell(item['type'])} | "
            f"{item.get('automation', 'manual')} | {allowed} | "
            f"{'yes' if item['is_new'] else 'no'} | {md_cell(item['source'][:40])} | "
            f"{md_cell(item['url'])} |"
        )
    if not run["campaigns"]:
        lines.append("| - | - | - | - | - | no new items | - |")
    lines.append("")

    lines.append("### Binance listing & TGE monitor\n")
    lines.append("| Token | Project | Listed | Price (USDT) | 24h % | Wallet Balance | Status |")
    lines.append("|---|---|---|---|---|---|---|")
    for item in run["tokens"]:
        price = f"{item['price_usdt']:.6g}" if item.get("price_usdt") else "-"
        change = f"{item['change_24h']:.2f}" if item.get("change_24h") is not None else "-"
        balance = f"{item['wallet_balance']:.6f}" if item.get("wallet_balance") is not None else "-"
        lines.append(
            f"| {md_cell(item['symbol'])} | {md_cell(item['project'])} | "
            f"{'yes' if item['listed'] else 'no'} | {price} | {change} | {balance} | "
            f"{item['status']} |"
        )
    lines.append("")

    lines.append("### Alerts\n")
    if run["alerts"]:
        lines.extend(f"- {alert}" for alert in run["alerts"])
    else:
        lines.append("- none")
    lines.append("")

    lines.append(f"**Signing self-test:** {'PASS' if run['signing_ok'] else 'FAIL'} · ")
    lines.append(f"**Errors:** {len(run['errors'])}\n")
    if run["errors"]:
        lines.extend(f"- `{error}`" for error in run["errors"][:10])
    return "\n".join(lines)


def run_fingerprint(run: dict[str, Any]) -> str:
    """Stable hash of meaningful state. Prices are excluded on purpose."""
    payload = {
        "address": run["address"],
        "balances": [
            (item.get("chain_id"), item.get("native", {}).get("raw"))
            for item in run["balances"]
            if item.get("ok")
        ],
        "checkins": [
            (item.get("chain_id"), item.get("status"), item.get("tx_hash"))
            for item in run["checkins"]
        ],
        "campaigns": sorted(item["fingerprint"] for item in run["campaigns"]),
        "tokens": [(item["symbol"], item["listed"], item["status"]) for item in run["tokens"]],
        "alerts": sorted(run["alerts"]),
        "signing": run["signing_ok"],
    }
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha1(encoded).hexdigest()[:16]


def last_report_meta(tracker_text: str) -> tuple[str | None, str | None]:
    """Read the last report timestamp and fingerprint from the committed tracker."""
    stamps = re.findall(r"<!-- run:([^ ]+) -->", tracker_text)
    fingerprints = re.findall(r"<!-- fp:([0-9a-f]+) -->", tracker_text)
    return (stamps[-1] if stamps else None, fingerprints[-1] if fingerprints else None)


def should_write_report(
    last_stamp: str | None,
    last_fingerprint: str | None,
    fingerprint: str,
    now: datetime,
    interval_minutes: int,
) -> bool:
    if not last_stamp or not last_fingerprint:
        return True
    if fingerprint != last_fingerprint:
        return True
    try:
        last = datetime.fromisoformat(last_stamp)
    except ValueError:
        return True
    return (now - last).total_seconds() >= interval_minutes * 60


def append_tracker(section: str) -> None:
    _ensure_tracker()
    with TRACKER_PATH.open("a", encoding="utf-8") as handle:
        handle.write(section)


# ---------------------------------------------------------------------------
# Cycle
# ---------------------------------------------------------------------------


def run_cycle(
    config: dict[str, Any], dry_run: bool, mode: str, force_report: bool = False
) -> dict[str, Any]:
    started = utcnow()
    tracker_text = _ensure_tracker()
    state = read_state()
    errors: list[str] = []
    alerts: list[str] = []

    try:
        account, created = mcp._load_account()
    except Exception as exc:
        log.error("wallet error: %s", exc)
        raise
    address = account.address
    if created:
        log.warning("new wallet generated: %s", address)

    try:
        signing = signing_self_test()
    except Exception as exc:
        signing = {"ok": False}
        errors.append(f"signing self-test: {exc}")

    try:
        balances = collect_balances(config)
    except Exception as exc:
        balances = []
        errors.append(f"balances: {exc}")

    try:
        campaigns = discover_curated(config)
        campaigns += discover_rss(config, state)
        campaigns += discover_playwright(config)
    except Exception as exc:
        campaigns = []
        errors.append(f"discovery: {exc}")

    rejected = [c for c in campaigns if not c["screening"].get("allowed")]
    for item in rejected[:5]:
        alerts.append(f"REJECTED campaign ({item['screening']['reasons'][0]}): {item['url']}")

    try:
        faucets = [claim_faucet(faucet, address, dry_run) for faucet in config.get("faucets", [])]
    except Exception as exc:
        faucets = []
        errors.append(f"faucets: {exc}")

    try:
        checkins = run_checkins(config, tracker_text, dry_run)
    except Exception as exc:
        checkins = [{"status": "error", "network": "all", "error": str(exc)}]
        errors.append(f"checkins: {exc}")
    for item in checkins:
        if item.get("status") == "awaiting_faucet_funds":
            alerts.append(
                f"WALLET UNFUNDED on {item['network']} — claim a faucet: "
                + ", ".join(item.get("faucets", [])[:2])
            )
        elif item.get("status") == "failed":
            alerts.append(f"CHECK-IN FAILED on {item['network']}: {item.get('error')}")

    try:
        tokens = monitor_tokens(config)
    except Exception as exc:
        tokens = []
        errors.append(f"binance: {exc}")
    for item in tokens:
        if item["status"] == "READY_TO_CASH_OUT":
            alerts.append(
                f"READY_TO_CASH_OUT: {item['symbol']} balance={item['wallet_balance']} "
                f"price={item.get('price_usdt')} USDT"
            )

    finished = utcnow()
    run = {
        "mode": mode,
        "started_at": started.isoformat(timespec="seconds"),
        "duration_s": int((finished - started).total_seconds()),
        "address": address,
        "allow_mainnet": mcp._flag("ALLOW_MAINNET_TX"),
        "balances": balances,
        "checkins": checkins,
        "faucets": faucets,
        "campaigns": campaigns,
        "tokens": tokens,
        "alerts": alerts,
        "errors": errors,
        "signing_ok": bool(signing.get("ok")),
        "max_reported": config["discovery"].get("max_reported", 20),
    }

    run["fingerprint"] = run_fingerprint(run)
    interval = int(config.get("report", {}).get("min_interval_minutes", 360))
    last_stamp, last_fingerprint = last_report_meta(tracker_text)
    write_report = force_report or should_write_report(
        last_stamp, last_fingerprint, run["fingerprint"], finished, interval
    )

    section = render_report(run)
    if dry_run:
        log.info("dry run: tracker not written")
        print(section)
    elif write_report:
        append_tracker(section)
        log.info("tracker updated: %s", TRACKER_PATH)
    else:
        log.info(
            "report throttled: no material change (heartbeat every %s min)", interval
        )

    state["runs"] = int(state.get("runs", 0)) + 1
    state["last_run"] = run["started_at"]
    state["last_address"] = address
    for item in checkins:
        if item.get("status") in {"confirmed", "broadcast_pending"} and item.get("chain_id"):
            state.setdefault("checkins", {})[str(item["chain_id"])] = item["day"]
    if not dry_run:
        write_state(state)

    log.info(
        "cycle done in %ss: %d balances, %d campaigns, %d tokens, %d alerts",
        run["duration_s"],
        len(balances),
        len(campaigns),
        len(tokens),
        len(alerts),
    )
    return run


def main() -> int:
    parser = argparse.ArgumentParser(description="24/7 zero-capital airdrop daemon")
    parser.add_argument("--once", action="store_true", help="run one cycle (default)")
    parser.add_argument("--loop", action="store_true", help="run forever")
    parser.add_argument("--interval", type=int, default=4 * 3600, help="loop interval seconds")
    parser.add_argument("--dry-run", action="store_true", help="no transactions, no tracker write")
    parser.add_argument("--playwright", action="store_true", help="force browser discovery/claims")
    parser.add_argument(
        "--force-report",
        action="store_true",
        help="write the tracker even when nothing changed",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    setup_logging(args.verbose)
    config = load_config()
    if args.playwright:
        config["discovery"].setdefault("playwright", {})["enabled"] = True

    if os.getenv("GITHUB_ACTIONS") == "true" and not mcp._env_value("AIRDROP_PRIVATE_KEY"):
        log.error(
            "AIRDROP_PRIVATE_KEY is missing in GitHub Actions. Add it under "
            "Settings > Secrets and variables > Actions."
        )
        return 2

    lock = acquire_lock()
    if lock is None:
        log.warning("another daemon instance holds the lock; skipping this cycle")
        return 0

    mode = "github-actions" if os.getenv("GITHUB_ACTIONS") == "true" else "local"
    exit_code = 0
    try:
        if args.loop:
            failures = 0
            while True:
                try:
                    run_cycle(config, args.dry_run, mode, args.force_report)
                    failures = 0
                    sleep_for = max(60, args.interval)
                except Exception as exc:
                    failures += 1
                    sleep_for = min(max(60, args.interval) * (2**failures), 12 * 3600)
                    log.error(
                        "cycle failed (%d in a row): %s — retry in %ss",
                        failures,
                        exc,
                        sleep_for,
                    )
                time.sleep(sleep_for)
        else:
            run_cycle(config, args.dry_run, mode, args.force_report)
    except Exception as exc:
        log.error("fatal: %s", exc)
        exit_code = 1
    finally:
        lock.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
