# Solana wallet and token report

The wallet and token report for Solana, in the same row format as the Aptos, Ethereum, and BNB Smart Chain reports:
- **Wallet report:** for one wallet and a time window, every SOL and token movement in or out of the wallet, the fee of each transaction, and every freeze, thaw, authority change, and pause touching its token accounts.
- **Supply report:** for each mint, every mint and burn, and every authority change, freeze, thaw, and pause.

| File | Approach |
|---|---|
| `solana-report.py` | Quicknode RPC. Finds one wallet's or mint's activity from its signature lists, without scanning blocks. |

Status: all four tests passed on 2026-12-07; the Results table below has the details. T2 ran before the supply report read the authorities' lists. Not yet tested: a frozen wallet and an authority change, since neither happened in the test week.

## Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode Solana mainnet endpoint. `getSignaturesForAddress` and `getTransaction` need full history for windows older than the node's local ledger.

## Run

```
export QN_SOLANA_URL=https://<name>.solana-mainnet.quiknode.pro/<token>/
python solana/solana-report.py --address <wallet> [--start ISO] [--end ISO] > sol_wallet.jsonl 2> sol_wallet.log
python solana/solana-report.py --supply-mints <mint>,<mint> [--start ISO] [--end ISO] [--max-txs N] > sol_supply.jsonl 2> sol_supply.log
```

- `--start` defaults to `2026-01-01T00:00:00Z`. Without `--end`, the window runs to the latest finalized slot.
- `--start-slot` and `--end-slot` set the window by slot instead. Use them to cover exactly the slots a stream delivers.
- `--token-accounts` adds token accounts of the wallet to search. The script already finds every one the wallet holds now and every one its transactions show it owning; this is for an account someone else closed with a close authority.
- `--max-txs` caps the transactions read per signature list in the supply report (default 2,000).
- Every address must be base58 and 32 bytes. Anything else stops the run before any request.

## How the wallet report finds activity

1. **Transactions naming the wallet:** `getSignaturesForAddress` on the wallet, paged back to the window's start.
2. **Transactions naming its token accounts:** a transfer into an existing token account names that account, not its owner, so the wallet's own list misses it. The script lists the wallet's token accounts under both the Token and Token-2022 programs (`getTokenAccountsByOwner`), adds every token account its transactions show it owning (which covers accounts closed in the window), and pages each account's own signature list.
3. **Each transaction in full:** `getTransaction` with `jsonParsed`, which gives every instruction, inner instructions included, and every account's SOL and token balance before and after. The script asks for transaction version 1, and for a newer one where the node names it. A transaction it still cannot read is skipped and counted on stderr.

## How the supply report finds activity

A mint's own signature list is mostly transfers, because `transferChecked` names the mint. In T1, PYUSD's 2,000 newest transactions reached back only about 75 minutes into a 7-day window. So the supply report reads the lists of the mint's authorities first. Solana requires each authority to sign the actions it controls, so its list holds all of them, and these lists are short.

| Action | List that holds every one |
|---|---|
| `mintTo` | Mint authority |
| `freezeAccount`, `thawAccount` | Freeze authority |
| `setAuthority` on the mint | The authority being changed |
| Token-2022 `pause`, `resume` | Pause authority |
| Burn by the Token-2022 permanent delegate | Permanent delegate |
| Burn by a holder | Only the mint's own list |

The authorities are the ones the mint has now (`getAccountInfo`). An address holding several roles is read once, and stderr labels it with each role: PYUSD's `2apBGMsS6ti9RyF5TwQTDswXBWskiJP2LD4cUEDqYJjk` is both freeze authority and permanent delegate. Where a `setAuthority` row shows a change in the window, the script also reads the previous and the later authority's lists. Each list stops at `--max-txs`. Stderr prints every list with its count and either `complete` or `INCOMPLETE`, followed by the slot and time it reached back to. Then it prints two lines per mint:
- **Mints, freezes, thaws, authority changes, pauses, and delegate burns:** `complete` when every authority's list is.
- **Burns by holders:** `complete` only when the mint's own list is. Otherwise only the burns in its covered range are listed; use Streams for those mints.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | SOL or token movement in or out of the wallet. `kind` is `transfer`, `mint`, or `burn`. `via` is `instruction` for a parsed instruction (its position in `instruction`, `i` or `i.j` for an inner one), or `balance_delta` for the rest of a balance change no parsed instruction explains |
| `fee` | Transaction the wallet paid for or moved something in: `fee_lamports`, the base and priority parts, the burnt half of the base fee, compute units, and `payer` (the first account key) |
| `admin` | Freeze or thaw of one of the wallet's token accounts, authority change on one of them or naming the wallet as old or new authority, or Token-2022 pause or resume of a mint it holds. In the supply report, any of these on the mint |
| `status` | SOL balance, and per token account: balance, `holder_frozen`, and the mint's supply, decimals, mint and freeze authorities, and Token-2022 extensions. As of `status_slot`, the latest slot, since Solana RPC serves account state only there |
| `supply` | Supply report: `mintTo` or burn of the mint, with the token account and its owner. `discovered_by` names the list that found it, such as `mint_authority_signature` or `mint_signature` |

