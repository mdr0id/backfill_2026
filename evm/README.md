# EVM wallet and token report

The report has three parts:
- **Wallet report:** for each wallet and time window, every asset movement in or out of the wallet, its fees, and admin events about it.
- **Token supply report:** for each listed token, every mint, burn, and admin event of the token.
- **Admin state report:** for each listed token, every change in the window of its owner, proxy admin and implementation, paused flag, and the blacklist and freeze flags of listed holders, read from contract state, whether or not the contract logged an event.

The RPC scripts run on Ethereum, Avalanche C-Chain, Celo, and Kaia. Section 6 covers what differs on the last three, and section 7 the test results there. The Streams filter in this folder is for Ethereum. Avalanche C-Chain, Celo, and Kaia each have their own filter in their own folder (`../avalanche/`, `../celo/`, `../kaia/`), with the same code below the chain's settings, and a README with the chain's stream checks. The SQL Explorer queries are for Ethereum only.

It can be built three ways that produce the same row format:

| File | Approach |
|---|---|
| `evm-report.py` | Quicknode RPC. Finds one wallet's or token's activity without scanning the chain. |
| `evm-admin-state.py` | Quicknode RPC. Follows each token's admin state over the window and finds the blocks where it changed. |
| `evm-stream-filter.js` | Quicknode Streams filter for Ethereum. Reads every block once and keeps the rows for the listed wallets and tokens. |
| `../avalanche/avalanche-stream-filter.js`, `../celo/celo-stream-filter.js`, `../kaia/kaia-stream-filter.js` | The same filter for Avalanche C-Chain, Celo, and Kaia, with each chain's native coin, tokens, and fee rules. |
| `evm-sql-explorer.sql` | Quicknode SQL Explorer queries over indexed Ethereum tables. |
| `compare-evm.py` | Compares a stream's rows with `evm-report.py`'s rows, block by block and row by row, on any of the four chains, after checking that the stream holds exactly the RPC runs' blocks. |

Every row carries its block hash. Token rows also carry the log index, and native ETH rows the trace address, so each row points at one exact onchain location. Amounts in base units (wei, token units) are strings, since they often exceed 2^53. Section 4 covers the checks that need onchain state, which Streams and SQL Explorer do not read. Section 5 covers `evm-admin-state.py`, which is RPC only for now.

## Rows

| `record` | One row per | RPC | Streams | SQL Explorer |
|---|---|---|---|---|
| `transfer` | Asset movement in or out of a wallet. `kind` is `transfer`, `mint`, `burn`, `sent_to_zero`, `withdrawal` (beacon chain), or `fee_charge` and `fee_refund` (Celo, section 6); `via` is `call`, `internal_call`, `log`, or `beacon_withdrawal` | Yes | Yes | Yes, except withdrawals |
| `fee` | Transaction and wallet that sent it, moved something in it, or paid its fee: total fee, gas, effective price, base fee, burnt, priority, blob, and L1 parts; `fee_token` and `fee_token_amount`: what the fee was paid in and how much; and on Kaia `fee_payer`, `fee_payer_ratio`, `fee_payer_wei`, and `sender_fee_wei`: how a fee payer and the sender split it (section 6) | Yes | Yes, with `fee_token`. On Kaia the fee payer fields are null and `payer` is the sender, since the payload does not carry the fee payer (section 6) | Yes, without `fee_token` or the fee payer fields |
| `supply` | Mint, burn, or `sent_to_zero` of a listed token, with the account minted to or burnt from | Yes | Yes | Yes |
| `admin` | Ownership, proxy admin, upgrade, pause, blacklist, block, or freeze event: the action, the address it applies to (`subject`), and the previous owner or admin | Yes | Yes | Yes |
| `status` | At the window's last block: whether each token is paused, whether the wallet is blacklisted, blocked, or frozen, and (supply report) the token's `owner()` | Yes | No (needs state) | No (needs state) |
| `unexplained` | Block whose native balance change no row accounts for | Yes | No | No |
| `admin_state`, `admin_state_change` | A token's owner, proxy slot, paused flag, or holder flag at both ends of the window, and each block where it changed (section 5) | Yes (`evm-admin-state.py`) | No (needs state) | No (needs state) |

## 1. RPC: evm-report.py

### Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode endpoint for the chain with:
  - **archive data:** balances, nonces, and contract state are read at past blocks
  - **the debug API:** `debug_traceTransaction` and `debug_traceBlockByNumber` with `callTracer`, for native value moved in internal calls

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

The same script runs on Avalanche C-Chain, Celo, and Kaia endpoints; the chain is detected with `eth_chainId`. On Avalanche the endpoint URL ends in `/ext/bc/C/rpc`. The burnt part of a fee is only computed on Ethereum, where the base fee (EIP-1559) and the blob fee (EIP-4844) are burnt.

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
   - the wallet being blacklisted, blocked, or frozen by a token issuer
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

