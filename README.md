# backfill_2026

Wallet and token reports for Aptos, Ethereum, and BNB Smart Chain, from January 1, 2026 onward. Each chain builds the same report up to three ways, and all of them produce the same row format, so you can compare their output row by row.

| Approach | How it works | Chains |
|---|---|---|
| Quicknode RPC | Python scripts that find each wallet's or token's activity, and each token's admin state changes, without scanning every block | Aptos, Ethereum, BNB Smart Chain |
| Quicknode Streams | A filter that reads every block once and keeps only rows for your wallets and tokens | Aptos, Ethereum, BNB Smart Chain |
| Quicknode SQL Explorer | SQL over indexed chain data | Ethereum |

## Chain coverage

| Chain | RPC | Streams + filter | SQL Explorer |
|---|---|---|---|
| Ethereum | `evm-report.py`, `evm-admin-state.py`. Tested | `evm-stream-filter.js` (Block with Receipts + debug_trace). Compared with `compare-evm.py` | `evm-sql-explorer.sql` (`evm-mainnet` cluster). Checked against the RPC script and the stream; beacon withdrawals not covered |
| BNB Smart Chain | `bnb-report.py`, `bnb-admin-state.py`. Tested | `bnb-stream-filter.js` (Block with Receipts + debug_trace). Compared with `compare-bnb.py`; see the BNB README for which stream tests have run | No |
| Aptos | `aptos-report.py`. Tested | `aptos-stream-filter.js` (Block with Transactions). Compared with `compare-aptos.py` | No |
| Avalanche C-Chain, Celo, Kaia | The Ethereum scripts accept these endpoints (the chain is detected with `eth_chainId`). No test runs recorded; the burnt part of a fee is only computed on Ethereum | No: the Ethereum filter is set up for Ethereum (chain name, WETH, fee burn) | No |

## Layout

```
backfill_2026/
├── aptos/
│   ├── README.md                 Rows, each approach, Streams setup and tests, state checks
│   ├── aptos-report.py           RPC report: wallets (--address) and asset supply (--supply-assets)
│   ├── aptos-stream-filter.js    Streams filter (Block with Transactions)
│   └── compare-aptos.py          Compares stream rows with aptos-report.py rows
├── bnb/
│   ├── README.md                 Rows, staking, fees, spam tokens, admin state, Streams setup, tests and results
│   ├── bnb-report.py             RPC report: wallets (--address) and token supply (--supply-tokens)
│   ├── bnb-admin-state.py        RPC: token owner, proxy, pause, and holder flag changes from contract state
│   ├── bnb-stream-filter.js      Streams filter (Block with Receipts + debug_trace)
│   ├── compare-bnb.py            Compares stream rows with bnb-report.py and bnb-admin-state.py rows
│   ├── find-test-wallets.py      Finds public wallets with recent staking activity for the tests
│   ├── BNBCHAIN_MAINNET-BLOCK_WITH_RECEIPTS_DEBUG_TRACE-130552374.json
│   │                             The filter's Run test output for block 130552374 (stream test S2, a USD1 freeze)
│   └── BNBCHAIN_MAINNET-BLOCK_WITH_RECEIPTS_DEBUG_TRACE-90773092.json
│                                 The filter's Run test output for block 90773092 (stream test S3, a USD1 upgrade)
└── evm/
    ├── README.md                 Rows, each approach, Streams setup, SQL Explorer, state checks, admin state
    ├── evm-report.py             RPC report: wallets (--address) and token supply (--supply-tokens)
    ├── evm-admin-state.py        RPC: token owner, proxy, pause, and holder flag changes from contract state
    ├── evm-stream-filter.js      Streams filter (Block with Receipts + debug_trace)
    ├── evm-sql-explorer.sql      SQL Explorer queries for the same rows
    └── compare-evm.py            Compares stream rows with evm-report.py rows
```

Start with the README in each chain folder. It covers every row type and walks through the Streams dashboard setup step by step.

## Quick start

**RPC.** You need Python 3 with `requests` and a Quicknode endpoint with archive data. Ethereum and BNB Smart Chain also need the debug API.

