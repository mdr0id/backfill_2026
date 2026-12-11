# Celo wallet and token report

Celo is EVM-compatible, so it uses the same RPC scripts as Ethereum, in `evm/`. They read the chain from the endpoint's chain ID (42220) and apply what differs on Celo. This folder holds the Celo Streams filter and its tests.

| File | Approach |
|---|---|
| `../evm/evm-report.py` | Quicknode RPC. Wallet report (`--address`) and token supply report (`--supply-tokens`), without scanning the chain. Tested on Celo: see sections 6 and 7 of the EVM README. |
| `../evm/evm-admin-state.py` | Quicknode RPC. Follows each token's owner, proxy slots, paused flag, and holder flags over the window. |
| `celo-stream-filter.js` | Quicknode Streams filter on the Block with Receipts + debug_trace dataset. Writes the same transfer, fee, supply, and admin rows as `evm-report.py`, including fees paid in tokens. Built December 10, 2026; passed all three Checks below on December 11, 2026. |
| `../evm/compare-evm.py` | Compares the stream's rows with `evm-report.py`'s, block by block and row by row, after checking that the stream holds exactly the RPC runs' blocks. |

## Run (RPC)

From the repository root, with your Quicknode Celo endpoint:

```
export QN_EVM_URL=<your Quicknode Celo endpoint URL>
python evm/evm-report.py --address 0x... [--start ISO] [--end ISO] > celo_wallet.jsonl 2> celo_wallet.log
python evm/evm-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO] > celo_supply.jsonl 2> celo_supply.log
python evm/evm-admin-state.py --tokens 0x...,0x... [--holders 0x...] [--start ISO] [--end ISO] > celo_admin_state.jsonl
```

`--start` defaults to 2026-01-01T00:00:00Z. The first line of stderr names the window's first and last block and their hashes; the first block of a 2026 run is the block to start a 2026 stream at.

## What is specific to Celo

- **CELO is also an ERC-20.** Its token contract (`0x471ece3750da237f93b8e339c536989b8978a438`) logs a `Transfer` that moves the native balance itself. Both scripts and the filter report those as native rows (`asset` `native`, `via` `log`, `token_contract` the CELO contract), not as token rows. CELO sent as a call's value logs no such event and comes from the trace, as on Ethereum.
- **Fees paid in tokens (CIP-64).** A transaction can pay its fee in a token through a fee currency (`feeCurrency`, type 123). The token is charged with a `Transfer` from the sender to `0x000000000000000000000000000000000ce106a5` before the transaction runs, and the unused part is refunded with a `Transfer` back after it. Those come out as `fee_charge` and `fee_refund` rows, and the fee row's `fee_token_amount` is the charge less the refund, in the token's own units. `fee_wei` is then in the fee currency's units, and `fee_symbol` is null.
- **Fee currency adapters.** A token with fewer than 18 decimals, such as USD₮ and USDC, is paid through an adapter contract. `evm-report.py` asks the adapter for its token; the filter cannot make calls, so it lists the known adapters in `FEE_TOKENS` and otherwise takes the token from the charge `Transfer` in the same transaction.
- **L1 fee.** Celo is an L2, so its receipts carry an `l1Fee`, which both add to `fee_wei` and report as `l1_fee_wei`.
- **Fees.** `burnt_wei` is null, as on every chain but Ethereum.
- **Tether's symbol is USD₮**, with the Tugrik sign, as the contract's `symbol()` returns it.

## Streams with a filter: celo-stream-filter.js

The filter is `evm/evm-stream-filter.js` with Celo's settings at the top. Below the line marked `shared with the other EVM filters from here on`, the code is the same in all four EVM filters, except that only the Ethereum filter computes `burnt_wei`.

At the top of the file:
- **`WALLETS`**: the wallets to report on, lowercase. It ships empty.
- **`TOKENS`**: the tokens whose mints, burns, and admin events to report. It ships with USDC and USD₮. List every token a wallet pays fees in: the fee row gives the amount in that token's units only for a listed token.
- **`FEE_TOKENS`**: each known fee currency adapter and its token. It ships with USD₮'s adapter (`0x0e2a3e05bc9a16f5292a6170456a710cb89c6f72`).

To set up the stream, follow section 2 of the EVM README: select **Celo Mainnet** and the **Block with Receipts + debug_trace** dataset, paste this filter in place of the Ethereum one, and create the Postgres table with your own name, for example `celo_stream`.

## Checks

A stream is ready to use once it passes all three. As of December 11, 2026:

| Check | What it shows | Status |
|---|---|---|
| 1. Payload | The dataset holds what the filter reads | Passed |
| 2. Run test on a known transaction | The filter's rows for one transaction match `evm-report.py`'s field by field | Passed, inside Check 3's stream |
| 3. Short range | A stream over about 10 minutes of blocks matches `evm-report.py` row for row | Passed: 600 blocks, every row matched, including a fee paid in USD₮ |

No admin event happened in Check 3's window, so the filter's admin rows (blacklists, freezes, pauses, ownership changes) have not yet been compared with `evm-report.py` on Celo.

### Check 1: payload (passed)

The raw Streams payload of block 83133829, fetched with **Fetch payload** in the dashboard, has the same keys as Ethereum's (`block`, `receipts`, `trace`), and the Celo fields the filter needs:
- Transactions that pay in a token carry `feeCurrency` (type `0x7b`, 123), among them the test transaction below.
- Receipts carry `l1Fee` and `baseFee`.
- The block's first transaction is the L2 system deposit (type `0x7e`, from `0xdeaddeaddeaddeaddeaddeaddeaddeaddead0001`), with a gas price of 0. The filter treats it like any other transaction, so it only produces rows if a listed wallet is in it.

