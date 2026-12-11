# TRON wallet and token report

The wallet and token report for TRON, in the same row format as the Aptos, Ethereum, and BNB Smart Chain reports:
- **Wallet report:** for one wallet and a time window, every TRX and TRC-20 movement in or out of the wallet, the fee of each transaction it sent, and admin events about it: blacklisting, destroyed funds, ownership changes, pauses, and account permission updates.
- **Token supply report:** for each TRC-20 token, every mint and burn, including USDT `Issue`, `Redeem`, and `DestroyedBlackFunds`, and every admin event of the contract.

| File | Approach |
|---|---|
| `tron-report.py` | Quicknode RPC: the TRON HTTP API and the endpoint's Ethereum-style JSON-RPC. Finds one wallet's or token's activity without scanning blocks. |
| `tron-stream-filter.js` | Quicknode Streams filter for the Block with Receipts + Native Block dataset. Emits the rows the payload supports in `tron-report.py`'s format, and an `rpc_needed` row for each transaction whose fee or TRX amount must come from RPC. See Streams filter below. |
| `compare-tron.py` | Compares the stream's rows with `tron-report.py`'s over the same blocks, counting the gaps the stream has by design apart from real differences. See Compare below. |

Status: all three tests of `tron-report.py` passed on 2026-12-08; the Results table below has the details. The test endpoint served `eth_call` only at the latest block, so token balances and `totalSupply` were not reconciled over the window (see Limits). Not yet tested: a USDT `Issue` or `Redeem`, an ownership change, and an account permission update, since none happened in the test windows. `tron-stream-filter.js` passed its Run test on block 86880010 on 2026-12-11, with and without the native block (see Run test below). The same day, `compare-tron.py` matched the stream's rows with `tron-report.py`'s over blocks 86880010 to 86880109 (see Compare results below).

## Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode TRON mainnet endpoint. The script uses:
  - `/wallet/getaccountbalance` for the TRX balance at a past block
  - `/wallet/getblockbalance` for every TRX balance operation in a block
  - `/wallet/gettransactionbyid` and `/wallet/gettransactioninfobyid` for each transaction's contract and fee
  - `eth_getLogs` and `eth_call` on `/jsonrpc` for TRC-20 logs and reads

## Run

```
export QN_TRON_URL=https://<name>.tron-mainnet.quiknode.pro/<token>/
python tron/tron-report.py --address T... [--start ISO] [--end ISO] [--watch-tokens T...,T...] [--samples N] > tron_wallet.jsonl 2> tron_wallet.log
python tron/tron-report.py --supply-tokens T...,T... [--start ISO] [--end ISO] > tron_supply.jsonl 2> tron_supply.log
```

- `--start` defaults to `2026-01-01T00:00:00Z`. Without `--end`, the window runs to the latest solidified block.
- `--start-block` and `--end-block` set the window by block number instead. Use them to cover exactly the blocks a stream delivers.
- `--watch-tokens` lists TRC-20 tokens whose blacklist and pause flags to check for the wallet, as well as USDT (`TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t`) and the tokens it moved.
- `--samples` adds evenly spaced TRX balance reads to the search (default 0). See Limits.
- `--log-chunk` sets the blocks per `eth_getLogs` request (default 5,000). The script halves a range the endpoint refuses.
- Every address must be a base58check TRON address starting with `T`. Anything else stops the run before any request.

## How the wallet report finds activity

TRON nodes keep no per-account transaction list, and TRON accounts have no nonce. So the report combines three sources:

1. **TRC-20 transfers:** `eth_getLogs` topic filters on `Transfer` with the wallet as sender or recipient.
2. **Blocks where the TRX balance changed:** a binary search on `/wallet/getaccountbalance`, the balance at a past block. Every block with one of the wallet's TRC-20 transfers is added, since the wallet may have paid a fee there.
3. **What changed in each of those blocks:** `/wallet/getblockbalance` lists every TRX balance operation in a block, by transaction. Fees are included, and so are internal TRX transfers from contracts.

Admin events about the wallet come from logs:
- USDT-style `AddedBlackList`, `RemovedBlackList`, and `DestroyedBlackFunds`
- USDC-style `Blacklisted` and `UnBlacklisted`
- `OwnershipTransferred` to or from the wallet
- pauses of the tokens checked

The USDT-style events name the wallet in the log data on Ethereum, but TRON's USDT indexes it as a topic. The script reads it from either place. A `DestroyedBlackFunds` event is also a burn: a `transfer` row with `kind` `burn` in the wallet report and a `supply` row in the supply report.