```
pip install requests

export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
python aptos/aptos-report.py --address 0x... > aptos_wallet.jsonl
python aptos/aptos-report.py --supply-assets 0x... > aptos_supply.jsonl

export QN_EVM_URL=https://<name>.quiknode.pro/<token>/
python evm/evm-report.py --address 0x... > eth_wallet.jsonl
python evm/evm-report.py --supply-tokens 0x...,0x... > eth_supply.jsonl
python evm/evm-admin-state.py --tokens 0x...,0x... --holders 0x... > eth_admin_state.jsonl

export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
python bnb/bnb-report.py --address 0x... > bsc_wallet.jsonl
python bnb/bnb-report.py --supply-tokens 0x...,0x... > bsc_supply.jsonl
python bnb/bnb-admin-state.py --tokens 0x...,0x... --holders 0x... > bsc_admin_state.jsonl
```

The scripts cover 2026-01-01T00:00:00Z to the latest block by default. Use `--start` and `--end` (ISO 8601, UTC) to change the window. `aptos-report.py`, `bnb-report.py`, and `bnb-admin-state.py` also take `--start-block` and `--end-block`, to cover exactly the blocks a stream delivers.

On BNB Smart Chain, the wallet report also checks the wallet's freeze flag on USD1 and FDUSD, whether or not the wallet moved them. Add more tokens to check with `--watch-tokens`.

**Streams.** Add your wallets to `WALLETS` in the filter, create the Postgres table from the chain's README, and start the stream at the first block of 2026:

| Chain | Dataset | Start block |
|---|---|---|
| Ethereum Mainnet | Block with Receipts + debug_trace | 24136053 |
| BNB Smart Chain Mainnet | Block with Receipts + debug_trace | The first block `bnb-report.py --start 2026-01-01T00:00:00Z` prints |
| Aptos Mainnet | Block with Transactions | 551962571 |

To check a stream against the RPC report, run the RPC report over the stream's blocks and compare the two with `compare-evm.py`, `compare-bnb.py`, or `compare-aptos.py`. The Aptos README has a two-test procedure and the BNB README a three-test one, each with block ranges and the commands to clear the table between tests.

**SQL Explorer.** In `evm/evm-sql-explorer.sql`, fill in the wallet placeholders and set `first_block` (24136053 for 2026) and `last_block`.

## What each report covers

- **Movements:** every asset moved in or out of a wallet, with mints and burns marked, and the fee of each transaction matched to its hash.
- **Supply:** every mint and burn of a listed token or asset, checked against its total supply.
- **Admin actions:** owner changes, pauses, freezes, and blacklists. The RPC reports find them two ways:
  - from the events a contract logs, in `evm-report.py` and `bnb-report.py`
  - from contract state, which catches changes made through functions that log nothing or log something unfamiliar, in `evm-admin-state.py`, `bnb-admin-state.py`, `bnb-report.py`, and `aptos-report.py`

  The Aptos and BNB streams record the state writes or calls behind these changes, and `compare-aptos.py` and `compare-bnb.py` check each admin change found from state against them.

## State checks

Streams and SQL Explorer record what happened in each block's transactions, logs, and traces. They don't read contract state, so some checks still need RPC:
- balance reconciliation
- paused tokens, and blacklisted or frozen wallets
- owner and admin changes that no event records
- total supply
- token symbols and decimals

With Streams, these checks take a fixed number of reads per wallet and token at the start and end of the window, however long it is, plus a short search only where a value changed. The RPC-only scripts send more requests as the window grows and the wallets transact more. Each chain's README lists the exact calls.

## Configuration

The wallet lists in the Ethereum filter and the SQL queries are empty placeholders. The Aptos filter ships with the four public test wallets and three public stablecoins from its README's stream tests. The BNB filter ships with the two public test wallets from its README's stream tests and five tokens: BSC-USD, USDC, WBNB, USD1, and FDUSD. Replace the wallets and assets with the ones to report on.

The scripts read their endpoints from `QN_APTOS_URL`, `QN_EVM_URL`, and `QN_BSC_URL`. The repo holds no endpoint URLs, keys, or credentials, so keep them out of commits.
