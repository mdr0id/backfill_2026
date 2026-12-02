# Ethereum wallet and token report

The report has two parts:
- **Wallet report:** for each wallet and time window, every asset movement in or out of the wallet, its fees, and admin events about it.
- **Token supply report:** for each listed token, every mint, burn, and admin event of the token.

It can be built three ways that produce the same row format:

| File | Approach |
|---|---|
| `evm-report.py` | Quicknode RPC. Finds one wallet's or token's activity without scanning the chain. |
| `evm-stream-filter.js` | Quicknode Streams filter. Reads every block once and keeps the rows for the listed wallets and tokens. |
| `evm-sql-explorer.sql` | Quicknode SQL Explorer queries over indexed Ethereum tables. |
| `compare-evm.py` | Compares the stream's rows with `evm-report.py`'s rows, block by block and row by row. |

Every row carries its block hash. Token rows also carry the log index, and native ETH rows the trace address, so each row points at one exact onchain location. Amounts in base units (wei, token units) are strings, since they often exceed 2^53. Section 4 covers the checks that need onchain state, which Streams and SQL Explorer do not read.

## Rows

| `record` | One row per | RPC | Streams | SQL Explorer |
|---|---|---|---|---|
| `transfer` | Asset movement in or out of a wallet. `kind` is `transfer`, `mint`, `burn`, `sent_to_zero`, or `withdrawal` (beacon chain); `via` is `call`, `internal_call`, `log`, or `beacon_withdrawal` | Yes | Yes | Yes, except withdrawals |
| `fee` | Transaction and wallet that sent it or moved something in it: total fee, gas, effective price, base fee, burnt, priority, and blob parts | Yes | Yes | Yes |
| `supply` | Mint, burn, or `sent_to_zero` of a listed token, with the account minted to or burnt from | Yes | Yes | Yes |
| `admin` | Ownership, proxy admin, upgrade, pause, blacklist, or freeze event: the action, the address it applies to (`subject`), and the previous owner or admin | Yes | Yes | Yes |
| `status` | At the window's last block: whether each token is paused, whether the wallet is blacklisted or frozen, and (supply report) the token's `owner()` | Yes | No (needs state) | No (needs state) |
| `unexplained` | Block whose native balance change no row accounts for | Yes | No | No |

## 1. RPC: evm-report.py

### Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode Ethereum endpoint with:
  - **archive data:** balances, nonces, and contract state are read at past blocks
  - **the debug API:** `debug_traceTransaction` and `debug_traceBlockByNumber` with `callTracer`, for ETH moved in internal calls

### Run

```
export QN_EVM_URL=https://<name>.quiknode.pro/<token>/
python evm-report.py --address 0x... [--start ISO] [--end ISO] > wallet.jsonl
python evm-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO] > supply.jsonl
```

- `--start` defaults to `2026-01-01T00:00:00Z`.
- Without `--end`, the window runs to the latest finalized block.
- With `--end`, the window stops at the last block before the first block at or after that time. To include block N, set `--end` to one second after block N's timestamp.
- `--log-chunk` sets the blocks per `eth_getLogs` request (default 10,000). The script halves a range the endpoint refuses.
- `--workers` sets the number of concurrent requests (default 8).

The script also runs on Avalanche C-Chain, Celo, and Kaia endpoints; the chain is detected with `eth_chainId`. The burnt part of a fee is only computed on Ethereum, where the base fee (EIP-1559) and the blob fee (EIP-4844) are burnt.

### How the wallet report finds activity without scanning the chain

1. **Sent transactions.** A wallet's nonce only rises, so a binary search on `eth_getTransactionCount` over the window finds every block in which the wallet sent a transaction.
2. **ETH received.** Between its own sends, a plain wallet's ETH balance only rises, so a binary search on `eth_getBalance` finds every block in which it received ETH.
3. **Tokens.** `eth_getLogs` topic filters find every log that names the wallet as sender or recipient:
   - ERC-20 and ERC-721 `Transfer`
   - ERC-1155 `TransferSingle` and `TransferBatch`
   - WETH `Deposit` and `Withdrawal`
   - USDT `DestroyedBlackFunds`, which empties a blacklisted wallet without a `Transfer` event

   Mints and burns are transfers from or to the zero address.
