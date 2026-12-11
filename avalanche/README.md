# Avalanche C-Chain wallet and token report

Avalanche C-Chain is EVM-compatible, so it uses the same RPC scripts as Ethereum, in `evm/`. They read the chain from the endpoint's chain ID (43114) and apply what differs on Avalanche. This folder holds the Avalanche Streams filter and its tests.

| File | Approach |
|---|---|
| `../evm/evm-report.py` | Quicknode RPC. Wallet report (`--address`) and token supply report (`--supply-tokens`), without scanning the chain. Tested on Avalanche: see sections 6 and 7 of the EVM README. |
| `../evm/evm-admin-state.py` | Quicknode RPC. Follows each token's owner, proxy slots, paused flag, and holder flags over the window. |
| `avalanche-stream-filter.js` | Quicknode Streams filter on the Block with Receipts + debug_trace dataset. Writes the same transfer, fee, supply, and admin rows as `evm-report.py`. Built December 10, 2026; passed all three Checks below on December 11, 2026. |
| `../evm/compare-evm.py` | Compares the stream's rows with `evm-report.py`'s, block by block and row by row, after checking that the stream holds exactly the RPC runs' blocks. |
| `AVALANCHE_MAINNET-BLOCK_WITH_RECEIPTS_DEBUG_TRACE-101100318.json` | The Ethereum filter's Run test output on block 101100318 (Check 1). |

## Run (RPC)

From the repository root, with your Quicknode Avalanche C-Chain endpoint:

```
export QN_EVM_URL=<your Quicknode Avalanche C-Chain endpoint URL>
python evm/evm-report.py --address 0x... [--start ISO] [--end ISO] > avax_wallet.jsonl 2> avax_wallet.log
python evm/evm-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO] > avax_supply.jsonl 2> avax_supply.log
python evm/evm-admin-state.py --tokens 0x...,0x... [--holders 0x...] [--start ISO] [--end ISO] > avax_admin_state.jsonl
```

`--start` defaults to 2026-01-01T00:00:00Z. The first line of stderr names the window's first and last block and their hashes; the first block of a 2026 run is the block to start a 2026 stream at.

## What is specific to Avalanche

- **Fees.** The C-Chain burns its base fee, but `evm-report.py` only computes the burnt part on Ethereum, so `burnt_wei` is null on Avalanche fee rows, in the RPC report and the stream alike.
- **WAVAX** `Deposit` and `Withdrawal` count as mints and burns, as WETH's do on Ethereum.
- **USDt** (`0x9702230a8ea53601f5cd2dc00fdbc13d4df4a8c7`) is one of Tether's newer contracts: it blocks a holder with `BlockPlaced` and releases it with `BlockReleased`, which both scripts and the filter report as `blacklisted` and `unblacklisted` admin rows.

## Streams with a filter: avalanche-stream-filter.js

The filter is `evm/evm-stream-filter.js` with Avalanche's settings at the top. Below the line marked `shared with the other EVM filters from here on`, the code is the same in all four EVM filters, except that only the Ethereum filter computes `burnt_wei`. Next to the earlier Ethereum filter, it adds Tether's `BlockPlaced` and `BlockReleased`, and the `fee_token` fields `evm-report.py` writes on every fee row.

At the top of the file:
- **`WALLETS`**: the wallets to report on, lowercase. It ships empty.
- **`TOKENS`**: the tokens whose mints, burns, and admin events to report. It ships with USDC, USDt, and WAVAX. Each `symbol` is what the contract's `symbol()` returns (`USDt`, not `USDT`), since the compare checks it against `evm-report.py`'s on-chain read.

To set up the stream, follow section 2 of the EVM README: select **Avalanche C-Chain Mainnet** and the **Block with Receipts + debug_trace** dataset, paste this filter in place of the Ethereum one, and create the Postgres table with your own name, for example `avalanche_stream`.

## Checks

A stream is ready to use once it passes all three. As of December 11, 2026:

| Check | What it shows | Status |
|---|---|---|
| 1. Payload | The dataset holds what the filter reads | Passed |
| 2. Run test on a known transaction | The filter's rows for one transaction match `evm-report.py`'s field by field | Passed, inside Check 3's stream |
| 3. Short range | A stream over about 15 minutes of blocks matches `evm-report.py` row for row | Passed: 852 blocks, every row matched |

No admin event happened in Check 3's window, so the filter's admin rows (blacklists, `BlockPlaced`, pauses, ownership changes) have not yet been compared with `evm-report.py` on Avalanche.

### Check 1: payload (passed)

The file in this folder is the Ethereum filter's Run test output on block 101100318, with `WALLETS` empty. Its block entry shows 2 transactions, 2 receipts, and 2 traces, with `untraced` 0 and `missing_receipts` 0: the Avalanche payload arrives with the same keys (`block`, `receipts`, `trace`) as Ethereum's, and a callTracer trace for every transaction.

### Check 2: Run test on a known transaction (passed)

Passed on December 11, 2026, inside Check 3: that stream ran this filter with `WALLETS` set to the test wallet over blocks that include 101100318, and `compare-evm.py` matched every field of the rows below with `evm-report.py`'s. The editor's Run test on the single block gives the same rows; it was not run separately.

To run it on its own, set `WALLETS` to the test wallet in the filter editor, then run the test on block **101100318**:

```
const WALLETS = new Set([
  "0xf64b5654208f8e0fc532efb6b276b6bf4490c3f7",
]);
```

