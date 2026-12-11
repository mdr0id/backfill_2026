# Kaia wallet and token report

Kaia is EVM-compatible, so it uses the same RPC scripts as Ethereum, in `evm/`. They read the chain from the endpoint's chain ID (8217) and apply what differs on Kaia. This folder holds the Kaia Streams filter and its tests.

| File | Approach |
|---|---|
| `../evm/evm-report.py` | Quicknode RPC. Wallet report (`--address`) and token supply report (`--supply-tokens`), without scanning the chain, including who paid each fee under fee delegation. Tested on Kaia: see sections 6 and 7 of the EVM README. |
| `../evm/evm-admin-state.py` | Quicknode RPC. Follows each token's owner, proxy slots, paused flag, and holder flags over the window. |
| `kaia-stream-filter.js` | Quicknode Streams filter on the Block with Receipts + debug_trace dataset. Writes the same transfer, fee, supply, and admin rows as `evm-report.py`, except who paid a delegated fee (see Fee delegation). Built December 10, 2026; passed both Checks below on December 11, 2026. |
| `../evm/compare-evm.py` | Compares the stream's rows with `evm-report.py`'s, block by block and row by row, after checking that the stream holds exactly the RPC runs' blocks. |

## Run (RPC)

From the repository root, with your Quicknode Kaia endpoint:

```
export QN_EVM_URL=<your Quicknode Kaia endpoint URL>
python evm/evm-report.py --address 0x... [--start ISO] [--end ISO] > kaia_wallet.jsonl 2> kaia_wallet.log
python evm/evm-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO] > kaia_supply.jsonl 2> kaia_supply.log
python evm/evm-admin-state.py --tokens 0x...,0x... [--holders 0x...] [--start ISO] [--end ISO] > kaia_admin_state.jsonl
```

`--start` defaults to 2026-01-01T00:00:00Z. The first line of stderr names the window's first and last block and their hashes; the first block of a 2026 run is the block to start a 2026 stream at.

## What is specific to Kaia

- **Fee delegation.** A Kaia transaction can name a fee payer, which pays all of its fee or the share its fee ratio sets, the sender paying the rest. The eth namespace returns Kaia's own transaction types as legacy transactions without their fee payer, so `evm-report.py` also reads each block it examines with `kaia_getBlockByNumber`. Its fee rows carry `fee_payer`, `fee_payer_ratio`, `fee_payer_wei`, and `sender_fee_wei`, and `payer` is the fee payer where it paid all of the fee.
- **WKLAY** (`0x19aac5f612f524b754ca7e7c41cbfa2e981a4432`, the wrapped native coin, which kept its Klaytn name) uses WETH9's `Deposit` and `Withdrawal`, which count as mints and burns.
- **Fees.** `burnt_wei` is null, as on every chain but Ethereum.
- **Tether's symbol is USD₮**, with the Tugrik sign, as the contract's `symbol()` returns it.

## Streams with a filter: kaia-stream-filter.js

The filter is `evm/evm-stream-filter.js` with Kaia's settings at the top. Below the line marked `shared with the other EVM filters from here on`, the code is the same in all four EVM filters, except that only the Ethereum filter computes `burnt_wei`.

At the top of the file:
- **`WALLETS`**: the wallets to report on, lowercase. It ships empty.
- **`TOKENS`**: the tokens whose mints, burns, and admin events to report. It ships with USD₮ and WKLAY. WKLAY's `zeroIsHolder` (a `Transfer` to the zero address is kept as that address's balance, as WETH9 does) follows its WETH9 code. Check 2's WKLAY `Deposit` and `Withdrawal` rows matched, but no WKLAY `Transfer` to the zero address happened in its window, so that setting is not yet confirmed against `evm-report.py`.

To set up the stream, follow section 2 of the EVM README: select **Kaia Mainnet** and the **Block with Receipts + debug_trace** dataset, paste this filter in place of the Ethereum one, and create the Postgres table with your own name, for example `kaia_stream`.

### Fee delegation: what the stream cannot show

The Kaia payload is built in the eth form, like the eth namespace, so it carries no fee payer (Check 1). In the stream:
- every fee row has the right fee for its transaction, so the fee per transaction hash is complete
- `payer` is always the sender, and `fee_payer`, `fee_payer_ratio`, `fee_payer_wei`, and `sender_fee_wei` are null
- a wallet that pays other senders' fees gets no fee row for them, since it is not in their transaction, receipt, logs, or trace