4. **Contract and EIP-7702 wallets.** These move value in calls other people make, so every transaction in which the wallet's own code emitted an event is included.
5. **Internal ETH.** ETH that contracts send the wallet (swaps, refunds, unwraps) moves in internal calls that emit no log.
   - The script traces the wallet's contract calls with `debug_traceTransaction`.
   - It then reconciles the ETH balance block by block. Where a block's transactions fall short, it traces the whole block with `debug_traceBlockByNumber`.
   - A remaining gap becomes an `unexplained` row.
6. **Admin events.** These cover:
   - the wallet being blacklisted or frozen by a token issuer
   - ownership of a contract moving to or from the wallet
   - pause events of the tokens the wallet moved

### How the supply report works

For each token given, the supply report collects:
- every log that mints or burns it:
  - `Transfer` from or to the zero address
  - ERC-1155 mints and burns
  - USDT `Issue`, `Redeem`, and `DestroyedBlackFunds`
  - WETH `Deposit` and `Withdrawal`
- every admin event the contract emitted

It then checks minted minus burnt against the change in `totalSupply()`.

### What the run prints to stderr

- The chain, the block range, and the first and last block hashes
- **Per asset:** the wallet's balance change over the window against the rows found (`OK` or `MISMATCH by n`)
- The nonce change against the sent transactions found
- Mint and burn totals
- **Per token (supply report):** minted minus burnt against the `totalSupply()` change

### Known limits

