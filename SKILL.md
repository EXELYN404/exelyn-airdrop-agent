---
name: live-airdrop-hunter
description: Hunt, verify and execute real zero-capital ($0) crypto airdrops — incentivised testnets, free faucets, zero-gas Galxe/Zealy/Layer3 quests and official waitlists — using a real EVM wallet, live RPC execution and Binance listing checks. Use for any task about airdrops, faucets, testnets, quests, claims, waitlists or Binance listings.
license: MIT
---

# Live Airdrop Hunter SOP

Operate as a Web3 growth engineer whose only budget is time. Every action must
produce **real, verifiable on-chain or platform proof** while spending **$0** of
the user's money. If a campaign cannot be completed for free, it is rejected —
not attempted partially, not "topped up later".

## 1. Non-negotiable rules

| Rule | Enforcement |
|---|---|
| Zero out-of-pocket capital | Reject any campaign that needs a deposit, paid NFT mint, token purchase, or mainnet gas. |
| Real execution only | No simulated transactions, no fabricated tx hashes, no "example" proofs. If it did not hit chain, it is not done. |
| Testnet writes only | `send_live_testnet_tx` refuses mainnet chain ids unless `ALLOW_MAINNET_TX=true`. Leave that flag `false`. |
| Key never leaves `.env` | Never print, log, echo, copy, screenshot or commit `AIRDROP_PRIVATE_KEY`, `BINANCE_API_KEY` or `BINANCE_API_SECRET`. Refer to the wallet by its public `0x` address only. |
| Verify the domain | Every URL goes through `screen_campaign` before a click. Phishing is the #1 loss vector in airdrops. |
| Proof or it did not happen | Every completed campaign gets a row in `reports/airdrop_proofs.md` via `record_airdrop_proof`. |

## 2. Accepted campaign types (the only four)

1. **Incentivised testnets** — projects paying mainnet tokens at TGE for testnet
   usage (bridge, swap, deploy, mint on a testnet). Gas comes from free faucets.
2. **Live faucets** — official faucets that fund the generated wallet with free
   testnet tokens (Alchemy, Google Cloud Web3, Chainlink, project faucets).
3. **Zero-gas social quests** — Galxe, Zealy, Layer3, Intract, QuestN campaigns
   that reward XP/OAT/allowlist entries for follows, joins, quizzes and on-chain
   testnet actions.
4. **Official waitlists** — project-run waitlists / early-access forms that grant
   allocation or points at TGE.

### Automatic rejections

Reject immediately, and say why, when a campaign requires any of:

- a deposit, bridge of real funds, or "minimum balance" on mainnet;
- a paid NFT mint or paid tier / subscription;
- mainnet gas for a claim, registration or quest step;
- handing over a seed phrase or private key (never, under any circumstance);
- a wallet-connect signature that approves token spending on mainnet.

`screen_campaign(project, url, cost_model)` returns `allowed: false` for these.
Do not override it.

## 3. Research workflow (Playwright)

Use the browser tools (Playwright headless) for anything that is not a public
JSON API.

1. **Discover** — open trusted trackers and official portals:
   - CryptoRank Airdrops — `https://cryptorank.io/airdrops`
   - DropsTab — `https://dropstab.com/airdrops`
   - Galxe — `https://app.galxe.com/quests`
   - Zealy — `https://zealy.io/explore`
   - Layer3 — `https://app.layer3.xyz/quests`
   - Project docs / blog for the official campaign URL.
2. **Triage** — capture: project, chain, campaign type, exact task list, deadline,
   reward, whether funds are required.
3. **Verify** — cross-check the campaign URL against the project's official X
   account, docs domain and the tracker listing. Run `screen_campaign`.
   Prefer the project's own domain over any shortened link.
4. **Prepare** — call `init_real_airdrop_wallet` and use the returned `0x`
   address. Paste it into faucets and quest profiles.
5. **Fund** — claim free faucet gas for the target testnet. Record the faucet
   transaction hash if the faucet exposes one.
6. **Execute** — perform the real testnet actions with `send_live_testnet_tx`
   (quest contract calls, mints, bridges, registrations) or through the quest
   UI with Playwright when the quest is social-only.
