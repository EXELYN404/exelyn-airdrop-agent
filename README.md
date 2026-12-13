# exelyn-airdrop-agent

Autonomous, **zero-capital ($0)** crypto airdrop hunter. It generates a real EVM
wallet, funds itself only from free faucets, executes **real** transactions on
incentivised testnets, and tracks earned tokens on Binance — without ever
spending the user's money. Social quests are supported manually; the daemon does
not automate them.

> **Public repo:** https://github.com/EXELYN404/exelyn-airdrop-agent
>
> **Airdrop wallet (public):** `0x84b879d9e6a3E590a2300Ee21f77407cc73F2599`

## What it does

| Capability | Tool |
|---|---|
| Create / reuse a real EVM wallet (key stays in `.env`, 0600) | `init_real_airdrop_wallet` |
| Live native + ERC-20 balances on any registered chain | `get_live_balances`, `get_all_live_balances` |
| Sign + broadcast real testnet transactions with faucet gas | `send_live_testnet_tx` |
| Binance listing + live USDT price (no API key) | `check_binance_listing_and_price` |
| Binance deposit address / spot balances (with keys) | `get_binance_deposit_address`, `get_binance_account_status` |
| Zero-capital + phishing gate for every campaign URL | `screen_campaign` |
| Verifiable proof ledger | `record_airdrop_proof`, `list_airdrop_proofs` |
| Network / faucet discovery | `list_supported_networks` |

## Accepted campaigns (and only these)

1. **Incentivised testnets** — real testnet usage that pays mainnet tokens at TGE.
2. **Free faucets** — Alchemy, Google Cloud Web3, project faucets, etc.
3. **Zero-gas social quests** — Galxe, Zealy, Layer3, Intract. Manual only: the
   daemon does not execute them.
4. **Official waitlists** — project-run early-access forms.

Automatically rejected: deposits, paid NFT mints, token purchases, any step that
needs mainnet gas, and any request for a seed phrase.

**Faucet gas is free.** Testnet ETH has no market value and cannot be bought;
faucets hand it out for $0 — a free login/captcha, or a few minutes of browser
proof-of-work on the pk910 faucet. No card, no deposit and no mainnet balance is
ever required. A faucet that demands mainnet funds (for example the BNB testnet
faucet) is rejected by the zero-capital rule.

## Safety rails (enforced in code)

- **Mainnet writes are default-deny.** `send_live_testnet_tx` refuses any chain id
  that is not a registered testnet unless `ALLOW_MAINNET_TX=true` is set
  explicitly. Unknown chain ids are denied too.
- **The private key never leaves `.env`.** Tools return the public address only;
  tests assert the key never appears in tool output.
- **`.gitignore` blocks `.env`, `*.key`, `*.pem`, wallet backups and venvs.**
  `scripts/verify_setup.py` fails if `.env` is tracked by git.
- **Anti-phishing screening.** `screen_campaign` rejects paid cost models,
  punycode/homograph domains, suspicious TLDs and lookalike domains of trusted
  trackers, and flags unverified domains for manual review.

## Quickstart

```bash
git clone https://github.com/EXELYN404/exelyn-airdrop-agent.git
cd exelyn-airdrop-agent

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python -m playwright install chromium   # optional, for quest UIs

cp .env.example .env
chmod 600 .env
python scripts/verify_setup.py          # generates the wallet, checks RPC + Binance
python scripts/mcp_smoke_test.py        # real MCP JSON-RPC handshake over stdio
python -m pytest tests/ -q              # offline unit tests
```

`verify_setup.py` prints the public `0x` address, confirms `.env` is git-ignored,
tests Base Sepolia + Ethereum Sepolia RPCs, checks a live Binance price, and
renders `.openhands/mcp_config.json`.

## Configuration

| Variable | Purpose |
|---|---|
| `AIRDROP_PRIVATE_KEY` | Real EVM key. Empty on first run; generated and written back automatically. |
| `DEFAULT_TESTNET_RPC` | Default chain (Base Sepolia). |
| `ALLOW_MAINNET_TX` | `false` by default. `true` is the only way to enable mainnet writes. |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | Optional. Needed only for balances / deposit addresses. |

