"""Offline tests for the autonomous airdrop daemon.

Network is never touched: MCP calls and HTTP fetches are monkeypatched. The
integration test drives a full cycle and asserts the tracker output.
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest
from eth_account import Account

import scripts.autonomous_airdrop_daemon as daemon

SAMPLE_RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item>
    <title>Free testnet airdrop: Base Sepolia quest is live</title>
    <link>https://galxe.com/quest/abc</link>
    <pubDate>Sun, 13 Dec 2026 01:00:00 +0000</pubDate>
    <description>&lt;p&gt;Complete the free quest and claim points.&lt;/p&gt;</description>
  </item>
  <item>
    <title>Bitcoin price prediction</title>
    <link>https://example.com/btc</link>
    <pubDate>Sun, 13 Dec 2026 02:00:00 +0000</pubDate>
    <description>No campaign here.</description>
  </item>
</channel></rss>"""


def test_deep_merge_keeps_defaults():
    merged = daemon.deep_merge({"a": 1, "b": {"c": 2, "d": 3}}, {"b": {"c": 9}, "$comment": "x"})
    assert merged == {"a": 1, "b": {"c": 9, "d": 3}}


def test_load_config_merges_file(tmp_path):
    config_file = tmp_path / "daemon.json"
    config_file.write_text('{"checkin": {"enabled": false}, "tracked_tokens": [{"symbol": "X"}]}')
    config = daemon.load_config(config_file)
    assert config["checkin"]["enabled"] is False
    assert config["checkin"]["networks"] == daemon.DEFAULT_CONFIG["checkin"]["networks"]
    assert config["tracked_tokens"] == [{"symbol": "X"}]


def test_parse_rss_and_keyword_filter():
    items = daemon.parse_rss(SAMPLE_RSS)
    assert len(items) == 2
    assert items[0]["link"] == "https://galxe.com/quest/abc"
    assert "free quest" in items[0]["summary"].lower()

    hits = daemon.match_keywords(f"{items[0]['title']} {items[0]['summary']}", ["airdrop", "quest"])
    assert "airdrop" in hits and "quest" in hits
    assert daemon.match_keywords(items[1]["title"], ["airdrop", "quest"]) == []


def test_campaign_cost_model_flags_paid():
    assert daemon.campaign_cost_model("Free testnet airdrop", "") == "testnet"
    assert daemon.campaign_cost_model("Faucet for Base Sepolia", "") == "faucet"
    assert daemon.campaign_cost_model("Waitlist opens", "") == "waitlist"
    assert daemon.campaign_cost_model("Airdrop with $50 deposit required", "") == "paid_or_deposit"


def test_already_checked_in_marker():
    text = "| Base Sepolia | confirmed | 0x1 | ... |\n<!-- checkin:84532:2026-12-13 -->\n"
    assert daemon.already_checked_in(text, 84532, "2026-12-13") is True
    assert daemon.already_checked_in(text, 84532, "2026-12-14") is False
    assert daemon.already_checked_in(text, 11155111, "2026-12-13") is False


@pytest.mark.parametrize(
    ("listed", "balance", "expected"),
    [
        (True, 12.5, "READY_TO_CASH_OUT"),
        (True, 0.0, "LISTED_NO_BALANCE"),
        (True, None, "LISTED_NO_BALANCE"),
        (False, 0.0, "NOT_LISTED"),
        (None, None, "UNKNOWN"),
    ],
)
def test_classify_token(listed, balance, expected):
    assert daemon.classify_token(listed, balance) == expected


def test_prefill_address():
    assert daemon.prefill_address("https://faucet.io/x", "0xabc") == "https://faucet.io/x?address=0xabc"
    assert (
        daemon.prefill_address("https://faucet.io/x?network=base", "0xabc")
        == "https://faucet.io/x?network=base&address=0xabc"
    )


def test_render_report_contains_sections_and_no_secret():
    run = {
        "mode": "test",
        "started_at": "2026-12-13T03:00:00+00:00",
        "duration_s": 1,
        "address": "0x" + "ab" * 20,
        "allow_mainnet": False,
        "balances": [
            {
                "ok": True,
                "network": "Base Sepolia",
                "chain_id": 84532,
                "native": {"balance": "0.010000", "symbol": "ETH"},
            }
        ],
        "checkins": [
            {
                "network": "Base Sepolia",
                "chain_id": 84532,
                "day": "2026-12-13",
                "status": "confirmed",
                "tx_hash": "0x" + "cd" * 32,
                "explorer": "https://sepolia.basescan.org/tx/0xcd",
            }
        ],
        "faucets": [
            {
                "name": "Alchemy",
                "chain_id": 84532,
                "mode": "manual",
                "status": "manual_required",
                "url": "https://faucet?address=0xab",
            }
        ],
        "campaigns": [],
        "tokens": [
            {
                "symbol": "ARB",
                "project": "Arbitrum",
                "listed": True,
                "price_usdt": 1.2,
                "change_24h": -1.5,
                "wallet_balance": 0.0,
                "status": "LISTED_NO_BALANCE",
            }
        ],
        "alerts": ["READY_TO_CASH_OUT: X"],
        "errors": [],
        "signing_ok": True,
        "max_reported": 20,
        "fingerprint": "deadbeef",
    }
    report = daemon.render_report(run)
    assert "### Wallet & balances" in report
    assert "### Daily on-chain check-in" in report
    assert "<!-- checkin:84532:2026-12-13 -->" in report
    assert "### Binance listing & TGE monitor" in report
    assert "LISTED_NO_BALANCE" in report
    assert "READY_TO_CASH_OUT: X" in report
    assert "PRIVATE_KEY" not in report