Every row carries `tx_version` (`legacy`, 0, or 1).

SOL movements come from System program transfers and account creations, stake and vote withdrawals, and token account closures, where the closed account's lamports go to the closure's destination. Token movements come from the Token and Token-2022 `transfer`, `transferChecked`, `transferCheckedWithFee`, `mintTo`, and `burn` instructions, checked or not.

Where a program moved SOL or tokens through an instruction the script does not parse, the `balance_delta` row carries the rest. Examples are a program closing an account it owns and returning the rent, a Token-2022 transfer fee withheld at the destination, and `syncNative` after wrapping SOL. So a transaction's rows always add up to the wallet's balance changes in it.

For SOL, a `balance_delta` row's counterparty is inferred from the transaction's balances:
- **One match:** the one other account whose balance moved by the opposite amount. The fee payer's change counts without the fee.
- **Several:** where no single account matches but the accounts that moved the opposite way add up to it, one row per account.
- **Otherwise:** one row with a null counterparty. This happens where the paying account also moved SOL for other reasons in the same transaction, as in a swap.

Token `balance_delta` rows keep a null counterparty.

## Reconciliation

Solana RPC cannot read a balance at a past slot. But every transaction records each account's balance before and after it. So for the wallet, and for each token account, the script walks that account's own signature list in order and checks that each transaction's balance before equals the previous one's balance after. A break means the list left out a transaction.

Stderr prints, per asset:
- **Balance change:** from the first balance in the window to the last, against the rows found.
- **Breaks:** the number of breaks, with the first few listed.
- **`OK` or `MISMATCH`:** `OK` needs no breaks and equal totals.

Where the window runs to the latest slot, stderr also checks the last balance in the window against the balance now.

## What this covers

| Requirement | On Solana |
|---|---|
| R1, from 2026-01-01 | `--start` default |
| R2, all in and out transactions, no block scan | Signature lists of the wallet and its token accounts |
| R3, fee per transaction | `fee` rows from `meta.fee` |
| R6 mint | `transfer` rows with `kind` `mint`; `supply` rows from the mint authority's list |
| R7 owner change | `admin` rows for `setAuthority`: account owner, close authority, mint and freeze authority |
| R8 burn | `transfer` rows with `kind` `burn`; `supply` rows. Holder burns on a busy mint need Streams |
| R9 freeze | `admin` rows for `freezeAccount` and `thawAccount` from the freeze authority's list; `holder_frozen` in `status` |
| R10 blacklist | SPL tokens have no blacklist; issuers freeze token accounts instead (R9). Token-2022 pause is reported |

## Limits

- **Current state only:** `status` rows are as of the latest slot, not the window's end.
- **Holder burns on busy mints:** only the mint's own list has them, and it stops at `--max-txs`. Stderr says how far back it reached. Use Streams for those mints.
- **Authority changes before the current authority:** the script knows the authorities a mint has now. A change in the window names the old authority and the mint as accounts; the new authority is only in the instruction's data. So the change itself is found in the old authority's list, which the script reads only once it has seen the change in another list. Where the mint's own list stopped before the change, a change and the earlier authority's actions can be missed.
- **Old windows:** signature lists page back from the newest transaction, so a window far in the past pages through everything after it. T2 (one hour, two days back) took long for this reason.
- **Token symbols:** `symbol` is null. Solana keeps token names in Metaplex metadata accounts or the Token-2022 metadata extension, which the script does not read into rows. The supply report's `status` row shows the extension where a mint has it.

## Tests

Every test runs on public addresses. Run from the repository root.

```
export QN_SOLANA_URL=https://<name>.solana-mainnet.quiknode.pro/<token>/
mkdir -p out
```