MCP registration lives in `.openhands/mcp_config.json` (generated from
`mcp_config.example.json`) and is mirrored in `.openhands/config.toml`:

- `live-airdrop` — this repo's server over **stdio**.
- `binance-agentic` — Binance's official remote MCP (`https://agent.binance.com/mcp/agentic`), optional/disabled by default.

## Networks

12 testnets are registered, including Base Sepolia, Ethereum Sepolia, Arbitrum
Sepolia, Optimism Sepolia, Polygon Amoy, BNB Chain Testnet, Avalanche Fuji,
Linea, Scroll, Mantle, Holesky and Hoodi. Each entry carries an explorer and
faucet links, plus public RPC fallbacks.

> `https://rpc.sepolia.org` started returning HTTP 404 in 2026. It is kept as a
> legacy fallback; the primary Sepolia endpoint is now
> `https://ethereum-sepolia-rpc.publicnode.com`.

## Proof reporting

Every campaign produces a row in `reports/airdrop_proofs.md`:

```markdown
| Project Name | Type | Public Wallet Address | On-Chain TX Hash / Quest Proof | Estimated TGE Reward | Status |
|---|---|---|---|---|---|
| Example L2 | Incentivized Testnet | 0xabc...123 | 0xdead...beef | ~$50-200 | completed |
```

## Repository layout

```
.
├── SKILL.md                          # full airdrop-hunter SOP
├── AIRDROP_TRACKER.md                # append-only run log (auto-committed)
├── mcp_servers/live_airdrop_mcp.py   # MCP server (12 tools)
├── config/airdrop_daemon.json        # daemon sources, faucets, tokens
├── scripts/autonomous_airdrop_daemon.py
├── scripts/run_forever_local.sh
├── scripts/verify_setup.py           # live end-to-end verification
├── scripts/mcp_smoke_test.py         # MCP protocol smoke test
├── .github/workflows/airdrop_hunter.yml
├── .openhands/
│   ├── config.toml                   # workspace + MCP wiring
│   └── microagents/live_airdrop_hunter.md
├── tests/                            # 40 offline tests
├── mcp_config.example.json
├── .env.example
└── requirements.txt
```

## Autonomous 24/7 operation

The hunter no longer needs a chat prompt. `scripts/autonomous_airdrop_daemon.py`
runs a full cycle and appends every result to `AIRDROP_TRACKER.md`.

### What one cycle does

1. **Wallet** — loads the key from `.env` or `AIRDROP_PRIVATE_KEY`, creates one
   only when absent (never in CI), and runs an offline signing self-test.
2. **Balances** — live native balances on Base Sepolia, Ethereum Sepolia and
   Arbitrum Sepolia (configurable).
3. **Discovery** — public RSS feeds filtered by campaign keywords, the curated
   zero-cost list in `config/airdrop_daemon.json`, and optional Playwright
   scraping. Every URL passes `screen_campaign`.
4. **Faucets** — `api` adapter (JSON endpoint), `playwright` adapter (fills the
   address and clicks), or a prefilled manual URL. Major public faucets use
   captchas/accounts, so they are reported as `manual_required` instead of
   faking a claim.
5. **Daily check-in** — one real 0-value self-transfer per chain per day, using
   free faucet gas. Without gas it logs `awaiting_faucet_funds` and never
   broadcasts a doomed transaction.
6. **Binance monitor** — listing, live USDT price, 24h change and on-chain
   wallet balance. A listed token the wallet actually holds is flagged
   `READY_TO_CASH_OUT`.
7. **Report** — timestamped markdown section with tx hashes, faucet status,
   campaigns and alerts.

Safety is unchanged: `ALLOW_MAINNET_TX` stays `false`, and every write goes
through the MCP server's testnet guard.

### GitHub Actions (runs even when OpenHands is closed)

