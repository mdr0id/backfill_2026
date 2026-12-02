# Aptos wallet report

For each wallet and time window, the report produces one row per asset movement in or out of the wallet and one row per transaction fee. It can be built two ways from the same row format:

| File | Approach |
|---|---|
| `aptos-report.py` | Quicknode Aptos REST API (RPC). Finds one wallet's activity without scanning the chain. |
| `aptos-stream-filter.js` | Quicknode Streams filter. Reads every block once and keeps the rows for the listed wallets. |

Both write JSON Lines. Section 3 covers the checks that need onchain state, which the stream does not read.

## Rows

`transfer`: one row per asset movement in or out of the wallet.

| Field | Meaning |
|---|---|
| `tx_hash`, `version`, `timestamp_utc`, `success` | The transaction and its ledger version |
| `function` | Entry function called, for example `0x1::primary_fungible_store::transfer` |
| `sender`, `replay_protection` | Transaction sender, and `sequence_number` or `nonce` (orderless transactions) |
| `direction` | `in` or `out` |
| `asset` | Fungible asset metadata address (APT is `0x…0a`), or the coin type for legacy coin events |
| `symbol`, `amount` | Asset symbol and amount scaled by its decimals (RPC only, see below) |
| `amount_base_units` | Unscaled amount (octas for APT) |
| `counterparty` | The other side of the movement: one address, a list when there are several, or null |
| `discovered_by`, `source` | How the row was found, and by which approach |

`fee`: one row per transaction.

| Field | Meaning |
|---|---|
| `payer` | The fee payer for sponsored (`fee_payer_signature`) transactions, otherwise the sender |
| `fee_octas` | Net fee: `gas_used × gas_unit_price − storage_fee_refund_octas` |
| `fee_apt` | `fee_octas` in APT (RPC only) |
| `fee_detail` | `gas_used`, `gas_unit_price`, `storage_fee_refund_octas`, and `execution_gas_units`, `io_gas_units`, and `storage_fee_octas` from the transaction's `FeeStatement` event |

Transfers are read from `0x1::fungible_asset::Deposit` and `Withdraw` events and from legacy `0x1::coin::CoinDeposit` and `CoinWithdraw` events. A fungible asset event names a store, not an owner, so the owner and asset come from the store's `ObjectCore` and `FungibleStore` writes in the same transaction.

## 1. RPC: aptos-report.py

### Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode Aptos mainnet endpoint with archive data. The script reads balances at past ledger versions.

### Run

```
export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
python aptos-report.py --address 0x... [--start ISO] [--end ISO] [--metadata 0x...,0x...] > wallet.jsonl
```

- `--start` defaults to `2026-01-01T00:00:00Z`.
- Without `--end`, the window runs to the latest ledger version. With `--end`, it stops at the last version before the first block at or after that time.
- `--metadata` adds fungible assets to track (see Limits).
- `--workers` sets the number of concurrent requests (default 8).

### How it finds the wallet's activity

1. **Window.** It converts the start and end times to ledger versions with a binary search on block timestamps (`/blocks/by_height`).
2. **Sent transactions.**
   - It pages the account's sequence-numbered transactions (`/accounts/{address}/transactions`), using a binary search to find the first one in the window.
   - It adds the account's transaction summaries (`/accounts/{address}/transaction_summaries`). These also list nonce-based (orderless) transactions, which the sequence-numbered list leaves out.
   - If the endpoint does not serve summaries, it prints a warning.
3. **Tracked assets.** The script tracks:
   - APT
   - every fungible asset whose primary store for the wallet was written by one of the wallet's own transactions (the assets it sent, swapped, or otherwise moved itself)
   - anything passed with `--metadata`
4. **Received transactions.** Between two of its own transactions, a wallet's balances can only rise.
   - For each tracked asset and each gap between sends, it reads the balance at both ends with the `0x1::primary_fungible_store::balance` view function at that ledger version.
   - Equal balances mean nothing arrived. Otherwise it halves the range until it finds each version where the balance changed.