- **Rebasing tokens** (stETH, aTokens) change balances without `Transfer` events. They show as reconciliation mismatches.
- **USDT `Issue` and `Redeem`** move only the USDT owner's balance and do not name it. The supply report reads `owner()` at that block.
- **Without the debug API,** internal ETH shows up as `unexplained` rows.
- **Ownership events.** A contract that logs `OwnershipTransferred` without indexing its arguments (USDC's own) is only caught by the supply report.

## 2. Streams with a filter: evm-stream-filter.js

### Before you start

1. **Wallets and tokens.**
   - List the wallets in `WALLETS` at the top of `evm-stream-filter.js`, in lowercase. It ships empty.
   - `TOKENS` lists the tokens for the supply and admin rows. It ships with USDC, USDT, WETH, and PYUSD, each with:
     - symbol and decimals
     - `zeroIsHolder` (see `sent_to_zero` below)
     - `wrapped`
2. **First block of the window.** The first Ethereum block of 2026 is **24136053**. Its timestamp is 2026-01-01 00:00:11 UTC; block 24136052 is at 2025-12-31 23:59:59 UTC.
3. **Postgres table.** Streams writes to a table that must already exist. The PostgreSQL destination docs give this layout; check the [PostgreSQL destination page](https://www.quicknode.com/docs/streams/destinations/postgresql) for the current version:

   ```sql
   CREATE TABLE public.evm_stream (
       block_number bigint,
       network character varying,
       stream_id uuid NOT NULL,
       data jsonb NOT NULL,
       CONSTRAINT evm_stream_pkey PRIMARY KEY (block_number, network)
   );
   ```

   Each filter output lands as one row, with the output in `data`.

### Setting up the stream in the Quicknode dashboard

1. Open **Streams** in the Quicknode dashboard and click **+ New Stream**.
2. Name the stream and select **Ethereum Mainnet**.
3. On the same step, configure the stream:
   - **Start:** block **24136053**.
   - **End:** leave it open to backfill 2026 and then keep following the chain, or set a block number to stop there.
   - **Batch size:** blocks per delivery.
   - **Reorg handling:** either set a latest block delay, so the stream stays a few blocks behind the newest one, or turn on Restream on reorg (paid plans). With Restream on reorg, Streams delivers the corrected blocks again after a reorg; `compare-evm.py` then reports the block as holding two hashes until the old row is removed.

   Click **Next**.
4. Select the **Block with Receipts + debug_trace** dataset. The dataset list may show it as **Block + Receipts + debug**. Each block arrives with its transactions, receipts, and `callTracer` traces. Click **Fetch payload** to preview a block.
5. Click **Customize your payload** to open the filter editor. Choose JavaScript, replace the code with the contents of `evm-stream-filter.js`, and click **Run test**.
   - Every block returns a `blocks` entry, with rows only where a listed wallet or token appears.
   - If `untraced` is above 0 in the test output, traces did not arrive in the payload. `payload_keys` then shows what the payload held instead.

   Save the filter.
6. Select **PostgreSQL** as the destination and fill in **Host**, **Port**, **Database**, **Schema**, **Username**, **Password**, **Table** (`evm_stream`), and **Use SSL**. Click **Check Connection**.
7. Click **Create a Stream**. The Streams dashboard shows deliveries and logs, and lets you pause the stream or change its settings.

Streams bills API credits per block processed, whatever the filter returns. The [API Credits Calculator](https://www.quicknode.com/docs/streams/billing) estimates the cost of a backfill from block 24136053.

### What it writes, per block

- **A block entry for every block, rows or not:**
  - number, hash, parent hash, and timestamp
  - the number of transactions, receipts, and traces
  - `untraced` and `missing_receipts`

  This makes completeness checkable from the table alone.
- **`transfer` rows:**
  - ETH from every `callTracer` frame that moves value to or from a wallet. Reverted frames and the frames under them are skipped.
  - token movements from logs
  - beacon chain withdrawals
- **`fee` rows** for each wallet that sent the transaction or moved something in it.
- **`supply` rows** for every mint, burn, and `sent_to_zero` of a `TOKENS` token.
- **`admin` rows:**
  - every admin event a `TOKENS` contract emits
  - every admin event from any contract whose subject or previous owner is a wallet

### Why Streams for this

- **One pass for every wallet and token.** Each block is read once for all of them. The RPC script runs nonce and balance searches, log queries, and traces per wallet, so its request count grows with the number of wallets and the length of the window.
- **Internal ETH from every trace.** The stream sees the trace of every transaction in every block, including transfers into contract and EIP-7702 wallets. It does not depend on the balance-search assumption, and it needs no debug API calls from your side.
- **Completeness you can check.** `compare-evm.py` confirms:
  - every block number in the range is present
  - each block's parent hash is the previous block's hash
  - each block's payload had a receipt and a trace for every transaction
- **Live and historical from one filter.** The same filter backfills the window and then keeps up with new blocks.

### How stream rows differ from RPC rows

- **`sent_to_zero`.** USDT and WETH credit the zero address on a `Transfer` to it instead of burning. The filter marks every such `Transfer` from a non-zero sender as `sent_to_zero`, using the per-token `zeroIsHolder` flag. `evm-report.py` decides it from the zero address's balance.
- **`symbol` and `amount`** are filled only for `TOKENS`. For other tokens they are null.
- **`account`** is null on USDT `Issue` and `Redeem`. The RPC side reads it from `owner()`.
- **Pauses of other tokens.** Pause events of tokens outside `TOKENS` that a wallet moved come from the RPC script only, since which tokens those are is only known over the whole window.
- **`spam_suspect`** (stream only) is true where the token contract names itself as the sender of its own `Transfer`.
  - Fake airdrop tokens do this when they emit `Transfer` events without moving balances. In testing, a token named HYPER emitted `Transfer` events to a test wallet without changing its balance.
  - A token paying out of its own balance sets the flag too, so rows are flagged, not dropped. `balance_verified` (section 4) is what confirms them.
- **`status` rows, `balance_verified`, `symbol_flags`, and `unexplained` rows** need state and are RPC only (section 4).
- **Payload key.** The payload holds the block's traces under `trace`. The filter also accepts `traces`.

### Comparing the stream with the RPC script

```
psql "$PG" -At -c "SELECT data FROM public.evm_stream ORDER BY (data->>'from_block_number')::bigint" > evm_stream.jsonl
python compare-evm.py --stream evm_stream.jsonl --supply supply.jsonl \
    --wallet 0x... wallet1.jsonl --wallet 0x... wallet2.jsonl
```

Replace the table name with your own. Run `evm-report.py` over exactly the stream's blocks: `compare-evm.py` flags any RPC row outside the stream's range.

It reports, for each record type:
- matched rows
- rows whose fields differ
- stream-only rows
- RPC-only rows

It exits 1 when anything differs.

## 3. SQL Explorer: evm-sql-explorer.sql

Quicknode SQL Explorer's `evm-mainnet` cluster holds indexed Ethereum data, so the same rows come from SQL with no stream or destination to run. Use it for history, ad hoc ranges, and backfills; use Streams for continuous delivery.

| Table | Used for |
|---|---|
| `evm_native_transfers` | ETH moved in top-level and internal calls, with `trace_address` |
| `evm_transfer_candidates` | Token transfer logs and WETH `Deposit`/`Withdrawal` |
| `evm_logs` | USDT `Issue`, `Redeem`, and `DestroyedBlackFunds`; admin events |
| `evm_transactions` | Gas used, effective gas price, blob gas |
| `evm_blocks` | Base fee, block and parent hashes |

The file has five queries:
- block coverage
- transfers
- fees
- supply
- admin

Each starts with its own parameters: `wallets` (lowercase hex without `0x`; replace the placeholder), `tokens`, and `first_block` and `last_block`, both inclusive. For the 2026 window, `first_block` is 24136053. They were checked against `evm-report.py` and the stream over the same blocks.

### Limits

- **Row cap.** SQL Explorer returns at most 10,000 rows per query. Page with `LIMIT 10000 OFFSET n`, or split the block range.
- **Not covered:** beacon chain withdrawals to a wallet.
- **Not exercised yet,** because nothing of the kind happened in the test ranges:
  - `sent_to_zero`
  - USDT `Issue`, `Redeem`, and `DestroyedBlackFunds`
  - admin events whose subject is a wallet
- **Fields not yet carried:**
  - `timestamp_utc`, `success`, `sender`, `to`, and `method_id`
  - transfer `symbol` and scaled amounts
  - admin `tx_from`
- **`trace_address`** is `[]` on token rows, where the stream has null.
- **`sent_to_zero`** is decided per token (USDT and WETH), as in the stream.
- **Freshness.** Data trailed the chain tip by about 21 seconds when tested.

## 4. State checks

Streams and SQL Explorer record what each block's transactions, logs, and traces say happened. They do not read contract state. Several parts of the report need state, and they matter for an audit trail: a token can emit `Transfer` events that move no balance, and a paused token or a blacklisted wallet cannot move what the rows show it holding. Don't treat these as optional.

| Check | What it answers | Read | RPC script | Streams / SQL |
|---|---|---|---|---|
| `balance_verified` on transfer rows | Does the wallet's balance change over the window equal the rows found for that asset? | `eth_getBalance`; `balanceOf(wallet)` (ERC-1155: `balanceOf(wallet, id)`) at the block before the window and at its last block | Yes | No |
| `symbol`, `amount`, `symbol_flags` | Token symbol, scaled amount, and whether the symbol imitates another token's (non-ASCII characters, a well-known symbol on a different contract) | `symbol()`, `decimals()` | Yes | Listed tokens only, no `symbol_flags` |
| `status` rows, wallet report | At the window's end: is the token paused, and has the issuer blacklisted or frozen the wallet? | `paused()`; `isBlacklisted` (USDC), `isBlackListed` (USDT), or `isFrozen` (Paxos tokens such as PYUSD) | Yes | No |
| `status` rows, supply report | At the window's end: is the token paused, and who is its `owner()`? | `paused()`, `owner()` | Yes | No |
| Supply reconciliation | Do mints minus burns equal the `totalSupply()` change? | `totalSupply()` at both ends | Yes | No |
| `account` on USDT `Issue` and `Redeem` | Who the USDT was issued to or redeemed from | `owner()` at that block | Yes | Null |
| `sent_to_zero` | Did a `Transfer` to the zero address burn the tokens or credit that address? | `balanceOf(0x0)` before and after | Yes | Decided per token |
| `unexplained` rows | Is any ETH balance change left unaccounted for? | `eth_getBalance` per block | Yes | No |

With Streams or SQL Explorer, add the reads either way:

1. **A short RPC step at report time.** Read the values above at the block before the window and at its last block:
   - for each wallet and asset in its rows: 2 balance reads, plus symbol and decimals once per token
   - for each token: `paused()`, `owner()`, `totalSupply()` twice, and the issuer's flag per wallet

   **This is far less RPC work than the RPC-only approach.** These reads are a fixed number per wallet, asset, and token, whatever the window's length or the wallets' activity. `evm-report.py` instead searches the whole window for each wallet:
   - nonce and balance binary searches
   - `eth_getLogs` over every 10,000-block chunk
   - traces of the wallet's transactions

   So its request count grows with the window and the activity, while Streams carries the block data and the RPC step only confirms state at the two ends.

   This needs an archive endpoint, since it reads at past blocks. `evm-report.py` makes these reads today as part of a full run but has no state-only mode yet, so this step would be new code. It is a small amount, built from the script's existing read functions.
2. **A Quicknode Function as the stream's destination** that makes the reads as blocks arrive, for state at each block rather than only at the window's ends.
