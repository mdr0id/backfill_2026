# backfill_2026

Wallet and token reports for Aptos, Ethereum, Avalanche C-Chain, Celo, Kaia, BNB Smart Chain, Solana, TRON, TON, the Cosmos Hub, NEAR, and Polkadot Asset Hub, from January 1, 2026 onward. Each chain builds the same report up to three ways, and all of them produce the same row format, so you can compare their output row by row.

| Approach | How it works | Chains |
|---|---|---|
| Quicknode RPC | Python scripts that find each wallet's or token's activity, and each token's admin state changes, without scanning every block | Aptos, Ethereum, Avalanche C-Chain, Celo, Kaia, BNB Smart Chain, Solana, TRON, TON, Cosmos Hub, NEAR, Polkadot Asset Hub |
| Quicknode Streams | A filter that reads every block once and keeps only rows for your wallets and tokens | Aptos, Ethereum, Avalanche C-Chain, Celo, Kaia, BNB Smart Chain, TRON |
| Quicknode SQL Explorer | SQL over indexed chain data | Ethereum, BNB Smart Chain |

## Chain coverage

| Chain | RPC | Streams + filter | SQL Explorer |
|---|---|---|---|
| Ethereum | `evm-report.py`, `evm-admin-state.py`. Tested | `evm-stream-filter.js` (Block with Receipts + debug_trace). Compared with `compare-evm.py`. On December 10 it gained the `fee_token` fields and Tether's `BlockPlaced` and `BlockReleased`, and has not been compared since | `evm-sql-explorer.sql` (`evm-mainnet` cluster). Checked against the RPC script and the stream; beacon withdrawals not covered |
| Avalanche C-Chain | `evm-report.py`, `evm-admin-state.py`. Tested: one wallet over 2026, 20 of 20 fees matched to their receipts, USDC and USDt supply, and USDC blacklists and USDt blocks, see sections 6 and 7 of the EVM README | `avalanche/avalanche-stream-filter.js` (Block with Receipts + debug_trace). Built December 10; passed all three checks on December 11: over 852 blocks, `compare-evm.py` matched all 21 transfer, 9 fee, and 110 supply rows with `evm-report.py`'s. No admin event happened in that window, so admin rows are not yet compared; see the Avalanche README | No |
| Celo | `evm-report.py`, `evm-admin-state.py`. Tested: two wallets over 2026, 63 of 63 fees matched including the L1 fee, fees paid in USD₮ reported with the exact token amount, CELO moved through its token contract counted as native, and USDC supply and blacklists. Interest-bearing tokens such as mCEUR do not reconcile | `celo/celo-stream-filter.js` (Block with Receipts + debug_trace), including fees paid in tokens. Built December 10; passed all three checks on December 11: over 600 blocks, `compare-evm.py` matched all 3 transfer, 1 fee, and 2 supply rows, among them a fee paid in USD₮ with its charge and refund. Admin rows are not yet compared; see the Celo README | No |
| Kaia | `evm-report.py`, `evm-admin-state.py`. Tested: one wallet over 2026, 17 of 17 fees matched, USD₮ supply and block state, fee delegation (a sender and the fee payer that paid its fee each reconciled to the wei), and WKLAY wraps and supply. A fee split between fee payer and sender by a fee ratio was not seen in testing | `kaia/kaia-stream-filter.js` (Block with Receipts + debug_trace). Built December 10; passed the payload check and the short-range compare on December 11: over 599 blocks, `compare-evm.py` matched all 3 transfer, 2 fee, and 4 supply rows for a wallet without fee delegation. Admin rows are not yet compared; see the Kaia README. The payload carries no fee payer, so the stream has each transaction's fee but not who paid a delegated fee; that comes from `evm-report.py` | No |
| BNB Smart Chain | `bnb-report.py`, `bnb-admin-state.py`. Tested | `bnb-stream-filter.js` (Block with Receipts + debug_trace). Compared with `compare-bnb.py` in stream tests S1 to S3, all three matching; see the BNB README | `bnb-sql-explorer.sql` (`evm-mainnet` cluster, network `bsc`). Checked on the stream test ranges S1 and S3: the same row counts as the stream and RPC. Admin changes with no event, such as USD1's freeze, need RPC |
| Aptos | `aptos-report.py`. Tested | `aptos-stream-filter.js` (Block with Transactions). Compared with `compare-aptos.py` | No |
| Solana | `solana-report.py`. Tested: wallet report and PYUSD supply report, see the Solana README. Holder burns on busy mints are only covered back to the `--max-txs` cap | Not yet built (Quicknode has Solana Streams). Needed for holder burns on busy mints | No |
| TRON | `tron-report.py`. Tested: USDT supply report and two wallets, see the TRON README. The test endpoint served `eth_call` only at the latest block, so token balances and `totalSupply` were not reconciled over the window | `tron/tron-stream-filter.js` (Block with Receipts + Native Block), with `compare-tron.py` to compare it with `tron-report.py`. Built December 11. The filter passed its Run test on block 86880010 with and without the native block, every value matching TronScan. On December 11, over 100 blocks, `compare-tron.py` matched all 5 transfer rows and the 1 fee row with `tron-report.py`'s, all USDT; no TRX, supply, or admin row happened in that range, so those are not yet compared. The payload holds no fees, no TRX that contracts move, and no amounts released by unstaking, so those stay with `tron-report.py`; the filter marks each transaction that needs them with an `rpc_needed` row. See the TRON README | No |
| TON | `ton-report.py`. Tested: USDT supply report and one wallet over a closed and an open window, see the TON README. Where a wallet has several transactions in one block, the indexer keeps no balance between them, so those fees come from the receipt (`fee_basis` `receipt`) | No: Quicknode has no TON Streams | No |
| Cosmos Hub | `cosmos-report.py`. Tested: ATOM supply report, a 30-day staking wallet, and an unbonding completion, see the Cosmos README. The Hub's feemarket module names neither the fee nor its payer in the `tx` event, so the report reads them from the payer's spend outside any message. Rewards a wallet sends to a separate withdraw address are not rows in its report | No: Quicknode has no Cosmos Streams | No |
| NEAR | `near-report.py`. Tested: NEAR and USDT supply, a wallet sending NEAR, an incoming USDT transfer, a full-access key added, and a function-call key in use, see the NEAR README. Only the tokens named with `--tokens` are followed, and a freeze or blacklist that moves no balance is not seen | No: Quicknode has no NEAR Streams, though R13 lists NEAR | No |
| Polkadot Asset Hub | `dot-report.py`, with `dot-probe.py` to check the endpoint and `dot-find-tests.py` to find test accounts. Tested: the endpoint check and T1 to T6, see the Polkadot README: DOT, USDT, and USDC supply and roles over 2026, a wallet sending DOT, an incoming USDT transfer, a proxy change, a holder blocked, an asset frozen, and USDT's issuer over all of 2026. A freeze of one holder shows in that holder's wallet report, not in the asset report | No: Quicknode has no Polkadot Streams, though R13 lists Polkadot | No |

