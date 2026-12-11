# TON wallet and jetton report

The wallet and jetton report for TON, in the same row format as the Aptos, Ethereum, and BNB Smart Chain reports:
- **Wallet report:** for one wallet and a time window, every TON and jetton movement in or out of the wallet, the cost of each of its transactions, and every change of its stablecoin jetton wallets' lock status.
- **Supply report:** for each jetton, every masterchain block where its total supply or its admin changed.

| File | Approach |
|---|---|
| `ton-report.py` | Quicknode RPC: the TON HTTP API v3 for transactions and jetton events, and v2 `runGetMethod` at past masterchain blocks for balances, lock status, supply, and admin. |

Quicknode has no TON Streams, so this report is the Quicknode route for TON.

Status: all three tests passed on 2026-12-08, and every result matched an independent check against toncenter's public indexer; the Results section below has the details. Not yet tested: a mint, a burn, an admin change, and a lock status change, since none happened in the test windows.

## Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode TON mainnet endpoint. Quicknode serves the full archive, which `runGetMethod` with `seqno` needs.

## Run

```
export QN_TON_URL=https://<name>.ton-mainnet.quiknode.pro/<token>/
python ton/ton-report.py --address <address> [--start ISO] [--end ISO] [--jettons <master>,...] > ton_wallet.jsonl 2> ton_wallet.log
python ton/ton-report.py --supply-jettons <master>,<master> [--start ISO] [--end ISO] [--max-changes N] > ton_supply.jsonl 2> ton_supply.log
```

- `--start` defaults to `2026-01-01T00:00:00Z`. Without `--end`, the window runs to now.
- `--jettons` adds jettons to check for the wallet, as well as USDT (`EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs`) and every jetton it moved or holds.
- `--max-changes` caps the supply changes found per jetton (default 200).
- Addresses are raw (`0:<64 hex>`) or user-friendly (`EQ...`, `UQ...`), checksum included. Anything else stops the run before any request. Output addresses are raw, in upper case.

## How the wallet report finds activity

1. **The account's transactions:** `/api/v3/transactions` for the wallet. Each one carries the account's state before and after it, the incoming message, and every outgoing message.
2. **Jetton transfers and burns:** `/api/v3/jetton/transfers` and `/api/v3/jetton/burns` for the wallet as owner. A jetton moves between jetton wallets, separate contracts the wallet owns, so the wallet's own transactions show only the TON sent along.
3. **Jetton balances at both ends of the window:** `get_wallet_data` on each of the wallet's jetton wallets at the last masterchain block before the window and at its last masterchain block.
4. **Lock status:** stablecoin jettons such as USDT can lock a jetton wallet's outgoing or incoming transfers. Where a jetton wallet answers `get_status`, the script reads it at both ends and halves the range of masterchain blocks until it finds each block where it changed.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | TON movement: the incoming message's value (`kind` `transfer`, or `bounce` for a bounced message) or an outgoing message's value. Or a jetton transfer, or burn (`kind` `burn`) |
| `fee` | Transaction of the wallet: `fee_nanoton` is what the transaction cost the account beyond the values it sent and received. `fee_basis` says how it was found (see Fees below). `fee_detail` has the receipt's total fees, the outgoing messages' forwarding fees, and the gas, storage, and action fees. TON accounts pay their own fees, so `payer` is the wallet |
| `unexplained` | Jetton balance change over the window that no transfer or burn accounts for, such as a mint to the wallet |
| `admin` | Change of a jetton wallet's lock status (`frozen` or `unfrozen`, with the status before and after), with the transactions on the jetton wallet in that masterchain block (`candidates`) |
| `status` | At the window's end: the wallet's TON balance (and now); per jetton, its balance, `holder_frozen`, lock status, and the jetton's admin, total supply, and whether it is mintable |
| `supply` | Supply report: a masterchain block where the total supply changed, as a mint or burn, with the transactions on the master in that block |

## Fees

The indexer keeps an account's balance only for its state at the end of a block. Where the account has several transactions in one block, the states between them have a hash but no balance. So each `fee` row has a `fee_basis`:

| `fee_basis` | When | Cost |
|---|---|---|
| `balance` | The indexer has the balance before and after the transaction | Balance before, plus value in, minus values out, minus balance after |
| `receipt` | One of the two balances is missing | The receipt's `total_fees`, plus each outgoing message's `fwd_fee` and `ihr_fee`, which are charged on top of the message's value. The missing balance follows from this cost and the known balance next to it |

The two agree: in the test runs, every receipt-based cost carried the walk to the next known balance exactly, with 0 breaks (see Cross-check below).