Account permission updates the wallet sent are `admin` rows too, since they change who controls the account.

Where the endpoint serves `eth_call` at past blocks, the report also searches the wallet's `isBlackListed` flag and each token's `paused()` flag over the window. A change with no known event in its block becomes an `admin` row with `discovered_by` `state_change`.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | TRX movement, net of the fee, one per transaction: `kind` is `transfer`, `contract_call`, `stake`, `unstake`, `unstake_withdraw`, `reward_withdraw`, or the contract type. Or a TRC-20 transfer: `kind` is `transfer`, `mint`, or `burn` |
| `fee` | Transaction the wallet sent: `fee_sun`, the energy and bandwidth fees and usage from its receipt, and `burnt_sun`. TRON burns the TRX paid for energy and bandwidth. A transaction covered by staked energy and free bandwidth has a fee of 0 |
| `admin` | Admin event, permission update (`permissions_updated`, with the new owner and active permissions), or flag change found from state |
| `status` | At the window's last block, or now where past reads are not served (`status_block`): the wallet's TRX balance, with its stake, votes, unclaimed rewards, permissions, and TRC-10 balances now; and per token checked, the wallet's balance, `holder_blacklisted`, `paused`, and `owner()` |
| `supply` | Supply report: mint or burn, with the account |

## Reconciliation

Stderr prints:
- **TRX:** the balance change over the window (from `/wallet/getaccountbalance` at both ends) against the rows found.
- **Each token:** the same check with `balanceOf` at both ends, where the endpoint serves `eth_call` at past blocks. Otherwise it says `not reconciled`.
- **Supply report:** mints and burns counted by event, admin events counted by event, and the `totalSupply()` change against minted minus burnt, under the same condition.

## What this covers

| Requirement | On TRON |
|---|---|
| R1, from 2026-01-01 | `--start` default |
| R2, all in and out transactions, no block scan | TRC-20 from logs; TRX from the balance search and `getblockbalance`. See Limits for TRC-10 |
| R3, fee per transaction | `fee` rows from `gettransactioninfobyid` |
| R6 mint, R8 burn | `transfer` and `supply` rows, including USDT `Issue`, `Redeem`, and `DestroyedBlackFunds` |
| R7 owner change | `OwnershipTransferred` admin rows, and `permissions_updated` for the account's own keys |
| R9 freeze, R10 blacklist | USDT `AddedBlackList` and `RemovedBlackList`, USDC-style `Blacklisted`, `isBlackListed` searched from state, and `DestroyedBlackFunds` |

## Limits

- **TRX movements that cancel out:** the balance search finds a block only where the balance at the two ends of a searched range differs. Two TRX movements that cancel out exactly inside one range are not seen. `--samples` narrows the ranges, and the TRX reconciliation shows whether anything is missing.
- **TRC-10 tokens:** TRC-10 transfers emit no logs and often cost no TRX, so they are not listed. The `status` row shows the wallet's TRC-10 balances now.
- **Past reads:** some endpoints serve `eth_call` only at `latest`; the endpoint used for the tests did. Then:
  - token balances and `totalSupply()` are not reconciled over the window;
  - blacklist and pause flags are not searched from state, so a change made without an event is not found;
  - token `status` rows are as of now.

  Stderr says so. USDT logs an event for every blacklisting and destruction, so its rows are complete either way.
- **USDT issuance:** `Issue` and `Redeem` move the token owner's balance without naming it. They show in the supply report, not in the owner's wallet report.

## Streams filter

`tron-stream-filter.js` is a filter for a Quicknode Stream on TRON mainnet with the **Block with Receipts + Native Block** dataset (`block_with_receipts_native_block`). It sends one message per block: a `blocks` entry with the block's hash, parent hash, and payload counts, so Postgres can show that no block was skipped, and the block's rows in `tron-report.py`'s format (base58 addresses, hashes without `0x`).

Use this dataset, not plain Block with Receipts. The EVM block shows a TRC-10 transfer's amount as the transaction's `value`, so without the native block a TRC-10 transfer looks like a TRX transfer, and stakes, contract types, and permission updates are not visible. A block that arrives without its native block has `missing_native` above 0 and its `payload_keys` recorded.

Start the stream at block 78854231, the first block of 2026. On 2026-12-11 a Quicknode TRON endpoint served it on both APIs:
- `/wallet/getblockbynum`: block ID `0000000004b338578474ba7a2a5fd3f2e19d303cb79f30d0b8e05ee361607b33`, timestamp 1767225600000 (2026-01-01 00:00:00 UTC), 168 transactions.
- `eth_getBlockByNumber` on `/jsonrpc`: the same hash with `0x`, timestamp `0x6955b900` (the same second), 168 transactions.
- Its parent, block 78854230, has the block ID that 78854231 names as its parent hash, and timestamp 1767225597000 (2025-12-31 23:59:57 UTC).

