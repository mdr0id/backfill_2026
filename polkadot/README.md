# Polkadot wallet report

The wallet report for Polkadot, in the same row format as the Aptos, Ethereum, BNB Smart Chain, Cosmos Hub, and NEAR reports:
- **Wallet report:** for one wallet and a time window, every DOT and asset movement with its counterparty and extrinsic, the fee of each extrinsic it paid for, and every proxy, asset role, and freeze or block change on it.
- **Asset report:** for USDT, USDC, or any asset in the Assets pallet, every event that changed its supply, every owner, issuer, admin, or freezer change, every asset freeze, and the supply at both ends of the window. DOT's total issuance at both ends.

| File | Approach |
|---|---|
| `dot-probe.py` | Endpoint check, run first: Asset Hub reachable, the first block of 2026, state and events at past blocks, the declared events, USDT and USDC roles |
| `dot-report.py` | Quicknode RPC on Polkadot Asset Hub: storage at past blocks and `System.Events`. Finds one wallet's activity by binary-searching its state, without scanning blocks |
| `dot-find-tests.py` | Finds public accounts for the tests in recent blocks or in current state, and checks each against state before and after |

Quicknode Streams does not support Polkadot: neither Polkadot nor Asset Hub is on the [Streams supported-chains list](https://www.quicknode.com/docs/streams/supported-chains) (updated December 7, 2026). So this RPC report is the Quicknode route for Polkadot, and R13 cannot be met with a Stream.

Status on 2026-12-09: the endpoint check and all tests, T1 to T6, passed.

## Why Asset Hub

Since the Asset Hub migration, DOT balances, the treasury, staking, USDT (asset 1984), and USDC (asset 1337) live on Polkadot Asset Hub, not the relay chain. The probe showed this:
- **Asset Hub treasury:** 17,931,386.11 DOT at the first block of 2026
- **Relay chain treasury:** 714 DOT at the first block of 2026
- **Relay chain activity:** no user transactions

The whole 2026 window (R1) falls after the migration, so the report reads Asset Hub only. Quicknode serves Asset Hub JSON-RPC at the endpoint's `/asset-hub` path. The script tries the token in the path first, then in an `x-token` header.

## Requirements

- Python 3 with `requests`, `scalecodec`, and `xxhash` (`pip install requests scalecodec xxhash`). They install on Python 3.15. `substrate-interface` is not needed.
- A Quicknode Polkadot mainnet endpoint. Asset Hub state is readable through 2026 and back to at least August 2025 (T5B read it at block 9563522). It is not readable at block 1, which R1 does not need.

## Run

```
export QN_DOT_URL='<Polkadot HTTP Provider URL>'
python3 polkadot/dot-report.py --address <SS58 or 0x key> [--assets 1984,1337] [--start ISO] [--end ISO] > dot_wallet.jsonl 2> dot_wallet.log
python3 polkadot/dot-report.py --supply-assets dot,1984,1337 [--start ISO] [--end ISO] > dot_supply.jsonl 2> dot_supply.log
```

- `QN_DOT_URL` must be exported (`export`), or Python doesn't see it, and every script stops with `Set QN_DOT_URL ...`.
- `--start` defaults to `2026-01-01T00:00:00Z`, the first block at or after that time: 11038854. Without `--end`, the window runs to the finalized head.
- `--start-height` and `--end-height` set the window by height instead.
- `--address` takes an SS58 address with any network prefix, or a 0x public key. Rows give addresses in Polkadot format (prefix 0).
- `--assets` lists the Assets pallet IDs to follow. USDT is 1984 and USDC is 1337. Name assets by ID, not symbol: symbols are not unique on Asset Hub. T5's asset 50000545 is also called `USDt`, and it is not Tether's USDT.
- Error messages never include the endpoint URL, which holds the token.

## How the wallet report finds activity

Substrate RPC has no index from an account to its extrinsics. So the report reads the wallet's state at past blocks and halves the window until it has each block where that state changed. The state it compares:
- `System.Account`: nonce, free, and reserved DOT
- `Proxy.Proxies`: the wallet's proxies
- for each asset in `--assets`: `Assets.Account` (balance and status: Liquid, Frozen, or Blocked) and which roles of the asset the wallet holds

Every extrinsic the wallet signs raises its nonce. A wallet without proxies can lose DOT or an asset only through an extrinsic it signs. So any change between two reads shows as a difference, and the search finds every block where the wallet changed. Asset Hub produces about 42,000 blocks a day (T1's week was 295,501 blocks), so each change costs about 24 reads over a year. A wallet with no changes costs two reads per end: T6 searched all of 2026 in 10.6 seconds.

**Reaped accounts:** the nonce goes back to 0 in one case. When an account's DOT falls below the existential deposit, Asset Hub removes its `System.Account` entry (`System.KilledAccount`), nonce included. The first T2 run hit this: the wallet sent its whole balance in its first extrinsic. Its balance still changed, so the search found the block, and the balance reconciled. But its nonce read 0 before and after. The report lists each height where the account was reaped, and does not compare the nonce for that window.

For each block found, the report decodes `System.Events` with the runtime of that block. Each event record carries the index of its extrinsic, so each row carries the extrinsic hash (blake2-256 of the extrinsic in `chain_getBlock`) and its success. Events from block initialization or finalization, such as an incoming cross-chain message processed before the block's extrinsics, belong to no extrinsic: their rows have `tx_hash` null and are located by `block_hash` and `event_index`.
1. **DOT:** each `Balances` event that changes the wallet's free plus reserved balance becomes a `transfer` row. Moves between free and reserved (`Reserved`, `Unreserved`, `Held`, `Released`) and locks and freezes (`Locked`, `Frozen`) don't change the total, so they make no row.
2. **Assets:** `Assets.Transferred`, `TransferredApproved`, `Issued` (mint), `Burned`, `Deposited`, and `Withdrawn` for the listed assets.
3. **Fees:** `TransactionPayment.TransactionFeePaid` where `who` is the wallet. A fee paid in another asset comes as `AssetTxFeePaid`.
4. **Admin:** a proxy present after the block and not before, or the reverse, becomes an `admin` row, and so does a change in asset account status or in roles held. The matching event (`Proxy.ProxyAdded`, `Assets.Blocked`, `Assets.OwnerChanged`, and so on) supplies the extrinsic. The row comes from state, so it is written whoever signed the extrinsic: in T4 and T5, another account signed it and the wallet's nonce did not move.

## How the asset report works

For each asset, it binary-searches `Assets.Asset`: supply, owner, issuer, admin, freezer, and status. Each block where any of them changed gets:
- a `supply` row for each event that changed the supply, with the account it applied to:
  - `mint` (`Assets.Issued`) and `burn` (`Assets.Burned`): the issuer's mints and holders' burns
  - `deposit` (`Assets.Deposited`) and `withdraw` (`Assets.Withdrawn`): the runtime crediting or debiting an account outside a transfer, such as a fee paid in the asset or a cross-chain transfer
- an `admin` row for each role or status change, read from state, with the event that caused it

The four supply kinds are checked against the supply change. A holder's balance changes only through these four events and transfers, and transfers leave the supply unchanged. For DOT, the report gives `Balances.TotalIssuance` at both ends, without itemizing it.

## Fees

When the wallet signs an extrinsic, Asset Hub withdraws the estimated fee before the call runs (`Balances.Withdraw`). After the call it returns the unused part (`Balances.Deposit`) and emits `TransactionFeePaid` with the fee charged, tip included. The report writes:
- `transfer` rows for that movement, with `kind` `fee_withdraw` and `fee_refund`
- a `fee` row per extrinsic: `actual_fee` in plancks (1 DOT = 10^10), the tip, and the extrinsic's events

No refund comes back when the extrinsic reaps the account, as in the first T2 run. The reconciliation counts the `transfer` rows, not the `fee` rows, so the fee is not counted twice.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | `Balances` or `Assets` event that moved the wallet's DOT or a listed asset. DOT `kind`: `transfer`, `fee_withdraw`, `fee_refund`, `deposit`, `withdraw`, `minted`, `burned`, `dust_lost`, `slashed`, `reserve_repatriated`, `transfer_on_hold`, `transfer_and_hold`, `burned_held`, `restored`, `suspended`. Asset `kind`: `transfer`, `transfer_approved`, `mint`, `burn`, `deposit`, `withdraw`. Each row carries `tx_hash`, `extrinsic_index`, `event_index`, `event`, and `counterparty` |
| `fee` | Extrinsic the wallet paid for: `fee_base_units` in plancks, the tip, and the extrinsic's events |
| `supply` | Event in the asset report that changed the supply: `kind` `mint`, `burn`, `deposit`, or `withdraw`, with `account` |
| `admin` | Wallet report: `proxy_added` and `proxy_removed` (with `permission`, the proxy type, and `delay`); `account_frozen`, `account_blocked`, and `account_thawed` for an asset (with `previous` and `status`); `asset_owner_added`, `asset_issuer_removed`, and so on for asset roles. Asset report: `owner_changed`, `issuer_changed`, `admin_changed`, `freezer_changed` (with `previous`), and `asset_frozen`, `asset_thawed`, or another status change |
| `unexplained` | Block where a balance or supply changed by more than its events account for. The note lists the block's events for the asset |
| `status` | Wallet report: at the window's last block, whether the account exists, the heights where it was reaped, the nonce, free, reserved, and frozen DOT, the proxies, and per asset the balance, status, and roles held. Asset report: supply at both ends, status, and role holders |

## Reconciliation

Stderr prints, per asset, the wallet's balance change over the window against the rows found, read at the block before the window and at its last block. It also prints the nonce change against the `fee` rows (`not compared` where the account was reaped), the blocks that changed the wallet, and the `admin` actions found. The asset report prints the supply change against minted, burnt, deposited, and withdrawn.

The rows come from the chain's own event record, so a mismatch means the search missed a block, or an event the report does not map (`Balances.BalanceSet`, for example). The report warns when the wallet has proxies, the one case where its balance can fall without its nonce rising.

## What this covers

| Requirement | On Polkadot Asset Hub |
|---|---|
| R1, from 2026-01-01 | `--start` default. The first block of 2026 is 11038854 at exactly `2026-01-01T00:00:00`; block 11038853 is at `2025-12-31T23:59:54` (probe). T1b and T6 ran from block 11038854 |
| R2, all in and out transactions, no block scan | State search keyed to the wallet, then the events of each block found. T2 found an outgoing DOT transfer and an incoming one 21 blocks later; T3 found an incoming USDT transfer in a wallet with 60 extrinsics of its own |
| R3, fee per transaction | `fee` rows from `TransactionFeePaid`, per extrinsic hash. T2: 0.0009255301 DOT on extrinsic `0xe35b19f5…40de2` |
| R6 mint, R8 burn | Asset report: `supply` rows for every `Assets.Issued` and `Assets.Burned`, plus runtime `Deposited` and `Withdrawn`, checked against the supply change. T1b: 103 USDT and 78 USDC mints, 109 USDT and 83 USDC burns in 2026, reconciled to the base unit. Wallet report: `mint` and `burn` rows where they reach the wallet. USDT's mints in 2026 went to other accounts, so T6 (the issuer) has none |
| R7 owner change | Asset report: owner, issuer, admin, and freezer changes read from state; T1b found none for USDT or USDC in 2026, and T6 confirmed USDT's issuer held all four roles at the end of the window. Wallet report: proxies added or removed (a proxy of type `Any` is control of the account), and asset roles gained or lost; T4 found an `Any` proxy replaced by another in one extrinsic |
| R9 freeze | Wallet report: `account_frozen` and `account_thawed` from the holder's `Assets.Account` status, read from state, so a freeze with no balance change is still seen. Asset report: `asset_frozen` and `asset_thawed` for the whole asset; T5B found one. No USDT or USDC holder is frozen on 2026-12-09. Across every asset, 281 holders are Frozen; the 40 of DED, 10 of MPC, and 231 of DON read were set before 2026 |
| R10 blacklist | `account_blocked`: the Assets pallet's `Blocked` status, which stops the account sending and receiving. T5 found one in 2026, with its event and extrinsic. No USDT or USDC holder is blocked on 2026-12-09 |
| R13 Streams | Quicknode Streams does not support Polkadot, so no Stream can be built. This RPC report gives the same rows without scanning blocks |
| R14 public wallets | Every test uses accounts found onchain |

USDT's four roles are all held by `0xd8e5d105e214d8c57e5819fb6d820883f44a617a78a7a6237cb9627ec73a26d2` (`15uPcYeUE2XaMiMJuR6W7QGW2LsLdKXX7F3PxKG8gcizPh3X`). USDC's are held by four different accounts (probe, 2026-12-08).

## Limits

- **Proxies and multisigs:** a proxy or multisig can move the wallet's balance without its nonce rising. A change that reverses between two reads is then missed. The report warns when the wallet has proxies, and the reconciliation shows it.
- **Actions a wallet takes for others:** the wallet report finds blocks where the wallet's own state changed. An account that acts on other accounts without its own balance, nonce, proxies, or roles changing makes no row in its report. USDT's issuer is one: its nonce was 0 at the end of 2026, so it signed nothing directly (a multisig account, for example, never signs), and its 2026 mints went to other accounts. Those mints are in the asset report (T1b), which is the place to follow an issuer's actions.
- **Reaped and re-created accounts:** reaping resets the nonce to 0. An account reaped and funded back to the same balance between two reads would look unchanged. The balance or nonce would have to match exactly, which is unlikely, but the search cannot rule it out.
- **Freezes of other holders:** the asset report sees asset-wide freezes and role changes. A freeze of one holder changes only that holder's state, so it is seen in that holder's wallet report, not in the asset report. A list of every holder frozen in the window needs a block scan, which Quicknode Streams cannot do for Polkadot. The `freezes` finder lists every holder frozen or blocked now, from current state; a holder frozen and thawed again inside the window is not in that list.
- **Asset symbols:** symbols are not unique. Assets 1984 and 50000545 are both called `USDt`; only 1984 is Tether's. Rows carry the asset ID.
- **Supply changes that reverse:** the asset report finds blocks where supply, roles, or status differ from the block before. A mint and an equal burn in the same block leave the supply unchanged, so that block is not found.
- **Unmapped events:** `Balances.BalanceSet` (a root call) and asset events other than those listed make `unexplained` rows, not `transfer` rows.
- **Fees in other assets:** `AssetTxFeePaid` rows are written but not tested.
- **Busy wallets:** each block that changes the wallet costs a few requests. A wallet that transacts in most blocks over a long window makes a long run.
- **Read timeouts:** the script retries rate limits and server errors, not timeouts. A request that times out stops the run.

## Tests

Every test runs on public accounts. Run from the repository root.

```
export QN_DOT_URL='<Polkadot HTTP Provider URL>'
mkdir -p out
```

**Endpoint check.** Every line should start `OK`, ending `# 0 checks failed`:

```
python3 polkadot/dot-probe.py | tee out/dot_probe.log
```

**T1: DOT, USDT, and USDC supply and roles** over 7 days:

```
python3 polkadot/dot-report.py --supply-assets dot,1984,1337 --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/dot_t1_supply.jsonl 2> out/dot_t1_supply.log
```

**T1b: USDT and USDC supply changes (R6, R8) over all of 2026.** T1's week had none. This searches each asset's supply and roles from 2026-01-01 to the head:

```
python3 polkadot/dot-report.py --supply-assets 1984,1337 > out/dot_t1b_supply_2026.jsonl 2> out/dot_t1b_supply_2026.log
```

**Finding T2 and T3 accounts.** This reads the events of the last 300 blocks (about 10 minutes of chain) and writes `out/dot_test_wallets.env`:
- **T2:** an account with no proxies that signed a DOT transfer, paid its fee, and still exists afterwards, so its nonce rose. It skips accounts their transfer reaped, and says so
- **T3:** an account that received USDT, or USDC if no USDT moved

```
python3 polkadot/dot-find-tests.py transfers > out/dot_test_wallets.env
cat out/dot_test_wallets.env
source out/dot_test_wallets.env
```

**T2: a wallet that sends DOT,** 100 blocks either side of the transfer:

```
python3 polkadot/dot-report.py --address "$T2" --start-height $((T2_H - 100)) --end-height $((T2_H + 100)) > out/dot_t2_wallet.jsonl 2> out/dot_t2_wallet.log
```

**T3: an incoming USDT transfer,** one block either side:

```
python3 polkadot/dot-report.py --address "$T3" --assets "$T3_ASSET" --start-height $((T3_H - 1)) --end-height $((T3_H + 1)) > out/dot_t3_asset.jsonl 2> out/dot_t3_asset.log
echo "T3 expected: in $T3_AMOUNT from $T3_FROM"
```

**Finding a T4 account.** This reads the events of the last 3,000 blocks (about 2 hours of chain; about 6,000 requests) and writes `out/dot_admin_tests.env`: a proxy added or removed, checked against `Proxy.Proxies` before and after. If T4 is missing, run it again with `--blocks 10000`.

```
python3 polkadot/dot-find-tests.py admin > out/dot_admin_tests.env
cat out/dot_admin_tests.env
source out/dot_admin_tests.env
```

**T4: a proxy change (R7),** one block either side:

```
python3 polkadot/dot-report.py --address "$T4" --start-height $((T4_H - 1)) --end-height $((T4_H + 1)) > out/dot_t4_proxy.jsonl 2> out/dot_t4_proxy.log
echo "T4 expected: $T4_EXPECT $T4_DELEGATE ($T4_N proxy event(s))"
grep '"record": "admin"' out/dot_t4_proxy.jsonl | python3 -c 'import json,sys; [print("T4 got:     ", r["action"], r["subject"], r["permission"], "event", r["event"], r["tx_hash"]) for r in map(json.loads, sys.stdin)]'
```

**Finding T5 and T5B (R9, R10).** This reads the current `Assets.Account` entry of every holder of every asset on Asset Hub (1,661,760 on 2026-12-09) and every `Assets.Asset` entry, and writes `out/dot_freeze_tests.env`:
- **T5:** a holder whose status is Frozen or Blocked now, and the block where that status was set, from a binary search of the holder's status. It takes a 2026 change where there is one
- **T5B:** an asset whose status is Frozen now, and the block where it was frozen. Where none was frozen in 2026, it searches back to the earliest block with state and sets `T5B_BEFORE_2026=1`: outside R1, but it tests the same row

It reads up to `--holder-pages` pages of 1,000 entries and says so if it stops before the end. The run on 2026-12-09 needed 1,662 pages.

```
python3 polkadot/dot-find-tests.py freezes --holder-pages 3000 > out/dot_freeze_tests.env
cat out/dot_freeze_tests.env
source out/dot_freeze_tests.env
```

**T5: a holder frozen or blocked (R9, R10),** two blocks either side of the change:

```
python3 polkadot/dot-report.py --address "$T5" --assets "$T5_ASSET" --start-height $((T5_H - 2)) --end-height $((T5_H + 2)) > out/dot_t5_freeze.jsonl 2> out/dot_t5_freeze.log
echo "T5 expected: $T5_EXPECT (before 2026: $T5_BEFORE_2026)"
grep -E '"record": "(admin|status)"' out/dot_t5_freeze.jsonl
```

**T5B: an asset frozen (R9),** two blocks either side:

```
python3 polkadot/dot-report.py --supply-assets "$T5B_ASSET" --start-height $((T5B_H - 2)) --end-height $((T5B_H + 2)) > out/dot_t5b_asset_frozen.jsonl 2> out/dot_t5b_asset_frozen.log
echo "T5B before 2026: $T5B_BEFORE_2026"
grep '"record": "admin"' out/dot_t5b_asset_frozen.jsonl
```

**T6: USDT's issuer over all of 2026 (R1, R7).** The account that holds all four USDT roles, from the default start of 2026-01-01 to the head. This is the long-window test:

```
time python3 polkadot/dot-report.py --address 0xd8e5d105e214d8c57e5819fb6d820883f44a617a78a7a6237cb9627ec73a26d2 --assets 1984 > out/dot_t6_usdt_issuer.jsonl 2> out/dot_t6_usdt_issuer.log
```

Checks:

```
grep -H -E "MISMATCH|Traceback|Error|Set QN_DOT_URL" out/dot_t*.log
grep -H -E "\-> |admin|supply |blocks changed|warning" out/dot_t*.log
for f in out/dot_t*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
grep -h '"record": "transfer"' out/dot_t2_wallet.jsonl out/dot_t3_asset.jsonl | python3 -c 'import json,sys; [print(r["height"], r["kind"], r["direction"], r["amount"], r["symbol"], r["counterparty"], r["tx_hash"]) for r in map(json.loads, sys.stdin)]'
grep -h '"record": "supply"' out/dot_t1b_supply_2026.jsonl | python3 -c 'import collections,json,sys; c = collections.Counter((r["symbol"], r["kind"]) for r in map(json.loads, sys.stdin)); [print(k, v) for k, v in sorted(c.items())]'
```

The first `grep` prints nothing when every check passed. The proxy warning is expected on T4: the wallet has proxies.

| Test | Passes when |
|---|---|
| Endpoint check | Every line `OK`; `# 0 checks failed` |
| T1 | Three `status` rows: DOT total issuance at both ends, and USDT and USDC supply with roles. USDT and USDC `-> OK` on the supply line, a `supply` row for each supply change, no `unexplained` rows |
| T1b | USDT and USDC `-> OK` on the supply line; a `supply` row for each event that changed the supply, with `account` filled in and `tx_hash` filled in except for events outside an extrinsic; no `unexplained` rows. A role change in 2026 shows as an `admin` row |
| T2 | DOT `OK`, nonce `OK`; `transfer` rows with `kind` `transfer` and `fee_withdraw` (plus `fee_refund` where part of the fee came back), each with a `tx_hash`; one `fee` row per nonce step, its `events` list holding only that extrinsic's events |
| T3 | One `transfer` row `in`, `kind` `transfer`, `asset` `T3_ASSET`, `amount_base_units` `T3_AMOUNT`, `counterparty` `T3_FROM`, with a `tx_hash`; the asset `OK`; no `unexplained` rows |
| T4 | As many `admin` rows as `T4_N`, one with `action` `T4_EXPECT` and `subject` `T4_DELEGATE`, each with its event and `tx_hash` filled in; DOT `OK`, nonce `OK` |
| T5 | One `admin` row with `action` `T5_EXPECT` for `T5_ASSET`, `previous` and `status` matching the finder's check, its event (`Assets.Frozen` or `Assets.Blocked`), and a `tx_hash`; the `status` row shows the same status |
| T5B | An `admin` row with `action` `asset_frozen`, `previous` `Live`, `status` `Frozen`, its event (`Assets.AssetFrozen`), and a `tx_hash`; supply `-> OK` |
| T6 | USDT `OK`, DOT `OK`, nonce `OK`; no `unexplained` rows; the `status` row lists `owner`, `issuer`, `admin`, and `freezer` under asset 1984. A role change in 2026 shows as an `admin` row |

### Results

All runs on 2026-12-08 and 2026-12-09.

| Test | Input | Result |
|---|---|---|
| Endpoint check | Asset Hub via the token in the path | Passed, 0 checks failed. Chain `Polkadot Asset Hub`, spec 2007000. First block of 2026: 11038854. `TransactionFeePaid` decoded with `actual_fee` and `tip`. Events at the first block of 2026 decoded under spec 2000003. Declared: `Balances` Transfer, Withdraw, Deposit, Minted, Burned; `Assets` Issued, Burned, Transferred, OwnerChanged, TeamChanged, Frozen, Thawed, AssetFrozen, AssetThawed, Blocked; `Proxy` ProxyAdded, ProxyRemoved. USDT supply 77,998,622.058218, USDC 350,019,956.319824, both Live |
| T1 | `dot,1984,1337`, 2026-11-30 to 2026-12-07 (heights 23779561 to 24075061) | Passed. DOT total issuance 1,714,438,826.37 at height 23779560 and 1,715,510,666.09 at height 24075061: a rise of 1,071,839.72 DOT. USDT and USDC supply unchanged (77,998,622.058218 and 350,019,956.319824); 0 blocks changed either; `-> OK` |
| T1b | `1984,1337`, 2026-01-01 to the head (heights 11038854 to 24164524) | Passed on the second run. USDT: 109 blocks changed the supply, which fell 0.575393 (77,998,622.633611 to 77,998,622.058218): minted 17,879.401682, burnt 17,884.718615, deposited 4.969857, withdrawn 0.228317 `-> OK`. USDC: 83 blocks, a fall of 1.124454 (350,019,957.444278 to 350,019,956.319824): minted 25,356.652326, burnt 25,361.630344, deposited 4.067706, withdrawn 0.214142 `-> OK`. 0 `unexplained` rows. `supply` rows: USDT 103 mint, 109 burn, 305 deposit, 96 withdraw; USDC 78 mint, 83 burn, 235 deposit, 79 withdraw. No role or status change on either asset in 2026. The first run counted only `Issued` and `Burned` and left 190 `unexplained` rows: every one was a block with `Assets.Deposited` and `Assets.Withdrawn`, which change the supply too. Rows from events outside an extrinsic (cross-chain messages processed at block start, for example at 11104661) have `tx_hash` null |
| T2 | `163KHWFRr1xcjkm43Nr7sL4RKXx3nSihQFqWRtWWF7JW2HBX`, heights 24162125 to 24162325 | Passed. 2 blocks changed the wallet; it paid for 1 extrinsic. DOT `OK`: a change of -263.2314913001 DOT, all explained by a `transfer` of 263.23156577 DOT out to `164FWZsA84eqyTt3hgnAFBMhtuHDBkuQPnHXv2p2RZJkC4iU`, a `fee_withdraw` of 0.0009255301 DOT (both extrinsic `0xe35b19f503cef39a21e6c1786d4e63ab8508350277fd4e9b1d8eb5ce74840de2`), and a `transfer` of 0.001 DOT in at 24162246 from `1eSzT2SBxWDxnHFbmscvrvUBWVxbjBE4JBaz1t7MoTAC4iU`. Nonce `OK` (14906 to 14907, 1 `fee` row). The first T2 run, on a wallet its own transfer reaped, found the reaping case and the missing extrinsic hashes, both fixed |
| T3 | `15AsiqbLvFiHzUNGYWyRjdDsmAEJBkeaNExndCwvwkTsmvRQ`, `--assets 1984`, heights 24162483 to 24162485 | Passed. One `transfer` row: `in`, `transfer`, 1,307.542986 USDt from `1ZbwPNWg53WG29t5nc31xi6XztMkcNh3Gxx5PPfDXJ8iSEX` at 24162484, extrinsic `0xdc2a623dce235e458513b2f7eaeed427415682de24dae4dfb47c49ef1b5cb597`, matching the finder's balance read before and after (17,563.859042 to 18,871.402028 USDt). USDt `OK`, DOT `OK`, nonce `OK` (the wallet signed nothing) |
| T4 | `13CAFrMmwRv8nBZEdz2DLKPsfkG38Go28rqxRbvMnufxxe58`, heights 24162373 to 24162375 | Passed. Two `admin` rows from one extrinsic, `0x2443d11aad1c6e674db559be0f6347574d521c2eb253824b40f17e897eb76439`: `proxy_added` `1687V4tVhkaVHsV7rfRX4sqnkXZ4zXvoBMTL1espejRVYpzk` (`Any`, event `Proxy.ProxyAdded`) and `proxy_removed` `15dgCM7Sweuvoy8iB6dtvP2jeqVhHneUMwYBsVG63JnSHnVa` (`Any`, event `Proxy.ProxyRemoved`): one full-control proxy replaced by another. This matches the finder's count of 2 proxy events and its read of `Proxy.Proxies` (absent at 24162373, present at 24162374). DOT `OK` (no change), nonce `OK` (no change): the wallet did not sign the extrinsic, another account did, and the `admin` rows come from state either way. The proxy warning appeared, as expected. A second finder run the next day found the same wallet rotating its proxy again at 24185397 |
| T5 finder | `freezes --holder-pages 3000` | Read all 1,661,760 asset accounts on Asset Hub: 283 are Frozen or Blocked. Frozen: DED (asset 30) 40, MPC (50000103) 10, DON (50000111) 231. Blocked: lish (669) 1, and the `USDt`-named asset 50000545 (not Tether's USDT) 1. None of USDT 1984 or USDC 1337. 3 assets are Frozen as a whole: OF2 (50000291), GGI (1313), and yam (50000165), none of them frozen in 2026. An earlier run with `admin --holder-pages 300` read all 14,094 USDT and all 82,297 USDC holders: every one `Liquid`. An earlier `freezes` run stopped at 1,000,000 accounts and checked 20 DED holders, all frozen before 2026; with only that, T5 passed in its status-only form (the `status` row showed `Frozen`, with no `admin` row) |
| T5 | `13QzCkqiSrcW1dZgGHEzX92U5e2osVH6tSBHMqHpEe1GF5Gd`, `--assets 50000545`, heights 20165066 to 20165070 | Passed, in 2026 (R10). One `admin` row: `account_blocked`, `previous` `Liquid`, `status` `Blocked`, event `Assets.Blocked`, extrinsic `0xe6b0df37496a6d65648e0e9f18216ad5b6b231cc5fe61854162e29c6938ddff7`, at 20165068 on 2026-09-02T04:12:00, matching the finder's read (Liquid at 20165067, Blocked at 20165068). In the same block the account received 10000000 base units of the asset: asset `OK`, DOT `OK`, nonce `OK` (no change: another account signed). The `status` row shows `Blocked` |
| T5B | `--supply-assets 50000291` (OF2), heights 9563520 to 9563524 | Passed, before 2026 (outside R1; it tests the row). One `admin` row: `asset_frozen`, `previous` `Live`, `status` `Frozen`, event `Assets.AssetFrozen`, extrinsic `0x184e926c74c812fa7e596f88be5e29e9917ef57e16a36f029b4493b0cf134740`, at 9563522 on 2025-08-26T12:54:06, matching the finder's read. Supply unchanged at 2000000000 base units, `-> OK` |
| T6 | `0xd8e5d105e214d8c57e5819fb6d820883f44a617a78a7a6237cb9627ec73a26d2` (`15uPcYeUE2XaMiMJuR6W7QGW2LsLdKXX7F3PxKG8gcizPh3X`), `--assets 1984`, 2026-01-01 to the head (heights 11038854 to 24187853) | Passed in 10.6 seconds. 0 blocks changed the wallet in 2026: DOT `OK`, USDt `OK`, nonce `OK` (0 at both ends). The `status` row shows the account still holds all four USDT roles (`owner`, `issuer`, `admin`, `freezer`), 38.195787 USDt (`Liquid`), 1.5 DOT free and 100.20082 DOT reserved, and no proxies. A nonce of 0 means the account has never signed an extrinsic itself, so its role actions, such as the 103 USDT mints in T1b, reach the chain through another origin and appear in the asset report, not in this wallet's report |