def test_append_tracker_creates_header(tmp_path, monkeypatch):
    tracker = tmp_path / "AIRDROP_TRACKER.md"
    monkeypatch.setattr(daemon, "TRACKER_PATH", tracker)
    daemon.append_tracker("hello")
    text = tracker.read_text()
    assert "AIRDROP TRACKER" in text
    assert text.rstrip().endswith("hello")


def test_run_cycle_end_to_end(tmp_path, monkeypatch):
    tracker = tmp_path / "AIRDROP_TRACKER.md"
    monkeypatch.setattr(daemon, "TRACKER_PATH", tracker)
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / ".state")
    monkeypatch.setattr(daemon, "STATE_PATH", tmp_path / ".state" / "state.json")

    account = Account.create()
    monkeypatch.setattr(daemon.mcp, "_load_account", lambda: (account, False))
    monkeypatch.setattr(
        daemon, "_ensure_tracker", lambda: tracker.read_text() if tracker.exists() else ""
    )
    monkeypatch.setattr(daemon, "http_get", lambda url, timeout=20: SAMPLE_RSS)
    monkeypatch.setattr(
        daemon.mcp,
        "get_live_balances",
        lambda rpc: {
            "ok": True,
            "network": "Base Sepolia",
            "chain_id": 84532,
            "native": {"balance": "0.010000", "symbol": "ETH", "raw": "10000000000000000"},
            "faucets": [],
        },
    )
    monkeypatch.setattr(
        daemon.mcp,
        "send_live_testnet_tx",
        lambda **kwargs: {
            "ok": True,
            "confirmed": True,
            "tx_hash": "0x" + "ef" * 32,
            "explorer": "https://sepolia.basescan.org/tx/0xef",
        },
    )
    monkeypatch.setattr(
        daemon.mcp,
        "check_binance_listing_and_price",
        lambda symbol: {"ok": True, "listed": True, "price_usdt": 2.5, "change_24h_pct": 1.0},
    )
    monkeypatch.setattr(daemon, "token_balance", lambda token: 0.0)

    config = {
        "balance_networks": ["https://sepolia.base.org"],
        "checkin": {
            "enabled": True,
            "networks": ["https://sepolia.base.org"],
            "value_wei": 0,
            "gas_limit": 21000,
        },
        "faucets": [
            {
                "name": "Alchemy",
                "chain_id": 84532,
                "url": "https://www.alchemy.com/faucets/base-sepolia",
                "mode": "manual",
            }
        ],
        "discovery": {
            "rss_feeds": ["https://feed.example/rss"],
            "keywords": ["airdrop", "quest"],
            "max_items_per_feed": 10,
            "max_reported": 5,
            "curated_campaigns": [],
            "playwright": {"enabled": False, "urls": []},
        },
        "tracked_tokens": [{"symbol": "ARB", "project": "Arbitrum"}],
    }

    run = daemon.run_cycle(config, dry_run=False, mode="test")

    assert run["address"] == account.address
    assert run["signing_ok"] is True
    assert run["checkins"][0]["status"] == "confirmed"
    assert run["tokens"][0]["status"] == "LISTED_NO_BALANCE"
    assert len(run["campaigns"]) == 1

    text = tracker.read_text()
    assert "<!-- checkin:84532:" in text
    assert "0x" + "ef" * 32 in text
    assert account.key.hex().removeprefix("0x") not in text

    state = daemon.read_state()
    assert state["runs"] == 1
    assert state["checkins"]["84532"] == daemon.day_key()