Settings at the top of the file:
- `WALLETS`: the wallets to report on, as base58check addresses. Empty as shipped.
- `TOKENS`: the TRC-20 tokens whose every mint, burn, and admin event to report, with their symbol and decimals. USDT as shipped.

Every call checks that each address in `WALLETS` and `TOKENS` survives a round trip to hex and back, so a mistyped address, or a SHA-256 the Streams runtime computes wrongly, stops the filter instead of writing wrong addresses.

From the payload alone, the filter writes:
- `transfer` rows for TRC-20 transfers, mints, and burns, including USDT `Issue`, `Redeem`, and `DestroyedBlackFunds`
- `transfer` rows for the TRX a transaction's own contract moved: `TransferContract`, `call_value` on `TriggerSmartContract`, and stakes
- `supply` rows for the listed tokens
- `admin` rows for every admin event of the listed tokens, admin events naming a wallet from any contract, and `permissions_updated`
- a `fee` row for each transaction a wallet sent, with `fee_sun` and `fee` null and the receipt's `receipt_gas_used`

An `rpc_needed` row lists, per transaction, what the payload did not hold:

| `needs` | What is missing | RPC that fills it |
|---|---|---|
| `fee` | The TRX burnt for energy and bandwidth. The receipt's `gasUsed` is energy, not TRX, and staked energy and free bandwidth cover part of the cost | `/wallet/gettransactioninfobyid` |
| `trx_amount` | The TRX released by unstaking, unstake withdrawals, reward claims, cancelled unstakes, and contract types the filter does not list | `/wallet/getblockbalance` for the block |
| `token_info` | Symbol and decimals of a token not in `TOKENS` | `eth_call` `symbol()` and `decimals()` |
| `native_block` | The transaction had no native block, so TRX cannot be told from TRC-10 | `/wallet/gettransactionbyid` |

Three things need RPC with no `rpc_needed` row to point at them:
- **Internal TRX transfers:** TRX a contract sends to a wallet, including refunds to the sender. TRON Streams has no trace datasets and these transfers emit no logs, so only `tron-report.py`'s balance search and `getblockbalance` find them. Run it for every wallet over the whole window.
- **State reads:** blacklist and pause changes with no event, pause events of tokens a wallet moved that are not in `TOKENS`, and the `status` rows.
- **Reconciliation:** the balance change over the window against the rows found.

Where the filter's rows and `tron-report.py`'s differ by design:
- `tron-report.py` writes one TRX row per transaction, net of internal transfers; the filter writes the top-level amount only. They differ where a contract call also sent TRX back.
- `tron-report.py` takes TRX counterparties from `getblockbalance` operations, so they can differ from the filter's.
- The filter writes a `fee` row for every transaction a wallet sent. `tron-report.py` finds only those that changed the TRX balance or moved a token, so a transaction paid for entirely with free bandwidth and staked energy shows only in the stream.
- The filter reports blacklist events naming a wallet from any contract. `tron-report.py` checks USDT, the tokens the wallet moved, and `--watch-tokens`.

### Run test

On 2026-12-11 the filter was run with the Run test in the Quicknode Streams dashboard, on block 86880010, with `WALLETS` set to `TUTcqhDBRgZtvThaA68URxg5qRTRPdSBcZ` and `THbMEHq7xC8kCUNcG75PCSZhVLFNHBYxvm`. In that block the first sent the second 20 USDT, in tx `e92b8708230e3c730f9a7d14a924ab1b42ed0a148ba5ac8c589deeab063ec1fd`; neither wallet is in any other transaction of the block. Every value below was checked against TronScan.

| Dataset | Result |
|---|---|
| Block with Receipts + Native Block | Passed. The `blocks` entry has TronScan's hash and parent hash, `timestamp_utc` `2026-10-06T18:52:36+00:00`, 365 transactions, receipts, and native transactions, and nothing missing. The two USDT `transfer` rows carry TronScan's addresses, `amount` `20.000000`, and each other as counterparty. The `fee` row has `contract_type` `TriggerSmartContract`, `fee_limit` 100000000, and `receipt_gas_used` 64285, which is TronScan's `energy_usage_total` for the transaction. The `rpc_needed` row asks only for `fee`; TronScan shows the fee was 0. There is no TRX row, since the call moved no TRX |
| Block with Receipts, no native block | Passed as the fallback: the same two USDT rows; `missing_native` 365 with `payload_keys` `block` and `receipts`; `contract_type` and `fee_limit` null; and `rpc_needed` asking for `fee` and `native_block` |