**T1: Token-2022 supply.** PYUSD (`2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo`) over 7 days. Its own list stops at 2,000 transactions, but its authorities' lists cover the week:

```
python solana/solana-report.py --supply-mints 2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/sol_t1_pyusd.jsonl 2> out/sol_t1_pyusd.log
```

**T2: busy mint cap.** USDC (`EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`) over one hour. The mint's own list should stop at `--max-txs` and say `INCOMPLETE`:

```
python solana/solana-report.py --supply-mints EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v --start 2026-12-06T00:00:00Z --end 2026-12-06T01:00:00Z > out/sol_t2_usdc.jsonl 2> out/sol_t2_usdc.log
```

**T3: wallets.** Take an owner from T1: a `supply` row's `account` (a wallet PYUSD was minted to or burned from) and, if T1 found one, a freeze `admin` row's `subject`. Run each over the same 7 days:

```
python solana/solana-report.py --address <owner> --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/sol_t3_1.jsonl 2> out/sol_t3_1.log
```

**T4: open window.** Rerun one T3 wallet without `--end`, so stderr also checks the last balances against the balances now.

Checks:

```
grep -H -E "MISMATCH|break:|warning|Traceback|error" out/sol_*.log
grep -H -E "\-> (OK|MISMATCH)|INCOMPLETE|complete" out/sol_*.log
for f in out/sol_*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
grep -c '"via": "balance_delta"' out/sol_t3_1.jsonl
grep '"via": "balance_delta"' out/sol_t3_1.jsonl | grep '"asset": "native"' | grep -c '"counterparty": null'
```

| Test | Passes when |
|---|---|
| T1 | Every authority list says `complete`, and stderr says `mints, freezes, thaws, authority changes, pauses, and delegate burns: complete`. The mint's own list says `INCOMPLETE` with the slot and time it reached back to. There's a `supply` row for each mint in the week, a `status` row with PYUSD's Token-2022 extensions, and no `warning` lines |
| T2 | The mint's own list says `INCOMPLETE: stopped at --max-txs 2000`. The authority lists say `complete` |
| T3 | SOL and each token say `OK` with 0 breaks. The T1 burn or mint shows as a `transfer` row with `kind` `burn` or `mint`. Few or no SOL `balance_delta` rows have a null counterparty. A frozen wallet has a `frozen` `admin` row and `holder_frozen` true |
| T4 | No `a transaction after the last one listed` warning |

### Results

All runs on 2026-12-07.

| Test | Input | Result |
|---|---|---|
| T1 | PYUSD, 2026-11-30 to 2026-12-07 | Passed. 2,113 transactions from 3 lists: mint authority `DRXA1H9SjZPyPCEeuAWpfwk8GqVW6dZsKFAtdfpFwApX`, 113 (complete); freeze authority and permanent delegate `2apBGMsS6ti9RyF5TwQTDswXBWskiJP2LD4cUEDqYJjk`, 0 (complete); the mint's own list, 2,000 (`INCOMPLETE`, back to slot 478354842, 2026-12-06 22:44:37 UTC). 113 mints totalling 158,278,805.844645 PYUSD, all found by the mint authority's list. 1 holder burn in the covered range: 142,982.382880 PYUSD by `C6ZEfPoUHrdrpZ1ZUqg4isy71GN3BPqpB4XsPbzA2f3y`. No freezes, authority changes, or delegate burns |
| T2 | USDC, 2026-12-06 00:00 to 01:00 | Passed, before the authority lists were added: `INCOMPLETE: stopped at --max-txs 2000` |
| T3 | Wallet `C6ZEfPoUHrdrpZ1ZUqg4isy71GN3BPqpB4XsPbzA2f3y`, 2026-11-30 to 2026-12-07 | Passed. 741 transactions (645 naming the wallet, 647 naming its 22 token accounts). SOL and all 22 token accounts `OK` with 0 breaks. The T1 burn is a `transfer` row with `kind` `burn`. 98 `balance_delta` rows; 13 SOL ones have a null counterparty. The scheduled 2,824,480-lamport receipts name `56mSzMvoB1KoBWGR9wwsnFqJG353ZSD2WutTKdRtKVA`. The wallet had no freezes, so the frozen-wallet case is untested |
| T4 | Same wallet, from 2026-11-30, no end | Passed. 23 `OK`, no breaks, and no balance changed after the last transaction listed |