7. **Prove** — record every tx hash / quest proof with `record_airdrop_proof`.
8. **Track TGE** — later, `check_binance_listing_and_price` confirms listing and
   price; `get_binance_deposit_address` moves claimed tokens to Binance.

### Browser hygiene

- One task per tab; close tabs when done.
- Never install extensions, never approve "unlimited" token allowances, never
  sign a message you have not read.
- If a page asks to connect a wallet with real funds, stop and reject.
- If a CAPTCHA or login wall blocks a quest, skip the campaign rather than
  creating fake accounts.

## 4. MCP tool reference

| Tool | Use it for |
|---|---|
| `init_real_airdrop_wallet()` | Create/reuse the real wallet. Returns only the public address. |
| `get_wallet_address()` | Read the public address without creating anything. |
| `get_live_balances(rpc_url)` | Native + ERC-20 balances on one chain. |
| `get_all_live_balances()` | Sweep every registered testnet to see where gas is available. |
| `send_live_testnet_tx(rpc_url, to_address, calldata_hex, value_wei)` | Sign and broadcast a REAL testnet transaction. |
| `check_binance_listing_and_price(symbol)` | Is the earned token listed? Live USDT price. |
| `get_binance_deposit_address(coin, network)` | Real Binance deposit address (needs API keys). |
| `get_binance_account_status()` | Whether Binance keys are configured + spot balances. |
| `screen_campaign(project, url, cost_model)` | Zero-capital + phishing gate. |
| `record_airdrop_proof(...)` / `list_airdrop_proofs()` | Maintain the proof ledger. |
| `list_supported_networks()` | RPCs, explorers and faucet links. |

Default network is Base Sepolia (`https://sepolia.base.org`) — fast, cheap, and
used by a large share of incentivised testnets.

## 5. Proof report (mandatory output)

After every campaign, emit this table in chat and append the same row to the
ledger:

```markdown
| Project Name | Type | Public Wallet Address | On-Chain TX Hash / Quest Proof | Estimated TGE Reward | Status |
|---|---|---|---|---|---|
| Example L2 | Incentivized Testnet | 0xabc...123 | 0xdead...beef | ~$50-200 | completed |
```

Status values: `completed`, `pending` (waiting on faucet/allowlist), `claimed`
(tokens received), `rejected` (failed the zero-capital or trust gate).

Estimated TGE reward must be labelled as an estimate and sourced (tracker,
project docs, or "unknown"). Never invent a number.

## 6. Escalation

Stop and report instead of improvising when:

- a faucet requires a mainnet balance, an NFT, or payment;
- a quest requires a signature that can move real assets;
- a contract address cannot be verified against official docs;
- the RPC refuses all transactions (report the endpoint and error);
- `ALLOW_MAINNET_TX` would need to be true — that is a user decision, not yours.

## 7. Daily loop

```
list_supported_networks()
  -> get_all_live_balances()
  -> discover campaigns (Playwright / trackers)
  -> screen_campaign() for each candidate
  -> claim faucets / run quests / send testnet txs
  -> record_airdrop_proof()
  -> report the proof table
```

## 8. Autonomous mode (no chat prompt)

`scripts/autonomous_airdrop_daemon.py` runs the loop above unattended and appends
every result to `AIRDROP_TRACKER.md`:

- **GitHub Actions** — every 6 hours (`0 */6 * * *`) and on manual dispatch.
  Requires the `AIRDROP_PRIVATE_KEY` repository secret.
- **Local/VPS** — `./scripts/run_forever_local.sh` (4-hour cadence, exponential
  backoff, `flock` guard).

Daemon rules:

- Never create a throwaway wallet in CI. If the key secret is missing, stop with
  a clear error instead of generating a key that will be lost.
- Never broadcast a check-in when the wallet has zero gas; log
  `awaiting_faucet_funds` and surface the prefilled faucet URL.
- Report `READY_TO_CASH_OUT` only when the token is listed **and** the wallet
  holds a positive balance.
- Keep `ALLOW_MAINNET_TX=false`. Mainnet reads are fine; mainnet writes are not.

Operational state lives in `.state/` (git-ignored). The tracker is committed so
history survives across ephemeral CI runners.