The payload carries addresses as hex. The filter's base58 addresses match TronScan's, so its SHA-256 and base58 encoding work in the Streams runtime. Not yet seen in a Run test: TRX transfers, stakes, permission updates, TRC-10 transfers, mints, burns, and admin events.

### Compare

`compare-tron.py` reads the stream table's `data` column and `tron-report.py`'s output over the same blocks: one `--address` run per wallet and one `--supply-tokens` run for the filter's `TOKENS`, each run with `--start-block` and `--end-block` and its log kept beside it.

```
psql "$PG" -At -c "SELECT data FROM public.tron_stream ORDER BY (data->>'from_block_number')::bigint" > out/cmp_tron_stream.jsonl
python tron/compare-tron.py --stream out/cmp_tron_stream.jsonl --supply out/cmp_tron_supply.jsonl --wallet T... out/cmp_tron_T....jsonl [--tokens T...,T...] [--watch-tokens T...,T...] [--show-expected]
```

- `--tokens` is the filter's `TOKENS` (default USDT, as the filter ships). `--watch-tokens` is what the wallet runs were given.
- It stops with `NOT COMPARED` when the stream does not hold exactly the runs' blocks, or no supply run covers a token in `--tokens`.
- It fails on parent-hash breaks, incomplete payloads, block hashes the two sides read differently, and a `MISMATCH` in a run's own reconciliation.
- Rows pair by their place on chain. TRX rows pair by wallet and transaction, not direction, since `tron-report.py`'s are net of internal transfers. The stream's null fee, and null symbol and amount for tokens outside `TOKENS`, are not differences, and TRX counterparties are not compared.
- A row on one side only, or a field difference, that the stream has by design counts as an expected gap under one of these reasons, not as a difference. `--show-expected` prints them.

| Reason | Counted when |
|---|---|
| `internal_trx` | An RPC TRX row for a contract type whose amount the filter does not read, a contract call's TRX row whose amount or direction differs, or a stream contract-call TRX row with no RPC row (paid back within the transaction) |
| `trx_amount` | An RPC TRX row for a transaction the stream marked `trx_amount` or `native_block` |
| `stream_only_fee` | A stream `fee` row with no RPC row |
| `state_read` | An RPC `admin` row found from state (`discovered_by` `state_change`) |
| `token_not_listed` | An RPC `admin` or `supply` row of a token outside `--tokens` that names no wallet |
| `admin_scope` | A stream USDT-style blacklist row naming a wallet, from a token `tron-report.py` did not check for it |

- It prints the stream's `rpc_needed` rows counted by need, with how many an RPC row over the same transaction filled.
- `# result: MATCH` means no differences beyond the expected gaps. Otherwise the result is `DIFFERENCES`.

### Compare results

On 2026-12-11 the filter streamed blocks 86880010 to 86880109 (100 blocks) into Postgres, with the two Run test wallets in `WALLETS` and USDT in `TOKENS`. `tron-report.py` ran over the same blocks with `--start-block` and `--end-block`: once per wallet and once with `--supply-tokens` for USDT.

| Check | Result |
|---|---|
| Window | `READY`: the stream holds exactly the runs' 100 blocks, none outside the window, missing, or delivered twice |
| Blocks | 100 of 100, 0 parent-hash breaks, 0 incomplete payloads |
| `transfer` | 5 of 5 matched, 0 fields differ: the 20 USDT transfer in block 86880010 for both wallets, and three USDT transfers into `THbMEHq7xC8kCUNcG75PCSZhVLFNHBYxvm` of 1,001.000000, 420.000000, and 55.109049 USDT in blocks 86880064, 86880075, and 86880081 |
| `fee` | 1 of 1 matched: `TUTcqhDBRgZtvThaA68URxg5qRTRPdSBcZ`'s transaction in block 86880010, which `tron-report.py` gives a `fee_sun` of 0 |
| `supply`, `admin` | 0 rows on either side: no USDT mint, burn, or admin event in the range |
| `rpc_needed` | 1 transaction asking for `fee`, filled by the RPC `fee` row |
| Expected gaps | None |
| Result | `MATCH` |

The range held only USDT transfers and one fee, so no expected gap was exercised. Not yet compared: TRX transfers, stakes, permission updates, TRC-10 transfers, mints, burns, and admin events.

## Tests

