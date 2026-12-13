"""Offline tests for the live airdrop MCP server.

No network calls: these cover the safety-critical logic (key handling, mainnet
guard, calldata validation, campaign screening, proof ledger).
"""

import pytest
from eth_account import Account

import mcp_servers.live_airdrop_mcp as airdrop


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("DEFAULT_TESTNET_RPC=https://sepolia.base.org\nALLOW_MAINNET_TX=false\n")
    monkeypatch.setattr(airdrop, "ENV_PATH", env_path)
    monkeypatch.setattr(airdrop, "PROOFS_PATH", tmp_path / "reports" / "airdrop_proofs.md")
    monkeypatch.delenv("AIRDROP_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("ALLOW_MAINNET_TX", raising=False)
    return env_path


def test_normalize_private_key_accepts_bare_and_prefixed():
    key = "0x" + "11" * 32
    assert airdrop._normalize_private_key(key) == key
    assert airdrop._normalize_private_key("11" * 32) == key


@pytest.mark.parametrize("bad", ["", "0x1234", "zz" * 32, "0x" + "11" * 31])
def test_normalize_private_key_rejects_malformed(bad):
    with pytest.raises(ValueError):
        airdrop._normalize_private_key(bad)


def test_mainnet_writes_blocked_by_default(monkeypatch):
    monkeypatch.delenv("ALLOW_MAINNET_TX", raising=False)
    for mainnet in (1, 56, 8453, 42161, 10, 137):
        assert airdrop._is_blocked_chain(mainnet) is True
    for testnet in (11155111, 84532, 421614, 97):
        assert airdrop._is_blocked_chain(testnet) is False


def test_allow_mainnet_flag_opens_the_gate(monkeypatch):
    monkeypatch.setenv("ALLOW_MAINNET_TX", "true")
    assert airdrop._is_blocked_chain(8453) is False


def test_unknown_chain_is_denied(monkeypatch):
    monkeypatch.delenv("ALLOW_MAINNET_TX", raising=False)
    assert airdrop._is_blocked_chain(999999) is True


def test_parse_calldata():
    assert airdrop._parse_calldata("0x") == b""
    assert airdrop._parse_calldata("") == b""
    assert airdrop._parse_calldata("0xdeadbeef") == bytes.fromhex("deadbeef")
    assert airdrop._parse_calldata("deadbeef") == bytes.fromhex("deadbeef")
    with pytest.raises(ValueError):
        airdrop._parse_calldata("0xzz")
    with pytest.raises(ValueError):
        airdrop._parse_calldata("0xabc")


def test_redact_hides_key_material():
    assert airdrop._redact("") == ""
    assert airdrop._redact("short") == "***"
    redacted = airdrop._redact("0x" + "ab" * 32)
    assert "abababababababababababababababababababababababababababababababab" not in redacted


def test_write_env_values_preserves_other_keys_and_locks_permissions(isolated_env):
    airdrop._write_env_values({"AIRDROP_PRIVATE_KEY": "0x" + "22" * 32})
    text = isolated_env.read_text()
    assert "DEFAULT_TESTNET_RPC=https://sepolia.base.org" in text
    assert "AIRDROP_PRIVATE_KEY=0x" + "22" * 32 in text
    assert oct(isolated_env.stat().st_mode & 0o777) == "0o600"

    airdrop._write_env_values({"AIRDROP_PRIVATE_KEY": "0x" + "33" * 32})
    text = isolated_env.read_text()
    assert text.count("AIRDROP_PRIVATE_KEY=") == 1
    assert "0x" + "33" * 32 in text


def test_init_wallet_creates_once_and_never_returns_key(isolated_env):
    first = airdrop.init_real_airdrop_wallet()
    assert first["ok"] is True
    assert first["created"] is True
    assert first["address"].startswith("0x") and len(first["address"]) == 42
    assert first["private_key_exposed"] is False

    stored = airdrop._env_value("AIRDROP_PRIVATE_KEY")
    assert stored.startswith("0x") and len(stored) == 66
    assert stored not in repr(first)

    second = airdrop.init_real_airdrop_wallet()
    assert second["created"] is False
    assert second["address"] == first["address"]
    assert Account.from_key(stored).address == first["address"]


def test_init_wallet_rejects_corrupt_key(isolated_env):
    isolated_env.write_text("AIRDROP_PRIVATE_KEY=not-a-key\n")
    result = airdrop.init_real_airdrop_wallet()
    assert result["ok"] is False
    assert "malformed" in result["error"]


def test_screen_campaign_rejects_paid_models():
    for cost in ("deposit", "paid_mint", "mainnet_gas", "purchase"):
        result = airdrop.screen_campaign("X", "https://galxe.com/quest/1", cost)
        assert result["allowed"] is False
        assert any("requires real capital" in reason for reason in result["reasons"])


def test_screen_campaign_accepts_trusted_zero_cost():
    result = airdrop.screen_campaign("Layer3 Quest", "https://app.layer3.xyz/quests/1", "quest")
    assert result["allowed"] is True
    assert result["verified_domain"] is True


def test_screen_campaign_blocks_lookalike_and_punycode():
    lookalike = airdrop.screen_campaign("Fake", "https://galxee.com/quest", "quest")
    assert lookalike["allowed"] is False
    puny = airdrop.screen_campaign("Fake", "https://xn--galxe-9ta.com/quest", "quest")
    assert puny["allowed"] is False


def test_screen_campaign_requires_https():
    result = airdrop.screen_campaign("X", "http://galxe.com/quest", "quest")
    assert result["allowed"] is False


def test_normalize_symbol():
    assert airdrop._normalize_symbol("btc") == "BTC"
    assert airdrop._normalize_symbol("ARB/USDT") == "ARB"
    assert airdrop._normalize_symbol("ARBUSDT") == "ARB"
    with pytest.raises(ValueError):
        airdrop._normalize_symbol("../etc")


def test_format_units():
    assert airdrop._format_units(10**18) == "1.000000"
    assert airdrop._format_units(1_500_000, 6) == "1.500000"


def test_record_airdrop_proof_appends_rows(isolated_env):
    first = airdrop.record_airdrop_proof(
        "Base Sepolia Quest",
        "Incentivized Testnet",
        "0x" + "ab" * 20,
        "0x" + "cd" * 32,
        "~$50-200",
        "completed",
    )
    assert first["ok"] is True
    second = airdrop.record_airdrop_proof(
        "Zealy Waitlist", "Waitlist", "0x" + "ab" * 20, "https://zealy.io/c/x", "unknown", "pending"
    )
    assert second["ok"] is True

    ledger = airdrop.list_airdrop_proofs()
    assert ledger["exists"] is True
    assert ledger["markdown"].count("| Base Sepolia Quest |") == 1
    assert ledger["markdown"].count("| Zealy Waitlist |") == 1
    assert "Public Wallet Address" in ledger["markdown"]


def test_record_airdrop_proof_rejects_bad_address(isolated_env):
    result = airdrop.record_airdrop_proof("X", "Quest", "not-an-address", "proof")
    assert result["ok"] is False


def test_candidate_rpcs_adds_fallbacks():
    candidates = airdrop._candidate_rpcs("https://rpc.sepolia.org")
    assert candidates[0] == "https://rpc.sepolia.org"
    assert "https://ethereum-sepolia-rpc.publicnode.com" in candidates
    assert len(candidates) == len(set(candidates))

    unknown = airdrop._candidate_rpcs("https://example.invalid/rpc")
    assert unknown == ["https://example.invalid/rpc"]


def test_list_supported_networks_shape():
    payload = airdrop.list_supported_networks()
    assert payload["ok"] is True
    assert any(net["chain_id"] == 84532 for net in payload["testnets"])
    assert any(net["chain_id"] == 8453 for net in payload["mainnets_read_only"])