def test_run_cycle_skips_unfunded_checkin(tmp_path, monkeypatch):
    tracker = tmp_path / "AIRDROP_TRACKER.md"
    monkeypatch.setattr(daemon, "TRACKER_PATH", tracker)
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / ".state")
    monkeypatch.setattr(daemon, "STATE_PATH", tmp_path / ".state" / "state.json")
    monkeypatch.setattr(daemon, "_ensure_tracker", lambda: "")

    account = Account.create()
    monkeypatch.setattr(daemon.mcp, "_load_account", lambda: (account, False))
    monkeypatch.setattr(
        daemon.mcp,
        "get_live_balances",
        lambda rpc: {
            "ok": True,
            "network": "Base Sepolia",
            "chain_id": 84532,
            "native": {"balance": "0.000000", "symbol": "ETH", "raw": "0"},
            "faucets": ["https://www.alchemy.com/faucets/base-sepolia"],
        },
    )

    def must_not_send(**kwargs):
        raise AssertionError("transaction must not be attempted without gas")

    monkeypatch.setattr(daemon.mcp, "send_live_testnet_tx", must_not_send)

    config = {
        "balance_networks": ["https://sepolia.base.org"],
        "checkin": {"enabled": True, "networks": ["https://sepolia.base.org"]},
        "faucets": [],
        "discovery": {
            "rss_feeds": [],
            "keywords": [],
            "curated_campaigns": [],
            "playwright": {"enabled": False, "urls": []},
        },
        "tracked_tokens": [],
    }
    run = daemon.run_cycle(config, dry_run=False, mode="test")
    assert run["checkins"][0]["status"] == "awaiting_faucet_funds"
    assert any("WALLET UNFUNDED" in alert for alert in run["alerts"])
    assert "<!-- checkin:" not in tracker.read_text()


def test_utcnow_and_day_key_are_utc():
    moment = daemon.utcnow()
    assert moment.tzinfo == timezone.utc
    assert daemon.day_key(datetime(2026, 12, 13, 23, 59, tzinfo=timezone.utc)) == "2026-12-13"


def test_paths_are_inside_repo():
    assert daemon.TRACKER_PATH.parent == Path(daemon.PROJECT_ROOT)
    assert daemon.CONFIG_PATH.name == "airdrop_daemon.json"


def test_claim_faucet_skips_capital_gated():
    entry = daemon.claim_faucet(
        {"name": "Alchemy", "url": "https://x", "enabled": False}, "0xabc", False
    )
    assert entry["status"] == "skipped_requires_capital"


def _run_stub(price: float = 1.0) -> dict:
    return {
        "address": "0xabc",
        "balances": [{"ok": True, "chain_id": 1, "native": {"raw": "100"}}],
        "checkins": [{"chain_id": 1, "status": "confirmed", "tx_hash": "0x1"}],
        "campaigns": [{"fingerprint": "aaa"}],
        "tokens": [
            {
                "symbol": "ARB",
                "listed": True,
                "status": "LISTED_NO_BALANCE",
                "price_usdt": price,
            }
        ],
        "alerts": ["a"],
        "signing_ok": True,
    }


def test_run_fingerprint_ignores_price():
    assert daemon.run_fingerprint(_run_stub(1.0)) == daemon.run_fingerprint(_run_stub(99.0))


def test_run_fingerprint_changes_on_balance():
    a = _run_stub()
    b = _run_stub()
    b["balances"][0]["native"]["raw"] = "999"
    assert daemon.run_fingerprint(a) != daemon.run_fingerprint(b)


def test_last_report_meta():
    text = "<!-- run:2026-12-13T04:32:08+00:00 -->\n<!-- fp:abcd1234 -->\n"
    assert daemon.last_report_meta(text) == ("2026-12-13T04:32:08+00:00", "abcd1234")
    assert daemon.last_report_meta("nothing") == (None, None)


def test_should_write_report():
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    assert daemon.should_write_report(None, None, "x", now, 360) is True
    assert daemon.should_write_report("2026-12-13T11:50:00+00:00", "aaa", "bbb", now, 360) is True
    assert daemon.should_write_report("2026-12-13T11:50:00+00:00", "aaa", "aaa", now, 360) is False
    assert daemon.should_write_report("2026-12-13T05:00:00+00:00", "aaa", "aaa", now, 360) is True


def test_discover_rss_skips_blog_articles(monkeypatch):
    rss = b"""<?xml version="1.0"?><rss><channel>
      <item><title>Galxe quest live</title>
        <link>https://app.galxe.com/quest/1</link>
        <description>quest airdrop</description></item>
      <item><title>Who sells after airdrop</title>
        <link>https://airdropalert.com/blogs/post/</link>
        <description>airdrop</description></item>
    </channel></rss>"""
    monkeypatch.setattr(daemon, "http_get", lambda url: rss)
    monkeypatch.setattr(
        daemon.mcp, "screen_campaign", lambda *a, **k: {"allowed": True, "reason": "ok"}
    )
    config = {
        "discovery": {
            "keywords": ["airdrop", "quest"],
            "rss_feeds": ["https://feed"],
            "max_items_per_feed": 10,
            "exclude_url_patterns": ["/blogs/"],
            "curated_campaigns": [],
        }
    }
    found = daemon.discover_rss(config, {})
    assert len(found) == 1
    assert "galxe" in found[0]["url"]