Every test runs on public addresses. Run from the repository root.

```
export QN_TRON_URL=https://<name>.tron-mainnet.quiknode.pro/<token>/
mkdir -p out
```

**T1: USDT supply and blacklist events** over 7 days:

```
python tron/tron-report.py --supply-tokens TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/tron_t1_usdt.jsonl 2> out/tron_t1_usdt.log
```

**T2: a blacklisted wallet whose funds were destroyed.** Take the `subject` of a `DestroyedBlackFunds` `admin` row from T1 and run it over the same 7 days. The run below used `TG4ME2SkmQBSSow997NhdSj5u3cg631Nfs`:

```
python tron/tron-report.py --address TG4ME2SkmQBSSow997NhdSj5u3cg631Nfs --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/tron_t2_blacklisted.jsonl 2> out/tron_t2_blacklisted.log
```

**T3: an active wallet.** Take the `subject` of a `RemovedBlackList` `admin` row from T1, which usually moves funds once freed, and run it from the day of its removal, then again with `--samples 24`. The run below used `TE7Fecv2PmrHiYAtisis2F29cSEPvJCeBF`, removed on Dec 1:

```
python tron/tron-report.py --address TE7Fecv2PmrHiYAtisis2F29cSEPvJCeBF --start 2026-12-01T00:00:00Z --end 2026-12-07T00:00:00Z > out/tron_t3_active.jsonl 2> out/tron_t3_active.log
python tron/tron-report.py --address TE7Fecv2PmrHiYAtisis2F29cSEPvJCeBF --start 2026-12-01T00:00:00Z --end 2026-12-07T00:00:00Z --samples 24 > out/tron_t3_samples.jsonl 2> out/tron_t3_samples.log
```

Checks:

```
grep -H -E "MISMATCH|warning|not reconciled|Traceback|error" out/tron_*.log
grep -H -E "\-> (OK|MISMATCH)|state |admin:|supply " out/tron_*.log
for f in out/tron_*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
diff <(grep -v '"record": "status"' out/tron_t3_active.jsonl) <(grep -v '"record": "status"' out/tron_t3_samples.jsonl) && echo SAME
```

| Test | Passes when |
|---|---|
| T1 | `supply` rows for `Issue`, `Redeem`, or `DestroyedBlackFunds`; `admin` rows for `AddedBlackList`; and USDT `OK` against `totalSupply()`, or `not reconciled` with the past-read warning |
| T2 | A `blacklisted_funds_destroyed` `admin` row and a USDT `transfer` row with `kind` `burn` for the wallet, `holder_blacklisted` true in the USDT `status` row, and TRX `OK`. A `blacklisted` row appears too where the wallet was blacklisted inside the window |
| T3 | TRX `OK`; a `fee` row for every transaction the wallet sent; the `unblacklisted` row; and `SAME` from the `diff`, so the `--samples 24` run found the same rows |

### Results

All runs on 2026-12-08, on an endpoint that served `eth_call` only at the latest block.

| Test | Input | Result |
|---|---|---|
| T1 | USDT, 2026-11-30 to 2026-12-07 (blocks 88440820 to 88642362) | Passed. 9 `DestroyedBlackFunds` burns totalling 1,475,268.997140 USDT. Admin events: 101 `AddedBlackList`, 9 `DestroyedBlackFunds`, and 7 `RemovedBlackList`, all sent by `TRLi4KskHxfACnxKzLrf2wNHauWUQpwziN`. No `Issue` or `Redeem` in the window. `totalSupply` not reconciled. The first run found no burns, because TRON's USDT indexes the holder in `DestroyedBlackFunds`; the script now reads either layout |
| T2 | `TG4ME2SkmQBSSow997NhdSj5u3cg631Nfs`, same window | Passed. A burn row for 160,862.051500 USDT and a `blacklisted_funds_destroyed` row, both in tx `55225d56451467414195cdb437b6b51506be8afec57db3ca47bb2e7954942cb6` on Nov 30 at 16:37 UTC. `holder_blacklisted` true and a USDT balance of 0, as of now. No `blacklisted` row: the wallet was blacklisted before the window. TRX `OK` with no change |
| T3 | `TE7Fecv2PmrHiYAtisis2F29cSEPvJCeBF`, 2026-12-01 to 2026-12-07 | Passed. 15 blocks with a TRX balance change and 4 USDT transfer logs, giving 15 `transfer` rows. 5 `fee` rows for the 5 transactions it sent. The `unblacklisted` row. TRX `OK` (a change of -89.239972 TRX, all explained). The `--samples 24` run found the same rows |