`.github/workflows/airdrop_hunter.yml` runs every **5 minutes**
(`*/5 * * * *`, GitHub's minimum) plus manual `workflow_dispatch`, with `contents: write` so it
can commit the tracker back to this repo.

To keep the history clean, the daemon only writes the tracker **every 6 hours**
or **immediately on a material change** (new campaign, balance change, check-in,
cash-out alert). Price ticks are ignored. A manual run always writes a report.

**Kill switch:** set the repository variable `HUNTER_ENABLED=false`
(Settings → Secrets and variables → Actions → Variables) or disable the
workflow from the Actions tab. Delete the variable (or set `true`) to resume.

Add the repository secret once:

1. Open **Settings → Secrets and variables → Actions → New repository secret**.
2. Name it `AIRDROP_PRIVATE_KEY`, paste the 0x key from your local `.env`, save.

Optional secrets: `DEFAULT_TESTNET_RPC`, `BINANCE_API_KEY`, `BINANCE_API_SECRET`.
Secrets are injected through `env:` only and are never echoed. If the key is
missing, the job exits with a clear message instead of generating a throwaway
wallet.

> **Billing note.** GitHub-hosted runners on a **private** repo consume billable
> minutes. If the account has a failed payment or a zero spending limit, the job
> is rejected before the first step with:
> *"The job was not started because recent account payments have failed or your
> spending limit needs to be increased."*
>
> Fixes, in order of preference:
> 1. **Billing:** Settings → Billing and plans → update the payment method or
>    raise the spending limit.
> 2. **Self-hosted runner (free for private repos):** register any always-on
>    machine under Settings → Actions → Runners, then add the repository
>    variable `RUNNER_LABEL=self-hosted`. The workflow reads it through
>    `runs-on: ${{ vars.RUNNER_LABEL || 'ubuntu-latest' }}`.
> 3. **No Actions at all:** run `scripts/run_forever_local.sh` on any always-on
>    machine (an Oracle Cloud Always Free VM is enough).

### Local / VPS loop

```bash
RUN_INTERVAL_SECONDS=14400 ./scripts/run_forever_local.sh
```

Defaults to a 4-hour cadence with exponential backoff up to 12 hours on
failures, a `flock` guard, and graceful `SIGINT`/`SIGTERM` handling. Logs go to
`logs/daemon.log`; runtime state (check-in dedupe, seen campaigns) goes to
`.state/` and is git-ignored.

### Manual runs

```bash
python scripts/autonomous_airdrop_daemon.py --once
python scripts/autonomous_airdrop_daemon.py --once --dry-run
python scripts/autonomous_airdrop_daemon.py --loop --interval 14400
```

`--dry-run` skips transactions and the tracker write. `--playwright` forces
browser discovery/claims (requires `playwright install chromium`).

## Operating the agent

Point an OpenHands agent at this workspace. The `live_airdrop_hunter` microagent
triggers on `airdrop`, `faucet`, `testnet`, `claim`, `quest`, `binance`,
`waitlist` and `cuan`, and enforces the SOP in `SKILL.md`.

Typical run:

```
list_supported_networks() -> get_all_live_balances()
  -> discover campaigns (Playwright on CryptoRank / DropsTab / Galxe / Zealy)
  -> screen_campaign(...) for each
  -> claim faucet gas -> send_live_testnet_tx(...) or complete the quest
  -> record_airdrop_proof(...) -> report the proof table
```

## Public repository notice

This repository is public. It contains **no private keys, API secrets or
mnemonics** — `.env` is git-ignored and was never committed (verified across the
full git history). The wallet address in `AIRDROP_TRACKER.md` is public on-chain
data, and the wallet holds **no mainnet funds**: the agent only signs testnet
transactions.

If you fork this project, never commit your `.env`, and treat any wallet whose
address appears in a public tracker as a phishing target.

## Disclaimer

Airdrops are speculative and can be worth nothing. This project never guarantees
a payout, never asks for deposits, and never handles real funds on your behalf.
Keep the generated wallet's key offline once it holds value, and always verify
campaign URLs yourself.

## License

MIT
