# backfill_2026

Wallet and token reports for Aptos and Ethereum, from January 1, 2026 onward. Each chain builds the same report three ways, and all three produce the same row format, so you can compare their output row by row.

| Approach | How it works | Chains |
|---|---|---|
| Quicknode RPC | A Python script that finds each wallet's or token's activity without scanning every block | Aptos, Ethereum |
| Quicknode Streams | A filter that reads every block once and keeps only rows for your wallets and tokens | Aptos, Ethereum |
| Quicknode SQL Explorer | SQL over indexed chain data | Ethereum |

## Layout

```
backfill_2026/
├── aptos/
│   ├── README.md                 Rows, each approach, Streams setup, state checks
│   ├── aptos-report.py           RPC report (Aptos REST API)
│   └── aptos-stream-filter.js    Streams filter (Block with Transactions)
└── evm/
    ├── README.md                 Rows, each approach, Streams setup, SQL Explorer, state checks
    ├── evm-report.py             RPC report: wallets (--address) and token supply (--supply-tokens)
    ├── evm-stream-filter.js      Streams filter (Block with Receipts + debug_trace)
    ├── evm-sql-explorer.sql      SQL Explorer queries for the same rows
    └── compare-evm.py            Compares stream rows with evm-report.py rows
```

Start with the README in each chain folder. It covers every row type and walks through the Streams dashboard setup step by step.

## Quick start

**RPC.** You need Python 3 with `requests` and a Quicknode endpoint with archive data. Ethereum also needs the debug API.

```
pip install requests

export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
python aptos/aptos-report.py --address 0x... > aptos_wallet.jsonl

export QN_EVM_URL=https://<name>.quiknode.pro/<token>/
python evm/evm-report.py --address 0x... > eth_wallet.jsonl
python evm/evm-report.py --supply-tokens 0x...,0x... > eth_supply.jsonl
```

The scripts cover 2026-01-01T00:00:00Z to the latest block by default. Use `--start` and `--end` (ISO 8601, UTC) to change the window.

**Streams.** Add your wallets to `WALLETS` in the filter, create the Postgres table from the chain's README, and start the stream at the first block of 2026:

| Chain | Dataset | Start block |
|---|---|---|
| Ethereum Mainnet | Block with Receipts + debug_trace | 24136053 |
| Aptos Mainnet | Block with Transactions | 551962571 |

**SQL Explorer.** In `evm/evm-sql-explorer.sql`, fill in the wallet placeholders and set `first_block` (24136053 for 2026) and `last_block`.

## State checks

Streams and SQL Explorer record what happened in each block's transactions, logs, and traces. They don't read contract state, so some checks still need RPC:
- balance reconciliation
- paused tokens, and blacklisted or frozen wallets
- total supply
- token symbols and decimals

With Streams, these checks take a fixed number of reads per wallet and token at the start and end of the window, however long it is. The RPC-only scripts send more requests as the window grows and the wallets transact more. Each chain's README lists the exact calls.

## Configuration

The wallet lists in the filters and SQL queries are empty placeholders. The scripts read their endpoints from `QN_APTOS_URL` and `QN_EVM_URL`. The repo holds no endpoint URLs, keys, or credentials, so keep them out of commits.