Expected output, from Check 3's RPC run of this wallet (`out/cmp_avax_0xf64b5654208f8e0fc532efb6b276b6bf4490c3f7.jsonl`, transaction `0x4de4ec8b71c1390188d0037096f59819619c43cb4c7d791a90dbdbddc407a5e9`):
- The block entry: block 101100318, hash `0x5b41347171bc805945f456d52d7f5cba51c9dd4fb1b0b7b5ebd7f5c210d15def`, `untraced` 0, `missing_receipts` 0.
- A `fee` row with `fee_wei` `924472518489450` (`fee` `0.000924472518489450`), `payer` the wallet, and in `fee_detail`: `gas_used` 123263, `effective_gas_price` 7500000150, `base_fee_per_gas` 7500000000, `priority_wei` `18489450`, `burnt_wei` null, `l1_fee_wei` `0`, `tx_type` 2. `fee_token` is `native`, with `fee_token_symbol` `AVAX`.
- Three `out` `transfer` rows: 0.001541521349620420 AVAX sent as the call's value to `0x0938b2b3b4ba6267ea11e9eaca849b470e10f4c8` (`via` `call`, `trace_address` `[]`), and two USDt Transfers, 86 base units (`0.000086`) at log index 3 to `0x4d1fe92c1c5ec29f54c2622451a70b5f1b897223` and 109 base units (`0.000109`) at log index 5 to `0xf77a3f05b16326b1a13ec4a5125fcbe127c7b8b8`.

Compare every field of those rows with the RPC rows for the same transaction:

```
grep 0x4de4ec8b71c1390188d0037096f59819619c43cb4c7d791a90dbdbddc407a5e9 out/cmp_avax_0xf64b5654208f8e0fc532efb6b276b6bf4490c3f7.jsonl
```

The `wallet` and `spam_suspect` fields are stream only, and `discovered_by`, `source`, `balance_verified`, and `symbol_flags` differ by design, as in the compare. Every other field must match.

### Check 3: short range (passed)

Run the RPC report first over a short window around the same transaction, then stream exactly the blocks it names:

```
export QN_EVM_URL=<your Quicknode Avalanche C-Chain endpoint URL>
W=0xf64b5654208f8e0fc532efb6b276b6bf4490c3f7
TOKENS=0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e,0x9702230a8ea53601f5cd2dc00fdbc13d4df4a8c7,0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7
python evm/evm-report.py --address $W --start 2026-11-22T20:20:00Z --end 2026-11-22T20:35:00Z > out/cmp_avax_$W.jsonl 2> out/cmp_avax_$W.log
python evm/evm-report.py --supply-tokens $TOKENS --start 2026-11-22T20:20:00Z --end 2026-11-22T20:35:00Z > out/cmp_avax_supply.jsonl 2> out/cmp_avax_supply.log
head -1 out/cmp_avax_supply.log
```

The last command prints the window's blocks (`blocks X..Y`). Check that it names `avalanche (chain id 43114)`: with another chain's endpoint still in `QN_EVM_URL`, the run reads that chain instead. Run the stream with `WALLETS` set to the test wallet and Start and End set to X and Y, into an empty table, and wait until the dashboard shows it finished at Y. Then:

```
psql "$PG" -At -c "SELECT data FROM public.avalanche_stream ORDER BY (data->>'from_block_number')::bigint" > out/cmp_avax_stream.jsonl
python evm/compare-evm.py --stream out/cmp_avax_stream.jsonl --supply out/cmp_avax_supply.jsonl \
  --wallet $W out/cmp_avax_$W.jsonl
```

Before comparing any rows, `compare-evm.py` checks that the stream holds blocks X..Y, each once and no other block. It reads X and Y from the first line of each run's `.log`, which the commands above write beside the `.jsonl` files, so keep them there. Its `# window:` line ends in `READY` or `NOT READY`. On `NOT READY` it stops with `# result: NOT COMPARED` and exits 1:

| `# window:` shows | Cause | Fix |
|---|---|---|
| Blocks outside the window | The table still holds another stream's or test's rows | Clear the table and run the stream over X..Y again |
| Blocks missing | The stream has not finished | Wait for the dashboard to show block Y, then export again |
| Blocks delivered more than once | Deliveries overlapped, for example after a restart or a restream on reorg | Clear the table and run the stream over X..Y again |

An `# error:` line instead means an RPC file's log is missing or the runs name different windows; run them again with the same `--start` and `--end`.

Passes when `# window:` says `READY`, `# stream:` shows no parent-hash breaks or incomplete payloads, there are no warnings, every `transfer`, `fee`, `supply`, and `admin` row matched, and `# result: MATCH`.

#### Result, December 11, 2026

The window is blocks 101099881..101100732 (852 blocks). The stream held each of them once, with no other block:

```
# window: the RPC files cover blocks 101099881..101100732 (852); the stream holds 101099881..101100732, 0 blocks outside the window, 0 of the window's blocks missing, 0 delivered more than once -> READY
# stream: blocks 101099881..101100732 (852 of 852), 0 missing, 0 parent-hash breaks, 0 blocks with an incomplete payload
# transfer: 21 stream rows, 21 RPC rows -> 21 matched, 0 fields differ, 0 stream only, 0 RPC only
# fee: 9 stream rows, 9 RPC rows -> 9 matched, 0 fields differ, 0 stream only, 0 RPC only
# supply: 110 stream rows, 110 RPC rows -> 110 matched, 0 fields differ, 0 stream only, 0 RPC only
# admin: 0 stream rows, 0 RPC rows -> 0 matched, 0 fields differ, 0 stream only, 0 RPC only
# result: MATCH
```