5. **Rows.** It fetches each transaction it found (`/transactions/by_version`) and writes its transfer and fee rows.
6. **Reconciliation.** For each tracked asset, stderr prints the wallet's balance change over the window against the rows found, as `OK` or `MISMATCH by n`. A mismatch means activity the report missed.

### Limits

- **Received-only assets.** An asset the wallet only received in the window, and never moved in a transaction of its own, is not tracked unless it is passed with `--metadata`.
- **Sponsored fees.** If the wallet pays gas for other senders' transactions (fee payer), its balance can fall between its own sends. A sponsored fee exactly offset by a deposit inside one search interval would be missed. Stderr counts sponsored transactions so those runs can be cross-checked.
- **Primary stores only.** The balance search reads primary fungible store balances.
- **Legacy coin types** (`0x…::module::Type`) are left unscaled, with `symbol` and `amount` null.

## 2. Streams with a filter: aptos-stream-filter.js

### Before you start

1. **Wallets.** List the wallets in `WALLETS` at the top of `aptos-stream-filter.js`. It ships empty.
2. **First block of the window.** Streams ranges on Aptos are block heights. The first Aptos block of 2026 is **551962571**:
   - its timestamp is 2026-01-01 00:00:00.035894 UTC, and its first ledger version is 4029728067
   - block 551962570 is at 2025-12-31 23:59:59.991746 UTC

   To find the first block of a different start time, run this against the same archive endpoint as `aptos-report.py`. Change `start` to the new time (Unix seconds × 1,000,000).

   ```
   export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
   python3 - <<'EOF'
   import os, requests
   url = os.environ["QN_APTOS_URL"].rstrip("/")
   url = url if url.endswith("/v1") else url + "/v1"
   start = 1767225600 * 1_000_000  # 2026-01-01T00:00:00Z in microseconds
   info = requests.get(url).json()
   lo, hi = int(info["oldest_block_height"]), int(info["block_height"])
   while lo < hi:
       mid = (lo + hi) // 2
       if int(requests.get(f"{url}/blocks/by_height/{mid}").json()["block_timestamp"]) < start:
           lo = mid + 1
       else:
           hi = mid
   print(lo, requests.get(f"{url}/blocks/by_height/{lo}").json()["block_timestamp"])
   EOF
   ```