So the stream alone cannot say who paid a delegated fee. For a wallet that uses fee delegation, or pays others' fees, take its fee rows from `evm-report.py`, which reads the fee payer from `kaia_getBlockByNumber`.

## Checks

A stream is ready to use once it passes both. As of December 11, 2026:

| Check | What it shows | Status |
|---|---|---|
| 1. Payload | The dataset holds what the filter reads | Passed, with the fee payer missing (see above) |
| 2. Short range | A stream over about 10 minutes of blocks matches `evm-report.py` row for row | Passed: 599 blocks, every row matched, for a wallet without fee delegation |

No admin event happened in Check 2's window, so the filter's admin rows have not yet been compared with `evm-report.py` on Kaia.

### Check 1: payload (passed, fee payer missing)

The raw Streams payload of block 234728363, fetched with **Fetch payload** in the dashboard, has the same keys as Ethereum's (`block`, `receipts`, `trace`), with a receipt and a callTracer trace for the block's transaction. That transaction, `0x18982a9d5107fc94022fac922ba852a26680671d6582fe61b2906dff4b39a4d4`, is fee-delegated: `evm-report.py` found its fee payer through `kaia_getBlockByNumber`. In the payload it is `"type":"0x0"`, and neither it nor its receipt has a `feePayer` or `feeRatio` field.

### Check 2: short range (passed)

Use a wallet that does not use fee delegation, so that a passing compare checks everything else, and the tokens in `TOKENS`. Run the RPC report first over a short window, then stream exactly the blocks it names. The wallet below sent two transactions in this window, both without a fee payer:

```
export QN_EVM_URL=<your Quicknode Kaia endpoint URL>
W=0x9a4acfb84a314e896d97389d55a223b1fb9e7357
TOKENS=0xd077a400968890eacc75cdc901f0356c943e4fdb,0x19aac5f612f524b754ca7e7c41cbfa2e981a4432
python evm/evm-report.py --address $W --start 2026-12-10T20:17:00Z --end 2026-12-10T20:27:00Z > out/cmp_kaia_$W.jsonl 2> out/cmp_kaia_$W.log
python evm/evm-report.py --supply-tokens $TOKENS --start 2026-12-10T20:17:00Z --end 2026-12-10T20:27:00Z > out/cmp_kaia_supply.jsonl 2> out/cmp_kaia_supply.log
head -1 out/cmp_kaia_supply.log
```

The wallet run's `# fee delegation:` line must show 0 and 0 for the compare to be clean. The last command prints the window's blocks (`blocks X..Y`). Check that it names `kaia (chain id 8217)`: with another chain's endpoint still in `QN_EVM_URL`, the run reads that chain instead. Run the stream with `WALLETS` set to the wallet and Start and End set to X and Y, into an empty table, and wait until the dashboard shows it finished at Y. Then:

```
psql "$PG" -At -c "SELECT data FROM public.kaia_stream ORDER BY (data->>'from_block_number')::bigint" > out/cmp_kaia_stream.jsonl
python evm/compare-evm.py --stream out/cmp_kaia_stream.jsonl --supply out/cmp_kaia_supply.jsonl \
  --wallet $W out/cmp_kaia_$W.jsonl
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

The window is blocks 234728078..234728676 (599 blocks), and the wallet run's `# fee delegation:` line showed 0 and 0. The stream was started one block early, at 234728077, and its table also held 32 rows another stream (on Ethereum) had written to it; those 33 rows were deleted before the compare, which left each of the window's blocks once:

```
# window: the RPC files cover blocks 234728078..234728676 (599); the stream holds 234728078..234728676, 0 blocks outside the window, 0 of the window's blocks missing, 0 delivered more than once -> READY
# stream: blocks 234728078..234728676 (599 of 599), 0 missing, 0 parent-hash breaks, 0 blocks with an incomplete payload
# transfer: 3 stream rows, 3 RPC rows -> 3 matched, 0 fields differ, 0 stream only, 0 RPC only
# fee: 2 stream rows, 2 RPC rows -> 2 matched, 0 fields differ, 0 stream only, 0 RPC only
# supply: 4 stream rows, 4 RPC rows -> 4 matched, 0 fields differ, 0 stream only, 0 RPC only
# admin: 0 stream rows, 0 RPC rows -> 0 matched, 0 fields differ, 0 stream only, 0 RPC only
# result: MATCH
```

The supply rows are one WKLAY `Deposit` (the wallet's own 1,000 WKLAY) and three WKLAY `Withdrawal`s.