## Reconciliation

An account's balance changes only in its own transactions, and each transaction records the balance before and after it. So, in logical-time order, each transaction's balance before must equal the previous one's balance after. A break means a transaction was left out, or a receipt-based cost was off. Breaks are checked only against balances the indexer kept.

Stderr prints:
- **TON:** the change over the window against the rows found, with the number of breaks, and how many fees are receipt-based.
- **Each jetton:** the balance change against the transfer and burn rows, and the number of lock status changes. A gap becomes an `unexplained` row.
- **Open windows:** where the window runs to now, a warning if the last balance in the window differs from the balance now.

## What this covers

| Requirement | On TON |
|---|---|
| R1, from 2026-01-01 | `--start` default |
| R2, all in and out transactions, no block scan | The account's transaction list and the jetton transfer and burn lists |
| R3, fee per transaction | `fee` rows, with `fee_basis` |
| R6 mint, R8 burn | Jetton burns as `transfer` rows; mints to the wallet as `unexplained` rows; both in the supply report |
| R7 owner change | Jetton admin changes in the supply report, and `admin` in `status` |
| R9 freeze, R10 blacklist | Stablecoin jetton wallet lock status (`get_status`), searched over the window |

## Limits

- **Searches:** lock status, supply, and admin are found by halving ranges of masterchain blocks. A value that changes and changes back between two reads is not seen.
- **Mints to the wallet:** these show as `unexplained` rows, since the jetton transfer list holds transfers only.
- **Non-standard jettons:** jettons that do not follow the jetton standard's `get_wallet_data` are not reconciled.
- **Receipt-based fees:** where the balance on both sides of a transaction is missing, its cost comes from the receipt alone. The TON reconciliation still checks the total over the window against the balances the indexer kept.

## Tests

Every test runs on public addresses. Run from the repository root.

```
export QN_TON_URL=https://<name>.ton-mainnet.quiknode.pro/<token>/
mkdir -p out
```

**T1: USDT supply and admin** over 7 days:

```
python ton/ton-report.py --supply-jettons EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/ton_t1_usdt.jsonl 2> out/ton_t1_usdt.log
```

**T2: an active wallet** over one day. To find one, list the USDT senders and recipients of Dec 6 that appear 3 to 30 times, so the wallet is active but not an exchange:

```
python3 - <<'EOF'
import collections, os, requests
url = os.environ["QN_TON_URL"].rstrip("/") + "/api/v3/jetton/transfers"
params = {"jetton_master": "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs", "start_utime": 1796515200, "end_utime": 1796601600, "limit": 1000, "sort": "desc"}
rows = requests.get(url, params=params, timeout=60).json()["jetton_transfers"]
seen = collections.Counter(a for r in rows for a in (r.get("source"), r.get("destination")) if a)
for address, n in seen.most_common():
    if 3 <= n <= 30:
        print(n, address)
EOF
```

The run below used `0:D3FD4F7B3812CBBEBFF1D57F42980C84A828952B9C2A0A9C0E7059728717989D`:

```
python ton/ton-report.py --address 0:D3FD4F7B3812CBBEBFF1D57F42980C84A828952B9C2A0A9C0E7059728717989D --start 2026-12-06T00:00:00Z --end 2026-12-07T00:00:00Z > out/ton_t2_active.jsonl 2> out/ton_t2_active.log
```

**T3: open window.** T2 without `--end`, so stderr also checks the last TON balance against the balance now:

```
python ton/ton-report.py --address 0:D3FD4F7B3812CBBEBFF1D57F42980C84A828952B9C2A0A9C0E7059728717989D --start 2026-12-06T00:00:00Z > out/ton_t3_open.jsonl 2> out/ton_t3_open.log
```

Checks:

```
grep -H -E "MISMATCH|break:|warning|Traceback|error" out/ton_*.log
grep -H -E "\-> (OK|MISMATCH)|supply |lock status|receipt" out/ton_*.log
for f in out/ton_*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
grep -o '"fee_nanoton": "[0-9]*".*"fee_basis": "[a-z]*"' out/ton_t3_open.jsonl | sed 's/, "fee": .*"fee_basis"/ /'
```

The first `grep` prints nothing when every check passed. The last lists each fee in T3 with its `fee_basis`.

| Test | Passes when |
|---|---|
| T1 | A `status` row with USDT's total supply and admin, and stderr's supply change matching minted minus burnt, with `complete` |
| T2 | TON `OK` with 0 breaks, USDT `OK`, a `fee` row per transaction, and no `unexplained` rows unless the wallet received a mint |
| T3 | The same as T2, and no `a transaction after the last one listed` warning |