Tether's newer contracts (USD₮ on Avalanche, Celo, and Kaia) log `Issue` or `Redeem` together with a `Transfer` from or to the zero address for the same movement. Where a transaction holds both for the same amount, the movement is counted once, from the `Transfer`, which names the account. Ethereum USDT logs only `Issue` or `Redeem`, which are still counted.

It then checks minted minus burnt against the change in `totalSupply()`.

### What the run prints to stderr

- The chain, the block range, and the first and last block hashes
- **Per asset:** the wallet's balance change over the window against the rows found (`OK` or `MISMATCH by n`)
- The nonce change against the sent transactions found
- Mint and burn totals
- **On Kaia:** how many of the wallet's transactions a fee payer paid toward, and how many other senders' fees the wallet paid toward
- **Per token (supply report):** minted minus burnt against the `totalSupply()` change

### Known limits

- **Rebasing tokens** (stETH, aTokens, and on Celo the interest-bearing mCEUR) change balances without `Transfer` events. They show as reconciliation mismatches, and their rows as `balance_verified: false`.
- **USDT `Issue` and `Redeem`** move only the USDT owner's balance and do not name it. The supply report reads `owner()` at that block.
- **Without the debug API,** internal ETH shows up as `unexplained` rows.
- **Ownership events.** A contract that logs `OwnershipTransferred` without indexing its arguments (USDC's own) is only caught by the supply report. A contract that changes its owner without either event, for example through a `setOwnerAddress(address)` function, is caught only by `evm-admin-state.py` (section 5).
- **Spoofed token transfers.** Address-poisoning tokens log `Transfer` events that name a wallet as sender in transactions the wallet did not send. Their rows come out as transfers with `balance_verified: false`, since the token's balance does not confirm them, and with `symbol_flags` where the symbol copies a known token's.
- **Wallets whose balance also falls without a send.** Contract wallets, and on Kaia wallets that pay others' fees, can lose native coin in blocks where they sent nothing. A rise and an equal fall between two reads of the balance search hide each other; the native reconciliation shows it.

## 2. Streams with a filter: evm-stream-filter.js

The filter in this folder is set up for Ethereum Mainnet. For Avalanche C-Chain, Celo, and Kaia, use the filter in the chain's folder and follow the steps below with that chain and filter; each chain's README gives its first block of 2026, its token list, and the checks to run before using the stream (section 6).

### Before you start

1. **Wallets and tokens.**
   - List the wallets in `WALLETS` at the top of `evm-stream-filter.js`, in lowercase. It ships empty.
   - `TOKENS` lists the tokens for the supply and admin rows. It ships with USDC, USDT, WETH, and PYUSD, each with:
     - symbol and decimals
     - `zeroIsHolder` (see `sent_to_zero` below)
     - `wrapped`
2. **First block of the window.** The first Ethereum block of 2026 is **24136053**. Its timestamp is 2026-01-01 00:00:11 UTC; block 24136052 is at 2025-12-31 23:59:59 UTC.
3. **Postgres table.** Streams writes to a table that must already exist. This is the layout the Avalanche C-Chain, Celo, and Kaia streams wrote to in their December 11, 2026 compares, as the Aptos and BNB streams did before them; the table name `evm_stream` is an example, so use your own in the commands below:

   ```sql
   CREATE TABLE public.evm_stream (
       from_block_number bigint NOT NULL,
       to_block_number bigint NOT NULL,
       network character varying NOT NULL,
       stream_id uuid NOT NULL,
       data jsonb NOT NULL,
       CONSTRAINT evm_stream_pkey PRIMARY KEY (from_block_number, to_block_number, network)
   );
   ```

   Each delivery lands as one row, with the filter's output in `data`. Use one table per chain and stream, for example `avalanche_stream`, `celo_stream`, and `kaia_stream`: rows another stream writes to the same table make `compare-evm.py` stop with `NOT COMPARED`. Check the [PostgreSQL destination page](https://www.quicknode.com/docs/streams/destinations/postgresql) for the current layout before creating a table for a new stream.

### Setting up the stream in the Quicknode dashboard

1. Open **Streams** in the Quicknode dashboard and click **+ New Stream**.
2. Name the stream and select **Ethereum Mainnet** (or **Avalanche C-Chain Mainnet**, **Celo Mainnet**, or **Kaia Mainnet**).
3. On the same step, configure the stream:
   - **Start:** block **24136053** on Ethereum, or the chain's first block of 2026 from its README.
   - **End:** leave it open to backfill 2026 and then keep following the chain, or set a block number to stop there.
   - **Batch size:** blocks per delivery.
   - **Reorg handling:** either set a latest block delay, so the stream stays a few blocks behind the newest one, or turn on Restream on reorg (paid plans). With Restream on reorg, Streams delivers the corrected blocks again after a reorg; `compare-evm.py` then reports those blocks as delivered more than once until the old rows are removed.

   Click **Next**.
4. Select the **Block with Receipts + debug_trace** dataset. The dataset list may show it as **Block + Receipts + debug**. Each block arrives with its transactions, receipts, and `callTracer` traces. Click **Fetch payload** to preview a block.
5. Click **Customize your payload** to open the filter editor. Choose JavaScript, replace the code with the contents of the chain's filter, and click **Run test**.
   - Every block returns a `blocks` entry, with rows only where a listed wallet or token appears.
   - If `untraced` is above 0 in the test output, traces did not arrive in the payload. `payload_keys` then shows what the payload held instead.

   Save the filter.
6. Select **PostgreSQL** as the destination and fill in **Host**, **Port**, **Database**, **Schema**, **Username**, **Password**, **Table** (`evm_stream`, or the chain's table), and **Use SSL**. Click **Check Connection**.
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
- **`fee` rows** for each wallet that sent the transaction or moved something in it, with `fee_token` and `fee_token_amount` as `evm-report.py` writes them.
- **`supply` rows** for every mint, burn, and `sent_to_zero` of a `TOKENS` token.
- **`admin` rows:**
  - every admin event a `TOKENS` contract emits, including Tether's `BlockPlaced` and `BlockReleased`
  - every admin event from any contract whose subject or previous owner is a wallet

### Why Streams for this

- **One pass for every wallet and token.** Each block is read once for all of them. The RPC script runs nonce and balance searches, log queries, and traces per wallet, so its request count grows with the number of wallets and the length of the window.
- **Internal ETH from every trace.** The stream sees the trace of every transaction in every block, including transfers into contract and EIP-7702 wallets. It does not depend on the balance-search assumption, and it needs no debug API calls from your side.
- **Completeness you can check.** `compare-evm.py` confirms:
  - the stream holds every block of the RPC runs' window once, and no other block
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
- **`fee_token` on Celo.** `evm-report.py` asks a fee currency adapter for its token. A filter cannot make calls, so the Celo filter lists known adapters in `FEE_TOKENS` and otherwise takes the token from the charge `Transfer` in the same transaction. `fee_token_symbol` and `fee_token_amount` are filled only for tokens in `TOKENS`.
- **Fee payers on Kaia.** The Kaia payload carries no fee payer, so the stream's fee rows name the sender as `payer` and leave the fee payer fields null (section 6).
- **Payload key.** The payload holds the block's traces under `trace`. The filter also accepts `traces`.

The Ethereum filter gained the `fee_token` fields and Tether's `BlockPlaced` and `BlockReleased` on December 10, 2026, when the Avalanche, Celo, and Kaia filters were built from it. It was compared with `evm-report.py` before that change and has not been compared since; until it is, an Ethereum compare is the check that it still matches.

### Comparing the stream with the RPC script

Run `evm-report.py` first, keeping each run's stderr beside its output with the same name ending `.log`. Then run the stream over exactly the blocks named on the log's first line (`blocks X..Y`), export it, and compare:

```
python evm-report.py --address 0x... --start ISO --end ISO > wallet1.jsonl 2> wallet1.log
python evm-report.py --supply-tokens 0x...,0x... --start ISO --end ISO > supply.jsonl 2> supply.log
psql "$PG" -At -c "SELECT data FROM public.evm_stream ORDER BY (data->>'from_block_number')::bigint" > evm_stream.jsonl
python compare-evm.py --stream evm_stream.jsonl --supply supply.jsonl \
    --wallet 0x... wallet1.jsonl --wallet 0x... wallet2.jsonl
```

Replace the table name with your own. Before comparing any rows, `compare-evm.py` reads each RPC run's window from its log, and from its `status` rows, which sit at the window's last block, and checks:
- that every RPC file shows its first and last block and that all agree. Otherwise it prints an `# error:` naming the file, or the files and the blocks each shows: keep each run's log beside its output, and run all of them with the same `--start` and `--end`
- that the stream holds every block of that window once and no other block. Its `# window:` line ends in `READY` or `NOT READY`

| `# window:` shows | Cause | Fix |
|---|---|---|
| Blocks outside the window | The table still holds another stream's or test's rows | Clear the table and run the stream over the window again |
| Blocks missing | The stream has not finished | Wait for the dashboard to show the window's last block, then export again |
| Blocks delivered more than once | Deliveries overlapped, for example after a restart or a restream on reorg | Clear the table and run the stream over the window again |

Where either check fails, it stops with `# result: NOT COMPARED` and exits 1 before reading any row, so a mismatched table cannot read as missing blocks and rows on one side only. Where both pass, it reports, for each record type:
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
| `status` rows, wallet report | At the window's end: is the token paused, and has the issuer blacklisted, blocked, or frozen the wallet? | `paused()`; `isBlacklisted` (USDC), `isBlackListed` (USDT), `isFrozen` (Paxos tokens such as PYUSD), or `isBlocked` (Tether's newer contracts) | Yes | No |
| `status` rows, supply report | At the window's end: is the token paused, and who is its `owner()`? | `paused()`, `owner()` | Yes | No |
| Supply reconciliation | Do mints minus burns equal the `totalSupply()` change? | `totalSupply()` at both ends | Yes | No |
| `account` on USDT `Issue` and `Redeem` | Who the USDT was issued to or redeemed from | `owner()` at that block | Yes | Null |
| `sent_to_zero` | Did a `Transfer` to the zero address burn the tokens or credit that address? | `balanceOf(0x0)` before and after | Yes | Decided per token |
| `unexplained` rows | Is any ETH balance change left unaccounted for? | `eth_getBalance` per block | Yes | No |
| Admin state changes | Did the token's owner, proxy admin or implementation, paused flag, or a holder's blacklist, block, or freeze flag change inside the window, and in which block, logged or not? | `owner()`, `getOwner()`, EIP-1967 slots, `paused()`, holder flags, at both ends and halving where they differ | Yes (`evm-admin-state.py`) | No |

`symbol_flags` compares each token's symbol with `KNOWN_TOKENS`, a list per chain of well-known symbols and the one contract each belongs to, plus the native coin's symbol. A token on the list is never flagged. Tether's sign `₮` is read as `T`, so a copied `USD₮` compares as `USDT`.

With Streams or SQL Explorer, add the reads either way:

1. **A short RPC step at report time.** Read the values above at the block before the window and at its last block:
   - for each wallet and asset in its rows: 2 balance reads, plus symbol and decimals once per token
   - for each token: `paused()`, `owner()`, `totalSupply()` twice, and the issuer's flag per wallet

   **This is far less RPC work than the RPC-only approach.** These reads are a fixed number per wallet, asset, and token, whatever the window's length or the wallets' activity. `evm-report.py` instead searches the whole window for each wallet:
   - nonce and balance binary searches
   - `eth_getLogs` over every 10,000-block chunk
   - traces of the wallet's transactions

   So its request count grows with the window and the activity, while Streams carries the block data and the RPC step only confirms state at the two ends.

   This needs an archive endpoint, since it reads at past blocks. `evm-admin-state.py` is this step for admin state: it reads each value at both ends and searches only where they differ. For balances and supply, `evm-report.py` makes these reads today as part of a full run but has no state-only mode yet, so that part would be new code. It is a small amount, built from the script's existing read functions.
2. **A Quicknode Function as the stream's destination** that makes the reads as blocks arrive, for state at each block rather than only at the window's ends.

## 5. Admin state: evm-admin-state.py

An issuer can change a token's owner, pause it, or blacklist or freeze a holder through a function that logs no event, or logs one the reports do not know. A `setOwnerAddress(address)` call is an example. Contract state records the result either way, so this script reads it.

### Run

```
export QN_EVM_URL=https://<name>.quiknode.pro/<token>/
python evm-admin-state.py --tokens 0x...,0x... [--holders 0x...,0x...] [--start ISO] [--end ISO] > admin_state.jsonl
```

- `--tokens`: the token contracts to follow, comma-separated.
- `--holders`: addresses whose blacklist and freeze flags to follow, for example the wallets in the wallet report.
- `--start`, `--end`: as in `evm-report.py`.
- `--owner-getters`: extra owner functions with no arguments, for a contract that names its owner differently, for example `"ownerAddress()"`.
- `--holder-getters`: extra flag functions that take one address and return a bool, for example `"isBlocked(address)"`.
- `--signatures`: extra function signatures used to name the calls found, for example `"setOwnerAddress(address)"`, which is already included.
- `--samples`: extra evenly spaced reads per value (default 0), to catch a value that changes and changes back.
- `--workers`: concurrent requests (default 8).

Signature lists are separated by semicolons, since signatures contain commas. The endpoint needs archive data, and the debug API for the calls found in each change block.

### What it reads

For each token, at the block before the window and at its last block:

| Field | Read |
|---|---|
| `owner()` | `eth_call` of `owner()` |
| `getOwner()` | `eth_call` of `getOwner()` (BEP-20 style), and of each `--owner-getters` function |
| `eip1967_admin`, `eip1967_implementation` | `eth_getStorageAt` of the EIP-1967 admin and implementation slots |
| `paused()` | `eth_call` of `paused()` |
| Holder flags | `isBlacklisted(address)` (USDC style), `isBlackListed(address)` (USDT style), `isFrozen(address)` (Paxos style), `frozen(address)` (USD1 and FDUSD style), `isBlocked(address)` (Tether's newer contracts, such as USD₮ on Avalanche, Celo, and Kaia), and each `--holder-getters` function, for every `--holders` address |

A value the token does not expose (the call reverts or returns nothing, or the EIP-1967 slots are empty) is skipped, and stderr says `not present`. `getOwner()`, `frozen(address)`, and `isBlocked(address)` are read only where the endpoint supports `web3_sha3`.

Where a value differs between the two ends, the script halves the range until it finds each block where the value changed. It then traces that block (`debug_traceBlockByNumber` with `callTracer`) and lists every call into the token that was not reverted, leaving out routine calls such as `transfer`, `transferFrom`, and `approve`. Each call carries its transaction hash, call depth, caller, method ID, full input, and the function name where the signature is known. Function names come from `web3_sha3` on the endpoint; Tether's `addToBlockedList`, `removeFromBlockedList`, and `destroyBlockedFunds` are among the known ones. Without the debug API it lists only transactions sent directly to the token, and says so in `candidates_from`.

A call whose input contains the address the change is about has `names_subject` true and is listed first. For a holder flag, that address is the holder. For `owner()`, `getOwner()`, and the EIP-1967 slots, it is the new value. The zero address is never matched, since it would match any padding. In testing, the blacklisting call was the only one naming the holder even where the same block held mints and minter changes.

### Rows

| `record` | Fields |
|---|---|
| `admin_state` | `token`, `symbol`, `field`, `holder` (for holder flags), `block_start`, `block_end`, `value_start`, `value_end`, `changes` |
| `admin_state_change` | `token`, `symbol`, `field`, `holder`, `block_number`, `block_hash`, `timestamp_utc`, `before`, `after`, `kind`, `candidates` (each with `tx_hash`, `depth`, `from`, `method_id`, `method`, `names_subject`, `input`), `routine_calls` (the number left out), `candidates_from` (`trace` or `top_level_only`) |

`kind` says what the change is:

| `kind` | Meaning |
|---|---|
| `value_changed` | The value was readable on both sides and changed |
| `contract_created` | `before` is null because the contract had no code yet. The contract was deployed in this block, so this is not an admin action. The deployment itself is a `CREATE`, not a call, so the candidates show only calls made into the new contract in the same block |
| `getter_added` | `before` is null, but the contract existed: the function appeared, for example through a proxy upgrade |
| `getter_removed`, `contract_destroyed` | `after` is null: the function disappeared, or the contract's code did |

Stderr prints one line per change under its value: the block, the `kind`, the values before and after, and the first candidate's function name, marked `(names the subject)` where it does.

### Limits

- **Values that change back.** A value that changes and changes back between two reads of the search is not seen. `--samples` narrows the gaps.
- **One block, several calls.** The script finds the block, not the call. Where several non-routine calls into the token share a block, all are listed, with any that name the subject first. A call that makes the change through another contract's storage, without naming the subject in its own input, is not marked.
- **Only exposed state.** Owners held in storage with no getter, and proxies with non-EIP-1967 slots (USDC's proxy uses its own), need a getter passed with `--owner-getters`.
- **Events without a state change.** An issuer can log a blacklisting for an address that is already blacklisted. In testing, Circle did this on Avalanche and Celo. The wallet report lists each such event as an `admin` row; this script shows the one real change.

### Test results (December 3, 2026)

Run over 2026 to `2026-12-03T00:00:00Z` on Ethereum mainnet, with public addresses that issuers froze or blacklisted, as listed by public freeze trackers.

| Token | What changed | Found |
|---|---|---|
| USDT | `isBlackListed` of `0x2d3acf91…`, `0x05f26970…`, `0x5227f603…`, `0x28c6c062…` | Each `false -> true` once, with `addBlackList(address)` as the candidate. Times match the trackers: Dec 1 15:49, Nov 30 22:46, and Oct 29 21:01 and 22:06 UTC |
| USDC | `isBlacklisted` of `0xe155dd2b…`, `0x5227f603…`, `0x28c6c062…` | Each `false -> true` once, with `blacklist(address)`. `0xe155dd2b…` at block 26356750, the block the trackers give |
| USD1 | `frozen` of `0x5227f603…` and `0x28c6c062…` | Each `false -> true` once |
| USD1 | `eip1967_implementation` | One change on April 5, 2026, with `upgradeToAndCall(address,bytes)`: the upgrade to `StablecoinV2` |
| USDT, USDC, USD1 | `owner()` | No change in 2026 |
| Controls | USDT flag of a USDC-only freeze, and USDC flags of USDT-only freezes | Stayed `false` |

These runs were made before `kind`, `names_subject`, and `input` were added, so the rows did not yet carry them. `evm-report.py --supply-tokens` was run alongside: USDT on November 30 found 7 `DestroyedBlackFunds` burns totalling 2,493,272.708016 USDT, and USDC from 15:00 to 16:00 UTC on November 6 found 279 mints and 164 burns. Both reconciled with `totalSupply()` exactly. The USDT run was repeated on December 9 after the `Issue`/`Redeem` change in section 1 and gave the same rows, block hashes, and totals.

## 6. Avalanche C-Chain, Celo, and Kaia

`evm-report.py` and `evm-admin-state.py` run on all three; the chain is detected with `eth_chainId`. What differs:

| Chain | Chain ID | Native | Differences |
|---|---|---|---|
| Avalanche C-Chain | 43114 | AVAX | Endpoint URL ends in `/ext/bc/C/rpc`. WAVAX is treated as wrapped AVAX. AVAX imported from the X-Chain or P-Chain is not an ordinary C-Chain transaction, so such a balance change would come out as an `unexplained` row |
| Celo | 42220 | CELO | An Ethereum layer 2: `fee_wei` includes the L1 fee from the receipt. Fees can be paid in a token, and CELO is also an ERC-20 (below) |
| Kaia | 8217 | KAIA | Has a `finalized` block tag. A fee payer can pay another sender's fee (below). WKLAY is treated as wrapped KAIA, so its `Deposit` and `Withdrawal` are mints and burns, as for WETH |

**Tether's newer contracts.** USD₮ on Avalanche, Celo, and Kaia blocks holders with `addToBlockedList(address)`, logs `BlockPlaced` and `BlockReleased`, and exposes `isBlocked(address)`. The wallet report reads these as `admin` rows and `status` flags, and `evm-admin-state.py` follows `isBlocked` by default. Their `Issue` and `Redeem` are counted once (section 1).

**Celo fees paid in a token.** A Celo transaction can pay its fee in a token (a fee currency) instead of CELO. Celo takes the most the fee can be with a `Transfer` of the token from the payer to `0x000000000000000000000000000000000ce106a5` before the transaction runs, and returns the unused part with a `Transfer` back after it. For tokens with fewer than 18 decimals, such as USD₮, the fee currency is an adapter contract, and `fee_wei` is in the adapter's 18-decimal units. In the report:
- Those two transfers are `kind` `fee_charge` and `fee_refund`. They stay in the rows, so the token's balance still reconciles, but they are not payments.
- The fee row's `fee_token` is the token actually spent: the token behind the adapter (`getAdaptedToken()`), or the fee currency itself. `fee_token_amount_base_units` and `fee_token_amount` are the exact amount charged, `fee_charge` less `fee_refund`. Celo rounds the charge and the refund separately, so `fee_wei` scaled down can differ from it by up to one unit of the token.
- Where the wallet did not pay the fee, its rows hold neither transfer, so `fee_token_amount` is null.

For a fee paid in the native coin, on any chain, `fee_token` is `native` and `fee_token_amount` equals `fee`.

**Celo's CELO token.** CELO is also an ERC-20 at `0x471ece3750da237f93b8e339c536989b8978a438` (`NATIVE_TOKEN`). Moving CELO through its `transfer()` changes the native balance and logs a `Transfer`, but shows no native value in the call trace. Those `Transfer` events come out as native rows (`asset` `native`, `via` `log`, with `event`, `log_index`, and `token_contract`), count toward each block's native balance check, and are reconciled with native CELO. Native value sent in a call logs no such event, so nothing is counted twice.

**Kaia fee delegation.** A Kaia transaction can name a fee payer, which pays all of its fee, or with a fee ratio that percentage of it, the sender paying the rest. Kaia's `eth_` methods return Kaia's own transaction types as legacy transactions without their fee payer, so on Kaia the script also reads each block it examines with `kaia_getBlockByNumber`. In the report:
- The fee row adds `fee_payer`, `fee_payer_ratio`, `fee_payer_wei`, and `sender_fee_wei`, all null where the sender paid it all. Where the fee payer paid all of it, `payer` is the fee payer.
- Kaia charges the gas limit at the effective gas price before the transaction runs and returns the unused gas after it, splitting both by the fee ratio with the fee payer's part rounded down. `fee_payer_wei` is the fee payer's part of the charge less its part of the return, so each side reconciles to the wei.
- Each wallet's native reconciliation counts only its own part of each fee.
- A wallet that pays others' fees loses KAIA in blocks where it sent nothing. The balance search finds those blocks, and the transactions it paid for come out as fee rows with `discovered_by` `fee_payer`.

**Known tokens.** `KNOWN_TOKENS` lists, per chain, the symbols that look-alike tokens copy:

| Chain | Listed |
|---|---|
| Avalanche C-Chain | USDC `0xb97e…8a6e`, USDT (`USDt`) `0x9702…a8c7`, WAVAX `0xb31f…66c7` |
| Celo | CELO `0x471e…a438`, USDC `0xceba…118c`, USDT (`USD₮`) `0x4806…5d5e`, USDM (`USDm`, formerly cUSD) `0x765d…282a` |
| Kaia | USDT (`USD₮`) `0xd077…4fdb`, WKLAY (also listed as WKAIA) `0x19aa…4432`, and KLAY, the native coin's symbol before Klaytn became Kaia |

### Streams on Avalanche C-Chain, Celo, and Kaia

Quicknode Streams has the Block with Receipts + debug_trace dataset on all three. Each chain's folder holds its filter and a README:

| Chain | Filter | First block of 2026 | Filter ships with | What the stream cannot show |
|---|---|---|---|---|
| Avalanche C-Chain | `../avalanche/avalanche-stream-filter.js` | 74824634 | USDC, USDt, WAVAX | Nothing beyond the state checks in section 4 |
| Celo | `../celo/celo-stream-filter.js` | 55324842 | USDC, USD₮, and USD₮'s fee currency adapter | A fee token's amount for a fee token outside `TOKENS` |
| Kaia | `../kaia/kaia-stream-filter.js` | 205039476 | USD₮, WKLAY | Who paid a delegated fee: the payload has no fee payer, so `payer` is the sender, the fee payer fields are null, and a wallet that pays others' fees gets no rows for them |

The first blocks are the first blocks of the 2026 runs in section 7. Below the settings at the top, the three filters' code is the same; the Ethereum filter has the same code but also computes `burnt_wei`.

As of December 11, 2026, all three streams have passed the payload check and the short-range compare with `compare-evm.py` in their READMEs, with every row matched; section 7 has the results. Avalanche and Celo have also passed the Run test on a known transaction, since those transactions fall inside their short-range windows. No admin event happened in any of the three windows, so the filters' admin rows have not yet been compared with `evm-report.py` on these chains.

## 7. Test results on Avalanche C-Chain, Celo, and Kaia (December 9–11, 2026)

Run with public wallets found in recent blocks, and public addresses from the issuers' own blacklist and block events.

### Wallet reports

| Chain | Wallet | Window | Result |
|---|---|---|---|
| Avalanche | `0xf77a3f05…b8b8` | 2026 (blocks 74824634 to 102696016) | 23 sent, nonce `OK`, AVAX and USDt `OK`, 7 blocks traced, none left unexplained. Two look-alike tokens marked unverified: a fake USDt (`0x4209…5569`) whose `Transfer` events name the wallet as sender in transactions sent by `0x43b2f011…04bd`, to an address copying the start and end of one the wallet deals with; and a fake AVAX ERC-20 (`0x3846…8f57`), flagged `imitates_AVAX` |
| Celo | `0x6024f0a6…1e61` | 2026 (from block 55324842) | 18 sent, nonce, USD₮, and CELO `OK`. All 18 fees paid in USD₮ through the adapter `0x0e2a…6f72`; each `fee_token_amount` equals its charge less refund, from 0.001859 to 0.002361 USD₮. Rerun from November 1 on December 10 after the Kaia fee delegation change: 18 sent, nonce, USD₮, and CELO `OK` |
| Celo | `0x672b614d…ad1b` | 2026 (from block 55324842) | 29 sent, nonce and CELO `OK`, none unexplained. 8 CELO movements through the CELO token contract, which before the `NATIVE_TOKEN` change were 8 unexplained blocks and a CELO-token line that did not reconcile. mCEUR, an interest-bearing token, marked unverified |
| Kaia | `0x0a4e97a8…c988` | 2026 (blocks 205039476 to 234728398) | 12 sent, nonce and KAIA `OK`, no fee-delegated transactions. Four spam tokens whose `balanceOf()` returns nothing (TKAIA, 지드래곤, TSHELL, and a token named KLAY) marked unverified. 지드래곤 is flagged `non_ascii`, and the fake KLAY (`0xf2e2…8a1c`) `imitates_KLAY`. The fake KLAY arrived in a transaction sent by `0x43b2f011…04bd`, the same sender as the fake USDt on Avalanche |

### Fees (R3)

Every fee row's `fee_wei` was recomputed from its receipt as gas used × effective gas price + L1 fee:

| Chain | Fee rows | Match | Paid by |
|---|---|---|---|
| Avalanche | 20 | 20 | The wallet (9), senders of AVAX to it (9), and the address-poisoning sender (2) |
| Celo | 63 | 63 | 18 in USD₮ and 45 in CELO |
| Kaia | 17 | 17 | No fee-delegated transactions among them; see the fee delegation tests below |

### Kaia fee delegation and WKLAY (December 10)

| Test | Input | Result |
|---|---|---|
| Independent check | Blocks 234727770 to 234728370 | 152 fee-delegated transactions with a separate fee payer, each paid wholly by the fee payer, none split by a ratio. For tx `0x18982a9d…a4d4` at block 234728363, the fee payer's KAIA fell by exactly the fee, 78,674,172,500,000,000 wei, and the sender's did not change. A second check at block 234729143 matched the same way |
| Sender | `0x85e8119d…baa4`, blocks 234728358 to 234728368 | 1 sent, nonce and KAIA `OK` (no change). Its fee row: `payer` and `fee_payer` `0x81317e77…2012`, `fee_payer_ratio` 100, `fee_payer_wei` equal to `fee_wei`, `sender_fee_wei` 0. Before this change, the report charged every fee to the sender, so this wallet would have shown a mismatch and an `unexplained` row |
| Fee payer | `0x81317e77…2012`, same blocks | It sent nothing; the balance search found the block it paid in. The same fee row, with `discovered_by` `fee_payer`. KAIA `OK`: a change of −78,674,172,500,000,000 wei, all explained |
| Fee ratio | Blocks 234724144 to 234729144 | 1,357 fee-delegated transactions with a separate fee payer, none split by a ratio, so a split fee is not yet tested |
| WKLAY supply | December 10, 00:00 to 01:00 UTC (blocks 234655081 to 234658673) | 194 wraps (52,590.583000092391719847 WKLAY) and 122 unwraps (102,948.572462658916742567 WKLAY); minted minus burnt equals the `totalSupply()` change, −50,357.989462566525022720, `OK` |
| WKLAY wallet | `0x9a4acfb8…7357`, blocks 234728280 to 234728290 | Wrapped 1,000 KAIA in tx `0xc0a67611…c281`: 1,000 KAIA out to WKLAY and a WKLAY `mint` of 1,000 (`Deposit`), then sent the 1,000 WKLAY on. Nonce `OK` (2), WKLAY and KAIA `OK` |

### Supply

| Chain | Token | Window | Result |
|---|---|---|---|
| Avalanche | USDC | December 1 | 574 mints (21,387,270.810921) and 793 burns (27,366,238.279448), `totalSupply()` change matched |
| Avalanche | USDt | November 1 to December 9 | 1 burn of 1,000,000,000 (tx `0xf51c3c82…031e`), matched. It logs `Transfer` and `Redeem` together, which were counted twice before the change in section 1 |
| Celo | USDC | December 1 | 490 mints (1,655,168.407312) and 493 burns (2,677,723.207312), matched |
| Celo | USD₮ | 2026 | No mints or burns; `totalSupply()` unchanged |
| Kaia | USD₮ | 2026 | 2 mints totalling 150,000,000, matched |
| Kaia | WKLAY | December 10, one hour | See the WKLAY supply test above |

### Blacklists, blocks, and owners

The 2026 events were found with `eth_getLogs` over each token, then confirmed with `evm-admin-state.py --samples 40`:

| Chain | Events in 2026 | Confirmed from state |
|---|---|---|
| Avalanche | 299 USDC `Blacklisted`, 2 USDt `BlockPlaced` | USDC `isBlacklisted` of `0x28c6c062…` at block 98906783, `0xdb084520…` at 100779085, and `0x0ede564e…` at 91537396; USDt `isBlocked` of `0x5227f603…` at 98895937 and `0x4ad0aaae…` at 88179450, with `addToBlockedList(address)` as the candidate. Each candidate names the holder, and each holder's flag on the other token stayed `false` |
| Celo | 299 USDC `Blacklisted`, no USD₮ events | USDC `isBlacklisted` of `0x28c6c062…` at 81417255, `0xdb084520…` at 83199041, `0x0ede564e…` at 73448571, and `0x0529ebc9…` at 57890359. USD₮ `isBlocked` exists and stayed `false` for all five holders, including `0x5227f603…` |
| Kaia | No USD₮ events | USD₮ `isBlocked` exists and stayed `false` for `0x5227f603…` |

`0x0ede564e…` and `0xdca63d36…` each have a second `Blacklisted` event on Avalanche and Celo, months after the first. Their flag was already `true` before it and no `UnBlacklisted` event came between, so each is one change. No owner, proxy admin, or implementation changed in 2026 for USDC or USD₮ on any of the three chains.

### Streams compared with evm-report.py (December 11)

Each chain's filter was streamed into Postgres over a short window and compared with `evm-report.py` over the same blocks with `compare-evm.py` (the short-range check in each chain's README). In each, the stream held every block of the window once, with no parent-hash breaks and no incomplete payloads, and every row matched:

| Chain | Wallet | Blocks | Transfer | Fee | Supply | Admin | Result |
|---|---|---|---|---|---|---|---|
| Avalanche | `0xf64b5654…c3f7` | 101099881 to 101100732 (852) | 21 of 21 | 9 of 9 | 110 of 110 | None in the window | `MATCH` |
| Celo | `0x6024f0a6…1e61` | 83133522 to 83134121 (600) | 3 of 3 | 1 of 1 | 2 of 2 | None in the window | `MATCH` |
| Kaia | `0x9a4acfb8…7357` | 234728078 to 234728676 (599) | 3 of 3 | 2 of 2 | 4 of 4 | None in the window | `MATCH` |

- **Celo:** the fee row is a fee paid in USD₮ through the adapter `0x0e2a…6f72`. Its `fee_charge` (3,365 base units) and `fee_refund` (833) rows matched, as did the fee row's `fee_token_amount` of 2,532.
- **Kaia:** the wallet had no fee-delegated transactions (`# fee delegation:` 0 and 0), so the compare does not test the fee payer fields, which the stream leaves null by design. The supply rows are one WKLAY `Deposit` and three `Withdrawal`s.
- **Run tests:** the Avalanche and Celo Run test transactions (Check 2 in their READMEs) fall inside these windows and matched with them.

### Not yet tested

- A Kaia fee split by a fee ratio: none among 1,357 fee-delegated transactions in 5,001 blocks. The split follows Kaia's own fee code, described above
- Blocks of USD₮ holders on Celo and Kaia, of which there were none in 2026
- The Avalanche, Celo, and Kaia filters' admin rows: no admin event happened in the December 11 compare windows
- A WKLAY `Transfer` to the zero address in the Kaia stream (`sent_to_zero`): none happened in the December 11 window