Avalanche C-Chain, Celo, and Kaia are EVM chains, so their RPC reports are the Ethereum scripts in `evm/`, which detect the chain with `eth_chainId`. The burnt part of a fee is only computed on Ethereum. Each of the three has its own folder for its stream filter and a README that points to the `evm/` scripts, describes what differs on that chain, and lists the checks its stream has passed.

Of the chains R13 asks Streams for (Tezos, Cosmos, Polkadot, NEAR, Canton, Liquid, and BNB Smart Chain), Quicknode Streams supports only BNB Smart Chain, per the [Streams supported-chains list](https://www.quicknode.com/docs/streams/supported-chains) updated December 7, 2026. `bnb/bnb-stream-filter.js` is R13's Stream. For the Cosmos Hub, NEAR, and Polkadot, the RPC reports give the same rows without a block scan.

NEAR and Polkadot RPC keep no per-account history, so their reports binary-search each wallet's state at past blocks, as `evm-report.py` does with nonces and balances, and then read only the blocks where it changed. Tezos, Canton, Liquid, and Kava are not on Quicknode.

## Layout

```
backfill_2026/
├── aptos/
│   ├── README.md                 Rows, each approach, Streams setup and tests, state checks
│   ├── aptos-report.py           RPC report: wallets (--address) and asset supply (--supply-assets)
│   ├── aptos-stream-filter.js    Streams filter (Block with Transactions)
│   └── compare-aptos.py          Compares stream rows with aptos-report.py rows
├── avalanche/
│   ├── README.md                 Uses the evm/ scripts; what differs on Avalanche; stream filter and its checks
│   └── avalanche-stream-filter.js
│                                 Streams filter (Block with Receipts + debug_trace)
├── bnb/
│   ├── README.md                 Rows, staking, fees, spam tokens, admin state, Streams setup, SQL Explorer, tests and results
│   ├── bnb-report.py             RPC report: wallets (--address) and token supply (--supply-tokens)
│   ├── bnb-admin-state.py        RPC: token owner, proxy, pause, and holder flag changes from contract state
│   ├── bnb-stream-filter.js      Streams filter (Block with Receipts + debug_trace)
│   ├── bnb-sql-explorer.sql      SQL Explorer queries for the same rows, staking included
│   ├── compare-bnb.py            Compares stream rows with bnb-report.py and bnb-admin-state.py rows
│   └── find-test-wallets.py      Finds public wallets with recent staking activity for the tests
├── celo/
│   ├── README.md                 Uses the evm/ scripts; CELO token, fees paid in tokens; stream filter and its checks
│   └── celo-stream-filter.js     Streams filter (Block with Receipts + debug_trace)
├── cosmos/
│   ├── README.md                 Rows, how activity is found, fees, reconciliation, coverage, tests and results
│   └── cosmos-report.py          RPC report: wallets (--address) and denom supply (--supply-denoms)
├── evm/
│   ├── README.md                 Rows, each approach, Streams setup, SQL Explorer, state checks, admin state,
│   │                             Avalanche C-Chain, Celo, and Kaia notes and test results
│   ├── evm-report.py             RPC report: wallets (--address) and token supply (--supply-tokens)
│   ├── evm-admin-state.py        RPC: token owner, proxy, pause, and holder flag changes from contract state
│   ├── evm-stream-filter.js      Streams filter for Ethereum (Block with Receipts + debug_trace)
│   ├── evm-sql-explorer.sql      SQL Explorer queries for the same rows
│   └── compare-evm.py            Compares stream rows with evm-report.py rows, on any of the four EVM chains
├── kaia/
│   ├── README.md                 Uses the evm/ scripts; fee delegation and what the stream cannot show; stream filter and its checks
│   └── kaia-stream-filter.js     Streams filter (Block with Receipts + debug_trace)
├── near/
│   ├── README.md                 Rows, how activity is found, fees, reconciliation, coverage, tests and results
│   └── near-report.py            RPC report: wallets (--address) and NEAR and token supply (--supply-tokens)
├── polkadot/
│   ├── README.md                 Why Asset Hub, rows, how activity is found, fees, coverage, tests and results
│   ├── dot-probe.py              Endpoint check: Asset Hub, the first block of 2026, past state and events, USDT and USDC roles
│   ├── dot-report.py             RPC report on Asset Hub: wallets (--address) and DOT and asset supply (--supply-assets)
│   └── dot-find-tests.py         Finds public accounts for the tests and checks each against state
├── solana/
│   ├── README.md                 Rows, how activity is found, reconciliation, coverage, tests
│   └── solana-report.py          RPC report: wallets (--address) and mint supply (--supply-mints)
├── ton/
│   ├── README.md                 Rows, how activity is found, fees, reconciliation, coverage, tests and results
│   └── ton-report.py             RPC report: wallets (--address) and jetton supply (--supply-jettons)
└── tron/
    ├── README.md                 Rows, how activity is found, reconciliation, coverage, Streams filter and what
    │                             it needs RPC for, Run test, compare and its results, tests and results
    ├── tron-report.py            RPC report: wallets (--address) and TRC-20 supply (--supply-tokens)
    ├── tron-stream-filter.js     Streams filter (Block with Receipts + Native Block)
    └── compare-tron.py           Compares stream rows with tron-report.py rows, counting the stream's by-design gaps apart
```

Start with the README in each chain folder. It covers every row type and lists the tests to run.

## Quick start

**RPC.** You need Python 3 with `requests` and a Quicknode endpoint with archive data. The EVM scripts (Ethereum, Avalanche C-Chain, Celo, and Kaia) and BNB Smart Chain also need the debug API. The Polkadot scripts also need `scalecodec` and `xxhash`.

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

export QN_SOLANA_URL=https://<name>.solana-mainnet.quiknode.pro/<token>/
python solana/solana-report.py --address <base58> > sol_wallet.jsonl
python solana/solana-report.py --supply-mints <base58> > sol_supply.jsonl

export QN_TRON_URL=https://<name>.tron-mainnet.quiknode.pro/<token>/
python tron/tron-report.py --address T... > tron_wallet.jsonl
python tron/tron-report.py --supply-tokens T... > tron_supply.jsonl

export QN_TON_URL=https://<name>.ton-mainnet.quiknode.pro/<token>/
python ton/ton-report.py --address EQ... > ton_wallet.jsonl
python ton/ton-report.py --supply-jettons EQ... > ton_supply.jsonl

export QN_COSMOS_URL=https://<name>.cosmos-mainnet.quiknode.pro/<token>/
python cosmos/cosmos-report.py --address cosmos1... > cosmos_wallet.jsonl
python cosmos/cosmos-report.py --supply-denoms uatom > cosmos_supply.jsonl

export QN_NEAR_URL='<NEAR HTTP Provider URL>'
python near/near-report.py --address alice.near --tokens usdt.tether-token.near > near_wallet.jsonl
python near/near-report.py --supply-tokens near,usdt.tether-token.near > near_supply.jsonl

pip install scalecodec xxhash
export QN_DOT_URL='<Polkadot HTTP Provider URL>'
python polkadot/dot-probe.py
python polkadot/dot-report.py --address <SS58> --assets 1984,1337 > dot_wallet.jsonl
python polkadot/dot-report.py --supply-assets dot,1984,1337 > dot_supply.jsonl
```

For Avalanche C-Chain, Celo, or Kaia, set `QN_EVM_URL` to that chain's endpoint and run the same `evm/` commands. On Avalanche, the endpoint URL ends in `/ext/bc/C/rpc`.

The scripts cover 2026-01-01T00:00:00Z to the latest block by default. Use `--start` and `--end` (ISO 8601, UTC) to change the window. To cover exactly the blocks a stream delivers, or a short test window, these scripts also take a block range:
- `aptos-report.py`, `bnb-report.py`, `bnb-admin-state.py`, and `tron-report.py`: `--start-block` and `--end-block`
- `solana-report.py`: `--start-slot` and `--end-slot`
- `cosmos-report.py`, `near-report.py`, and `dot-report.py`: `--start-height` and `--end-height`

`evm-report.py` takes only `--start` and `--end`. To compare it with a stream, run it first and stream the blocks named on the first line of its stderr, as the Avalanche, Celo, and Kaia READMEs do.

On BNB Smart Chain, the wallet report also checks the wallet's freeze flag on USD1 and FDUSD, whether or not the wallet moved them; on TRON it checks USDT's blacklist, and on TON USDT's lock status. Add more tokens to check with `--watch-tokens` (BNB, TRON) or `--jettons` (TON). On NEAR and Polkadot, name the tokens or assets to follow with `--tokens` or `--assets`: neither RPC lists the tokens a wallet holds.

**Streams.** Add your wallets to `WALLETS` in the filter, create the Postgres table from the chain's README, and start the stream at the first block of 2026:

| Chain | Filter | Dataset | Start block |
|---|---|---|---|
| Ethereum Mainnet | `evm/evm-stream-filter.js` | Block with Receipts + debug_trace | 24136053 |
| Avalanche C-Chain Mainnet | `avalanche/avalanche-stream-filter.js` | Block with Receipts + debug_trace | 74824634 |
| Celo Mainnet | `celo/celo-stream-filter.js` | Block with Receipts + debug_trace | 55324842 |
| Kaia Mainnet | `kaia/kaia-stream-filter.js` | Block with Receipts + debug_trace | 205039476 |
| BNB Smart Chain Mainnet | `bnb/bnb-stream-filter.js` | Block with Receipts + debug_trace | 73631159 |
| Aptos Mainnet | `aptos/aptos-stream-filter.js` | Block with Transactions | 551962571 |
| TRON Mainnet | `tron/tron-stream-filter.js` | Block with Receipts + Native Block | 78854231 |

The Avalanche, Celo, and Kaia start blocks are the first blocks of the 2026 RPC runs in section 7 of the EVM README. TRON's is block 78854231, timestamped exactly 2026-01-01 00:00:00 UTC; its parent, block 78854230, is at 2025-12-31 23:59:57. On December 11 a Quicknode TRON endpoint served block 78854231 with the same hash, timestamp, and 168 transactions on both the TRON HTTP API and JSON-RPC; see the TRON README. The TRON filter has streamed only its 100-block compare range (86880010 to 86880109), not yet from its start block.

To check a stream against the RPC report, run the RPC report over the stream's blocks and compare the two with `compare-evm.py` (Ethereum, Avalanche C-Chain, Celo, Kaia), `compare-bnb.py`, `compare-aptos.py`, or `compare-tron.py` (TRON). `compare-tron.py` counts the rows the TRON stream cannot fill by design, such as fees and TRX that contracts move, as expected gaps, not differences. The Aptos README has a two-test procedure and the BNB README a three-test one, each with block ranges and the commands to clear the table between tests. The Avalanche and Celo READMEs each have three checks: the payload, a Run test on a known transaction with its expected rows, and a short-range compare; the Kaia README has the payload check and the short-range compare; the TRON README has the Run test and a short-range compare.

**SQL Explorer.** Both files run on the `evm-mainnet` cluster. Fill in the wallet placeholders and set `first_block` and `last_block`: for 2026, `first_block` is 24136053 in `evm/evm-sql-explorer.sql` and 73631159 in `bnb/bnb-sql-explorer.sql`.

## What each report covers

- **Movements:** every asset moved in or out of a wallet, with mints and burns marked, and the fee of each transaction matched to its hash. On Celo, a fee paid in a token is reported with that token and the exact amount charged. On Kaia, a fee that a fee payer paid is split between it and the sender, and a fee payer's report lists the fees it paid for others; this comes from the RPC report only, since the Kaia stream's payload carries no fee payer.
- **Supply:** every mint and burn of a listed token or asset, checked against its total supply.
- **Admin actions:** owner changes, pauses, freezes, blacklists, and blocks. The RPC reports find them two ways:
  - from the events or instructions a contract logs, in `evm-report.py`, `bnb-report.py`, `solana-report.py`, and `tron-report.py`
  - from contract or account state, which catches changes made through functions that log nothing or log something unfamiliar, in `evm-admin-state.py`, `bnb-admin-state.py`, `bnb-report.py`, `aptos-report.py`, `tron-report.py`, `ton-report.py`, `near-report.py` (access keys), and `dot-report.py` (proxies, asset roles, and freezes and blocks)

  The Aptos and BNB streams record the state writes or calls behind these changes, and `compare-aptos.py` and `compare-bnb.py` check each admin change found from state against them.
- **Chains without issuer controls:** Cosmos Hub tokens have no freeze or blacklist; `cosmos-report.py` reports the authz grants, fee grants, and withdraw addresses that hand control of a wallet's coins to another address.

## State checks

Streams and SQL Explorer record what happened in each block's transactions, logs, and traces. They don't read contract state, so some checks still need RPC:
- balance reconciliation
- paused tokens, and blacklisted or frozen wallets
- owner and admin changes that no event records
- total supply
- token symbols and decimals

With Streams, these checks take a fixed number of reads per wallet and token at the start and end of the window, however long it is, plus a short search only where a value changed. The RPC-only scripts send more requests as the window grows and the wallets transact more. Each chain's README lists the exact calls.

Solana RPC cannot read state at a past slot, so `solana-report.py` reconciles from the balances each transaction records before and after it, and its `status` rows are as of the latest slot.

## Configuration

The wallet lists in the Ethereum, Avalanche C-Chain, Celo, Kaia, BNB, and TRON filters and in the SQL queries are empty placeholders. The Aptos filter ships with the four public test wallets and three public stablecoins from its README's stream tests. The filters ship with these tokens:
- Ethereum: USDC, USDT, WETH, and PYUSD
- Avalanche C-Chain: USDC, USDt, and WAVAX
- Celo: USDC and USD₮, and USD₮'s fee currency adapter
- Kaia: USD₮ and WKLAY
- BNB Smart Chain: BSC-USD, USDC, WBNB, USD1, and FDUSD
- TRON: USDT (`TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t`). The TRON filter takes base58 addresses (`T...`) in both lists

Replace the wallets and assets with the ones to report on; each chain's README lists the test wallets to use for its stream tests.

The scripts read their endpoints from `QN_APTOS_URL`, `QN_EVM_URL`, `QN_BSC_URL`, `QN_SOLANA_URL`, `QN_TRON_URL`, `QN_TON_URL`, `QN_COSMOS_URL`, `QN_NEAR_URL`, and `QN_DOT_URL`. `QN_EVM_URL` serves Ethereum, Avalanche C-Chain, Celo, and Kaia, one chain per run. If you keep a variable per chain, copy it in before each run, for example `export QN_EVM_URL="$QN_AVA_URL"`. The repo holds no endpoint URLs, keys, or credentials, so keep them out of commits.