### Results

All runs on 2026-12-08.

| Test | Input | Result |
|---|---|---|
| T1 | USDT, 2026-11-30 to 2026-12-07 | Passed. Total supply 1,429,976,002.51 USDT at both ends, with no mints or burns; admin unchanged; search `complete`. Rows: 1 `status` |
| T2 | `0:D3FD4F7B…989D`, 2026-12-06 to 2026-12-07 | Passed after two fixes. 3 account transactions and 2 jetton transfers. TON `OK`: a change of -1,066,166 nanoton, all explained, 0 breaks. USD₮ `OK`. `fee_basis`: 1 `balance` and 2 `receipt`, since two of the transactions were in one block. Rows: 5 `transfer` (3 TON, 2 USD₮), 3 `fee`, 2 `status`. The first run stopped on `KeyError: 'asset'`, because `fee` rows have no `asset`; the jetton list now reads `transfer` rows only. The second stopped on a missing balance between those two transactions; that led to the receipt-based fees |
| T3 | Same wallet, 2026-12-06 to now (masterchain blocks 109950199 and 110529080) | Passed. 6 account transactions, 4 jetton transfers, and 0 burns; 4 fees receipt-based. TON `OK`: a change of -2,130,711 nanoton, all explained, 0 breaks. USD₮ `OK` with a net change of 0 and 0 lock status changes. No warning, so the last balance in the window matches the balance now. Rows: 10 `transfer` (6 TON, 4 USD₮), 6 `fee`, 2 `status` |

No run produced a `supply`, `admin`, or `unexplained` row, which is correct for these windows.

### Cross-check against toncenter

Every number above was checked against toncenter's public indexer (`https://toncenter.com/api/v3`), a source separate from the Quicknode endpoint the script read.

**T2 and T3, transaction by transaction.** Rows 1 to 3 are T2; T3 adds rows 4 to 6. Row 4 is at exactly 2026-12-07 00:00:00 UTC, so it falls outside T2, whose end is exclusive.

| # | Time (UTC) | What happened | TON in / out (nanoton) | `fee_nanoton` (`fee_basis`) | Balance after |
|---|---|---|---|---|---|
| 1 | Dec 6 23:56 | 10 USD₮ arrives (jetton notify) | +1 | 3,756 (`balance`) | 794,743,644 |
| 2 | Dec 6 23:59 | Wallet sends 10 USD₮ | -49,881,866 | 485,381 total fees + 78,757 forwarding = 564,138 (`receipt`) | Not kept; 744,297,640 from the receipt |
| 3 | Same block | Unused TON returned (excess) | +49,390,260 | 6,667 (`receipt`) | 793,681,233, as the indexer kept it |
| 4 | Dec 7 00:00 | 541.99 USD₮ arrives (jetton notify) | +1 | 1 (`balance`) | 793,681,233 |
| 5 | Dec 7 00:03 | Wallet sends 541.99 USD₮ | -49,881,332 | 486,092 total fees + 79,113 forwarding = 565,205 (`receipt`) | Not kept; 743,234,696 from the receipt |
| 6 | Same block | Unused TON returned (excess) | +49,388,659 | 6,667 (`receipt`) | 792,616,688, as the indexer kept it |

In rows 3 and 6, the balance worked out from the receipt lands exactly on the next balance the indexer kept, so the receipt-based costs are exact.

| Check | Report | Toncenter |
|---|---|---|
| T2 TON change | -1,066,166 | 793,681,233 - 794,747,399 = -1,066,166 |
| T3 TON change | -2,130,711 | 792,616,688 - 794,747,399 = -2,130,711 |
| USD₮ | Net 0 in both | 10 in, 10 out, 541.99 in, 541.99 out; the jetton wallet holds 0 now |
| T3 balance now | No warning | No transaction after row 6, so the balance now is 792,616,688 |
| Fee rows | 3756, 564138, 6667, 1, 565205, 6667 | The same six values, with the same `fee_basis` |

**T1.** The supply search compares the two ends of each range, so on its own it would miss a mint and a burn of the same size inside the window. Toncenter rules that out:
- USDT's total supply now is `1429976002510000`, the same as at both ends of the window.
- The jetton master's data hash, which covers supply and admin, is the same at the start of the window and now.
- The only USDT burn listed from Nov 30 to Dec 7 was aborted, with an amount of 0. With no burns and an unchanged supply, there were no mints either.
- The master's admin is the multisig `0:6440FE3C69410383963945173C4B11479BF0B9B4D7090E58777BDA581C2F9998`.