### Check 2: Run test on a known transaction (passed)

Passed on December 11, 2026, inside Check 3: that stream ran this filter with `WALLETS` set to the test wallet over blocks that include 83133829, and `compare-evm.py` matched every field of the rows below with `evm-report.py`'s, among them the `fee_charge` (3365 base units of USD₮) and `fee_refund` (833) whose difference is the fee row's 2532. The editor's Run test on the single block gives the same rows; it was not run separately.

To run it on its own, set `WALLETS` to the test wallet in the filter editor, then run the test on block **83133829**:

```
const WALLETS = new Set([
  "0x6024f0a6147d42cf6fd97df408196a88ba2d1e61",
]);
```

Expected output, from Check 3's RPC run of this wallet (`out/cmp_celo_0x6024f0a6147d42cf6fd97df408196a88ba2d1e61.jsonl`, transaction `0x10045b30022fd554989e993ddea8745d06bc8992889fe191709a96fee26ca473`, a fee paid in USD₮):
- The block entry: block 83133829, hash `0xf95b070312b41c25d71c6f95e07ec3c515cd1a33cc12b519259bef91c5d50717`, `untraced` 0, `missing_receipts` 0.
- A `fee` row with `fee_wei` `2532451974409253`, `fee_symbol` null, and in `fee_detail`: `gas_used` 209327, `effective_gas_price` 12098066539, `base_fee_per_gas` 200000000000, `priority_wei` `-39332948025590747`, `burnt_wei` null, `l1_fee_wei` `0`, `tx_type` 123, `fee_currency` `0x0e2a3e05bc9a16f5292a6170456a710cb89c6f72`. Then `fee_token` `0x48065fbbe25f71c9282ddf5e1cd6d6a887483d5e`, `fee_token_symbol` `USD₮`, `fee_token_amount_base_units` `2532`, `fee_token_amount` `0.002532`.
- A `fee_charge` row (`out`) and a `fee_refund` row (`in`) of USD₮, each with counterparty `0x000000000000000000000000000000000ce106a5`, whose difference is 2532 base units, and the transaction's other USD₮ rows.

The negative `priority_wei` is expected: the effective gas price of a fee paid through an adapter is in the fee currency's units, below the block's base fee in CELO. `evm-report.py` reports the same value.

Compare every field of those rows with the RPC rows for the same transaction:

```
grep 0x10045b30022fd554989e993ddea8745d06bc8992889fe191709a96fee26ca473 out/cmp_celo_0x6024f0a6147d42cf6fd97df408196a88ba2d1e61.jsonl
```

The `wallet` and `spam_suspect` fields are stream only, and `discovered_by`, `source`, `balance_verified`, and `symbol_flags` differ by design, as in the compare. Every other field must match.

### Check 3: short range (passed)

Run the RPC report first over a short window around the same transaction, then stream exactly the blocks it names:

```
export QN_EVM_URL=<your Quicknode Celo endpoint URL>
W=0x6024f0a6147d42cf6fd97df408196a88ba2d1e61
TOKENS=0xceba9300f2b948710d2653dd7b07f33a8b32118c,0x48065fbbe25f71c9282ddf5e1cd6d6a887483d5e
python evm/evm-report.py --address $W --start 2026-11-18T20:38:00Z --end 2026-11-18T20:48:00Z > out/cmp_celo_$W.jsonl 2> out/cmp_celo_$W.log
python evm/evm-report.py --supply-tokens $TOKENS --start 2026-11-18T20:38:00Z --end 2026-11-18T20:48:00Z > out/cmp_celo_supply.jsonl 2> out/cmp_celo_supply.log
head -1 out/cmp_celo_supply.log
```

The last command prints the window's blocks (`blocks X..Y`). Check that it names `celo (chain id 42220)`: with another chain's endpoint still in `QN_EVM_URL`, the run reads that chain instead. Run the stream with `WALLETS` set to the test wallet and Start and End set to X and Y, into an empty table, and wait until the dashboard shows it finished at Y. Then:

```
psql "$PG" -At -c "SELECT data FROM public.celo_stream ORDER BY (data->>'from_block_number')::bigint" > out/cmp_celo_stream.jsonl
python evm/compare-evm.py --stream out/cmp_celo_stream.jsonl --supply out/cmp_celo_supply.jsonl \
  --wallet $W out/cmp_celo_$W.jsonl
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

The window is blocks 83133522..83134121 (600 blocks). The stream held each of them once, with no other block:

```
# window: the RPC files cover blocks 83133522..83134121 (600); the stream holds 83133522..83134121, 0 blocks outside the window, 0 of the window's blocks missing, 0 delivered more than once -> READY
# stream: blocks 83133522..83134121 (600 of 600), 0 missing, 0 parent-hash breaks, 0 blocks with an incomplete payload
# transfer: 3 stream rows, 3 RPC rows -> 3 matched, 0 fields differ, 0 stream only, 0 RPC only
# fee: 1 stream rows, 1 RPC rows -> 1 matched, 0 fields differ, 0 stream only, 0 RPC only
# supply: 2 stream rows, 2 RPC rows -> 2 matched, 0 fields differ, 0 stream only, 0 RPC only
# admin: 0 stream rows, 0 RPC rows -> 0 matched, 0 fields differ, 0 stream only, 0 RPC only
# result: MATCH
```

The one fee row is Check 2's transaction, paid in USD₮ through its adapter, and two of the transfer rows are its `fee_charge` and `fee_refund`.