3. **Postgres table** (if Postgres is the destination). Streams writes to a table that must already exist. The PostgreSQL destination docs give this layout; check the [PostgreSQL destination page](https://www.quicknode.com/docs/streams/destinations/postgresql) for the current version:

   ```sql
   CREATE TABLE public.aptos_stream (
       block_number bigint,
       network character varying,
       stream_id uuid NOT NULL,
       data jsonb NOT NULL,
       CONSTRAINT aptos_stream_pkey PRIMARY KEY (block_number, network)
   );
   ```

   Each filter output lands as one row, with the output in `data`.

### Setting up the stream in the Quicknode dashboard

1. Open **Streams** in the Quicknode dashboard and click **+ New Stream**.
2. Name the stream and select **Aptos Mainnet**.
3. On the same step, set the range:
   - **Start:** block **551962571**.
   - **End:** leave it open to backfill 2026 and then keep following the chain, or set a block height to stop there.

   Set the batch size (blocks per delivery) here too. Click **Next**.
4. Select the **Block with Transactions** dataset (Beta). Click **Fetch payload** to preview a block.
5. Click **Customize your payload** to open the filter editor. Choose JavaScript, replace the code with the contents of `aptos-stream-filter.js`, and click **Run test**.
   - The filter returns `null` (nothing delivered) for a block in which no listed wallet appears.
   - To see rows, test with a block that holds a known transaction of one of the wallets.

   Save the filter.
6. Select the destination. For PostgreSQL, fill in **Host**, **Port**, **Database**, **Schema**, **Username**, **Password**, **Table**, and **Use SSL**, then click **Check Connection**.
7. Click **Create a Stream**. The Streams dashboard shows deliveries and logs, and lets you pause the stream or change its settings.

To read the rows back in block order:

```
psql "$PG" -At -c "SELECT data FROM public.aptos_stream ORDER BY (data->>'block_height')::bigint" > aptos_stream.jsonl
```

Streams bills API credits per block processed, whatever the filter returns. The [API Credits Calculator](https://www.quicknode.com/docs/streams/billing) estimates the cost of a backfill from block 551962571.

### What it does

The filter reads every transaction in every block. It keeps a transaction when a listed wallet is any of these:
- the sender
- the fee payer
- the owner of a fungible asset or coin event's store or account

For each listed wallet in a kept transaction, it writes:
- one transfer row per movement in or out of that wallet
- one fee row (user transactions only)

The movement and fee logic is the same as `aptos-report.py`. Each message is `{block_height, rows}`. Blocks with no rows produce no message.

### Why Streams for this

- **One pass for every wallet.** Each block is read once for all listed wallets. The RPC script runs version searches, balance reads, and transaction fetches per wallet.
- **Nothing to search for.** The stream sees every event in every block. This removes three RPC limits:
  - an asset the wallet only received is captured without `--metadata`
  - a transaction the wallet sponsors as fee payer is captured directly
  - the balance-search assumption is not needed
- **Live and historical from one filter.** The same filter backfills the window and then keeps up with new blocks.

### How stream rows differ from RPC rows

| | `aptos-report.py` | Stream |
|---|---|---|
| `wallet` field | Not present (one wallet per run) | Present |
| `discovered_by` / `source` | `sent` or `balance_change` / `Quicknode Aptos REST` | `stream` / `Quicknode Streams` |
| `symbol`, `amount`, `fee_apt` | Filled from asset metadata | Not present (need a state read, see section 3) |
| `amount_base_units`, `fee_octas` | Integers | Strings, as the payload delivers them |
| `timestamp_utc` | `2026-11-30T04:40:13+00:00` | `2026-11-30T04:40:13.000Z` |
| Store owner | From the `ObjectCore` write, falling back to the wallet's known primary stores | From the `ObjectCore` write only |
| Blocks with no rows | n/a | No message |

Two points to be aware of:
- **Completeness proof.** Because blocks without rows produce no message, the table alone cannot show that every block in the window arrived. The Ethereum filter writes a record for every block (number, hash, parent hash, payload counts) so completeness can be checked. The Aptos filter can be extended the same way.
- **No comparison script yet.** Ethereum has `compare-evm.py`; Aptos has no equivalent.

## 3. State checks

The rows record what each transaction's events and writes say happened. Some of the report needs the chain's state as well. Don't treat these as optional.

| Check | What it answers | Read | RPC script | Stream |
|---|---|---|---|---|
| Balance reconciliation | Does the wallet's balance change over the window equal the rows found? | `0x1::primary_fungible_store::balance` (view function) at the version before the window and at its last version, per wallet and asset | Yes (stderr) | No |
| Symbol and decimals | Asset symbol and scaled amounts | `0x1::fungible_asset::Metadata` resource of the asset | Yes | No |

With the stream, add a short RPC step at report time. For each wallet and each asset that appears in its rows:
- 2 balance view calls, at the version before the window and at its last version
- 1 metadata read per asset, cached across wallets

**This is far less RPC work than the RPC-only approach.** These reads are a fixed number per wallet and asset, whatever the window's length or the wallet's activity. `aptos-report.py` instead searches the whole window for each wallet:
- version searches to page its sent transactions
- balance reads that halve every gap between its sends until each change is found
- a fetch of every transaction it finds

So its request count grows with the window and the activity, while Streams carries the transactions and the RPC step only confirms balances at the two ends.

This needs the same archive endpoint as `aptos-report.py`, since it reads at past ledger versions. `aptos-report.py` makes these reads today as part of a full run but has no state-only mode yet, so this step would be new code. It is a small amount, built from the script's existing `balance()` and `asset_info()` functions.
