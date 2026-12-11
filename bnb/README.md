# BNB Smart Chain wallet and token report

The wallet and token report for BNB Smart Chain, with the checks specific to it:
- **Wallet report:** for each wallet and time window, every asset movement in or out of the wallet, its fees, admin events about it, and its native staking.
- **Token supply report:** for each listed token, every mint, burn, and admin event of the token.
- **Admin state report:** for each listed token, every change in the window of its owner, proxy admin and implementation, paused flag, and the blacklist and freeze flags of listed holders, read from contract state, whether or not the contract logged an event.

| File | Approach |
|---|---|
| `bnb-report.py` | Quicknode RPC. Finds one wallet's or token's activity without scanning the chain, and reads native staking positions. |
| `bnb-admin-state.py` | Quicknode RPC. Follows each token's admin state over the window and finds the blocks where it changed. |
| `bnb-stream-filter.js` | Quicknode Streams filter. Reads every block once and writes the same transfer, fee, supply, admin, and staking rows, plus the calls that can carry an admin change. |
| `bnb-sql-explorer.sql` | Quicknode SQL Explorer queries over indexed BNB Smart Chain tables, for the same transfer, fee, supply, admin, and staking rows. |
| `compare-bnb.py` | Compares the stream's rows with `bnb-report.py`'s and `bnb-admin-state.py`'s over the same blocks, block by block and row by row, after checking that each RPC file is a complete run for the wallet it is paired with. |
| `find-test-wallets.py` | Finds wallets with recent StakeHub activity for the staking tests, and prints the `bnb-report.py` command for each. |

The folder is self-contained. `bnb-report.py` uses the same method, row format, and reconciliations as `evm/evm-report.py`, without the parts that only apply to Ethereum, and `bnb-admin-state.py` matches `evm/evm-admin-state.py`. `bnb-stream-filter.js` and `compare-bnb.py` follow `evm/evm-stream-filter.js` and `evm/compare-evm.py`, with the call checks of the Aptos stream. `bnb-sql-explorer.sql` follows `evm/evm-sql-explorer.sql`.

The first block of 2026 is **73631159**, at 2026-01-01 00:00:00 UTC; block 73631158 is at 2025-12-31 23:59:59 UTC. Start a 2026 stream or SQL query there.

## Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode BNB Smart Chain endpoint with:
  - **archive data:** balances, nonces, staking positions, and contract state are read at past blocks
  - **the debug API:** `debug_traceTransaction` and `debug_traceBlockByNumber` with `callTracer`, for BNB moved in internal calls, including unbonded BNB paid out by staking claims, and for the calls behind each admin state change
  - **`web3_sha3`:** names the `frozen(address)` flag (USD1 and FDUSD style) and the calls behind admin state changes. Without it, those flags are not read

## Run

```
export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
python bnb/bnb-report.py --address 0x... [--start ISO] [--end ISO] [--watch-tokens 0x...,0x...] > bnb_wallet.jsonl
python bnb/bnb-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO] > bnb_supply.jsonl
python bnb/bnb-admin-state.py --tokens 0x...,0x... [--holders 0x...,0x...] [--start ISO] [--end ISO] > bnb_admin_state.jsonl
```

- `--start` defaults to `2026-01-01T00:00:00Z`, which starts the window at block 73631159.
- Without `--end`, the window runs to the latest finalized block. Set `--end` to rerun exactly the same blocks.
- With `--end`, the window stops at the last block before the first block at or after that time.
- `--start-block` and `--end-block` set the window by block number instead, in all three commands. Use them to cover exactly the blocks a stream delivers.
- `--watch-tokens` lists tokens on which the wallet report checks the wallet's freeze or blacklist flag and the token's `paused()` flag, even if the wallet did not move them in the window. USD1 and FDUSD are always checked on mainnet.
- `--log-chunk` sets the blocks per `eth_getLogs` request (default 10,000). The script halves a range the endpoint refuses.
- `--workers` sets the number of concurrent requests (default 8).

`bnb-report.py` checks every address it is given before sending any request:
- Each address in `--address`, `--supply-tokens`, and `--watch-tokens` must be `0x` and 40 hex characters. Anything else, such as a 64-character Aptos address, stops the run with a usage error naming the value, for example `--address: '0x4863…' is not a BNB Smart Chain address (0x and 40 hex characters)`.
- `--address` takes one wallet. Run the script once per wallet.
- An option left with no value, for example `--watch-tokens $TOKENS` with `TOKENS` unset, stops with `expected one argument`.

Both scripts stop if the endpoint is not BNB Smart Chain mainnet (chain id 56) or testnet (97). The options of `bnb-admin-state.py` are covered under Admin state.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | Asset movement in or out of a wallet. `kind` is `transfer`, `mint`, `burn`, or `sent_to_zero`; `via` is `call`, `internal_call`, or `log`. `balance_verified`, `symbol_flags`, and `spam_suspect` are described under Spam and look-alike tokens |
| `fee` | Transaction and wallet that sent it or moved something in it: total fee, gas, effective price, base fee, priority, and blob parts. `payer` is whoever sent the transaction, which for an airdrop is the airdropper |
| `unexplained` | Block whose BNB balance change no row accounts for |
| `admin` | Ownership, proxy admin, upgrade, pause, blacklist, or freeze: the action, the address it applies to (`subject`), and the previous owner or admin. `discovered_by` is `log` for an event, or `state_change` for a flag change found from state with no known event in its block (see How the wallet report finds activity, step 7). A `state_change` row has `view`, `before`, and `after`, and null `tx_hash`, `log_index`, and `tx_from`: the search finds the block, not the transaction |
| `status` | At the window's last block: whether each token checked is paused and whether the wallet is blacklisted or frozen, with the view that answered (`holder_flag_view`); for the StakeHub (`scope` `staking`), whether staking is paused and whether the wallet is on its blacklist; in the supply report, the token's `owner()` |
| `staking` | StakeHub `Delegated`, `Undelegated`, `Redelegated`, or `Claimed` event with the wallet as delegator: the validator, its StakeCredit contract, shares, and BNB amount |
| `stake_status` | Validator the wallet held shares or unbonding BNB with at either end of the window: shares, pooled BNB, and unbonding BNB at the block before the window and at its last block |
| `supply` | Mint, burn, or `sent_to_zero` of a listed token, with the account minted to or burnt from |
| `admin_state` | From `bnb-admin-state.py`: a token's owner, proxy slot, paused flag, or holder flag at both ends of the window, and the number of changes |
| `admin_state_change` | From `bnb-admin-state.py`: each block where one of those values changed, what kind of change it was, and the calls into the token in that block |
| `call` | Stream only: a call that can carry an admin change (see Streams with a filter) |

Every row carries its block hash. Token rows also carry the log index, and BNB rows the trace address. Amounts in base units are strings. Staking rows come after the wallet report's other rows. A complete wallet run always ends with the StakeHub `status` row naming its wallet, and a complete supply run has a `status` row per token; `compare-bnb.py` relies on both.

## How the wallet report finds activity without scanning the chain

1. **Sent transactions.** A binary search on `eth_getTransactionCount` finds every block in which the wallet sent a transaction.
2. **BNB received.** Between its own sends, a plain wallet's BNB balance only rises, so a binary search on `eth_getBalance` finds every block in which it received BNB.
3. **Tokens.** `eth_getLogs` topic filters find every BEP-20, ERC-721, and ERC-1155 transfer naming the wallet, plus WBNB `Deposit` and `Withdrawal`.
4. **Contract and EIP-7702 wallets.** Every transaction in which the wallet's own code emitted an event is included.
5. **Internal BNB.** The script traces the wallet's contract calls, reconciles the BNB balance block by block, and traces a whole block where its transactions fall short. A remaining gap becomes an `unexplained` row.
6. **Admin events.** Blacklists and freezes of the wallet by token issuers or the StakeHub, ownership moving to or from it, and pauses of the tokens it moved.
7. **Admin state.** For each token it moved, for USD1 and FDUSD, and for any `--watch-tokens`, the issuer's blacklist or freeze flag for the wallet and the token's `paused()` flag are read at the block before the window and at its last block. Where a value differs, the script halves the range until it finds each block where it changed. A change with a known event in the same block is already an `admin` row; any other becomes an `admin` row with `discovered_by` `state_change`, and stderr warns. `bnb-admin-state.py` over the same block names the call that made it. The tokens the wallet did not move are included because an issuer can freeze a wallet that holds a token but did not touch it in the window.
8. **Staking.** StakeHub events with the wallet as delegator, and the wallet's position with every registered validator.

## Reconciliation results

Stderr prints one line per asset: the wallet's balance change over the window against the rows found.

| Result | Meaning |
|---|---|
| `OK` | The rows account for the balance change exactly |
| `MISMATCH by n` | The balance moved, but not by what the rows say. Investigate |
| `UNCONFIRMED: balance unchanged ...` | The token's Transfer events name the wallet, but its balance did not move at all. The events moved nothing: the fake-transfer pattern of airdrop spam and address poisoning |
| `balance unreadable` | The token has no working `balanceOf`, which fake tokens often lack |

Rows for any asset that isn't `OK` keep `balance_verified` false.

Stderr also prints each admin state value searched (`# state …`) at both ends of the window and its number of changes, and a `# status at block …` line per token checked.

## What is specific to BNB Smart Chain

### Native staking

Since BEP-294, BNB is staked through the StakeHub system contract (`0x0000000000000000000000000000000000002002`):
- **Delegating** sends BNB to StakeHub, which mints shares of the validator's StakeCredit contract (`st<Validator>`) to the delegator. The shares cannot be transferred. It also mints govBNB (`0x0000000000000000000000000000000000002005`), the non-transferable governance token that tracks staked BNB. Both show as mint `transfer` rows and reconcile like any other token.
- **Undelegating** burns shares and starts an unbonding period, 7 days by default. The BNB stays in the StakeCredit contract until then.
- **Claiming** pays unbonded BNB back to the wallet in an internal call from the StakeCredit contract, which shows as a `transfer` row with `via` `internal_call`.
- **Rewards** raise what each share is worth. No event names the delegator, so a staking wallet's income never appears as a transfer.

Share mints and burns show as `transfer` rows, but they don't show the value of the position or the rewards. So the script reads each validator's StakeCredit contract directly, for every validator registered, not only those with events in the window: a position with no activity still earns rewards. Per validator, that is two reads at each end, plus two more where the wallet holds shares or unbonding BNB.

Stderr then prints two staking reconciliations:
- **Unbonding BNB:** the change in unbonding BNB against undelegated minus claimed. This is exact: each undelegation records its BNB amount and a claim pays out those amounts. A mismatch means a staking event was missed.
- **Rewards accrued:** the change in pooled BNB not explained by delegations and undelegations. This is an estimate. It also absorbs redelegation fees, since `Redelegated` carries the amount after the fee, and rounding in the share exchange rate: a fresh delegation can show rewards of minus a few wei. For a validator's own wallet it includes commission, which StakeCredit mints as shares.

StakeHub also has its own blacklist and pause switch, which stop a wallet from delegating, undelegating, or claiming. The script reports both at the window's end, and `admin` rows include StakeHub `BlackListed` and `UnBlackListed` events about the wallet.

### Fees

BNB Smart Chain does not burn fees per transaction:
- Each block's fees go to the ValidatorSet system contract (`0x0000000000000000000000000000000000001000`) in a system transaction with a zero gas price.
- That contract passes a share to the SystemReward contract and burns a governance-set share to `0x000000000000000000000000000000000000dEaD` (BEP-95). The contract's starting burn ratio is 10%.
- So `burnt_wei` on `fee` rows is null. `base_fee_per_gas` is 0, so the whole fee shows as `priority_wei`.
- Some transactions carry a zero gas price, so their `fee` row shows 0 BNB with the sender as `payer`. In testing, an EIP-7702 wallet sent several. The BNB balance still reconciled, so nothing is missing from the wallet. If a third party paid the gas in a separate transaction, the `fee` row does not name it.

### Tokens

- **WBNB** `Deposit` and `Withdrawal` count as mints and burns, as WETH's do on Ethereum. WBNB keeps tokens sent to the zero address as that address's balance, so those transfers come out as `sent_to_zero`.
- **Binance-Peg tokens** (BSC-USD, USDC, ETH, BTCB) change supply through owner mints and burns, which appear as `Transfer` events from or to the zero address. The supply report checks them against `totalSupply()`. They have no pause, blacklist, or freeze function, so no issuer can freeze a holder of them on BNB Smart Chain.
- **Issuer-frozen stablecoins.** USD1 and FDUSD are issued natively on BNB Smart Chain and can freeze holders, through `frozen(address)`. Both `bnb-report.py` and `bnb-admin-state.py` read it by default, where the endpoint has `web3_sha3`. The wallet report checks both tokens for every wallet, whether or not it moved them in the window. USD1's freeze logs no event the scripts know, so the wallet report finds it from state (step 7).
- **Decimals.** USDT and USDC on BNB Smart Chain use 18 decimals, not 6 as on Ethereum. The script reads `decimals()` from each contract.
- **Pause and blacklist status.** `status` rows are left out where a token has none of the pause or blacklist functions the script knows: `paused()`, and `isBlacklisted`, `isBlackListed`, `isFrozen`, or `frozen`.
- **Not searched:** Tether's Ethereum-only `Issue`, `Redeem`, and `DestroyedBlackFunds` events. BSC-USD is a Binance-Peg token and changes supply through `Transfer` events.

### Spam and look-alike tokens

Fake tokens are common on BNB Smart Chain, and the test wallets received several. They are flagged, not dropped:
- **`spam_suspect`** is true where the token contract names itself as the sender of its own `Transfer`, as mass airdrops do. In testing, the same airdropper (`0x206f85f51e96200aeebffb2bb5f28827ca426347`) sent such transfers to two test wallets, in transactions using about 7.2 million gas each, and neither wallet's balance changed.
- **`symbol_flags`** lists `hidden_characters` where a symbol contains characters that render as nothing (zero-width spaces, U+206F), and `imitates_<SYMBOL>` where the symbol, with those removed, matches USDT, USDC, WBNB, ETH, BTCB, FDUSD, or BNB on a different contract. Other non-ASCII symbols, such as Chinese token names, are not flagged on their own. In testing, a dormant wallet showed forged outgoing transfers of tokens named `B⁯N⁯B` (with U+206F between the letters) to look-alike addresses, although it had sent nothing: address poisoning.
- **The reconciliation** reports these tokens as `UNCONFIRMED` or `balance unreadable`, never `OK`.

### No beacon chain

BNB Smart Chain has no beacon chain withdrawals, so there are no `withdrawal` rows.

## Corner cases carried over from Aptos

The Aptos work surfaced cases that apply to BNB Smart Chain too. This is how each is handled here:

| Case found on Aptos | On BNB Smart Chain |
|---|---|
| An issuer freezes through its own list, with no framework flag and no event the report knows (Tether's USDt) | There is no framework freeze on BNB Smart Chain; each issuer keeps its own flag. USD1's freeze is this case: it logs no event the scripts know. `bnb-report.py` reads `frozen(address)` as well as the other flags, and searches every flag and `paused()` over the window (step 7), so a freeze with an unknown event or none still produces an `admin` row. Confirmed in stream test S2 |
| A wallet frozen for a token it did not move in the window (Aptos `--metadata`) | `bnb-report.py` always checks USD1 and FDUSD, and any `--watch-tokens`, as well as the tokens the wallet moved. Confirmed in stream test S2, where the frozen wallet moved nothing |
| The stream cannot read state, so it records the write behind an admin change (Aptos `state` rows), and the compare script checks each RPC admin change against it | The filter writes `call` rows: non-routine calls into `TOKENS`, and calls whose only argument is a listed wallet. `compare-bnb.py` checks every change found from state, by either script, against them |
| A multisig acts through an owner's transaction (`multisig_address`) | A Safe acts through an owner's or relayer's `execTransaction`. An `admin` row's `tx_from` is that sender; the Safe is the `from` of the stream's `call` row and of `bnb-admin-state.py`'s candidate. A Safe as a wallet is a contract wallet: it gets a `fee` row for each transaction its code emits an event in. In stream test S2, USD1's freeze arrived through an issuer contract (`0xee9b1a09aedaced9dcda74964ea447feb93861c2`) that called USD1, and the stream recorded both calls; `compare-bnb.py` ties both to the freeze. In S3, USD1's upgrade arrived through an intermediate contract too: the `call` row's `from` is that contract, not the transaction's sender |
| A fee paid by someone other than the sender (fee payer) | BNB Smart Chain has no fee-payer field. Sponsored transactions carry a zero gas price and the sponsor pays separately; the `fee` row shows 0 BNB with the sender as `payer` (see Fees) |
| The RPC window must be exactly the stream's blocks | `--start-block` and `--end-block` on `bnb-report.py` and `bnb-admin-state.py` |
| Each delivery records its blocks, so missing blocks show | The filter writes an entry for every block with its hash, parent hash, and payload counts |
| Each movement needs a unique place on chain (`event_index`) | `log_index` for token rows, `trace_address` for BNB rows. Confirmed in stream test S1, where the claim's internal transfer matched at `trace_address` `[0,0,1]` |
| A role holder can look like a frozen wallet in the stream (USD1's `AccessControlState`) | A `call` row lists every wallet its input names, so a role change such as `updateBlacklister(wallet)` names the wallet too. `compare-bnb.py` counts calls naming a change's subject; it does not treat every call naming a wallet as a freeze |

## Admin state: bnb-admin-state.py

An issuer can change a token's owner, pause it, or blacklist or freeze a holder through a function that logs no event, or logs one the reports do not know. A `setOwnerAddress(address)` call is an example. Contract state records the result either way, so this script reads it.

For each token given, at the block before the window and at its last block, it reads:
- `owner()` and `getOwner()` (BEP-20), and any `--owner-getters` functions
- the EIP-1967 admin and implementation slots
- `paused()`
- for each `--holders` address: `isBlacklisted`, `isBlackListed`, `isFrozen`, `frozen` (USD1 and FDUSD), and any `--holder-getters` functions

Where a value differs between the two ends, it halves the range until it finds each block where the value changed. It then traces that block and lists every call into the token that was not reverted, leaving out routine calls such as `transfer`, `transferFrom`, and `approve`. Each call carries its transaction hash, call depth, caller, method ID, full input, and the function name where the signature is known. Names come from `web3_sha3` on the endpoint.

A call whose input contains the address the change is about has `names_subject` true and is listed first: the holder for a holder flag, and the new value for an owner or EIP-1967 slot. The zero address is never matched.

Each `admin_state_change` row has a `kind`:
- `value_changed`: readable on both sides, and changed.
- `contract_created`: `before` is null because the contract was deployed in this block. This is not an admin action. The deployment is a `CREATE`, not a call, so the candidates show only calls made into the new contract in the same block.
- `getter_added`: `before` is null although the contract existed, for example after a proxy upgrade.
- `getter_removed` or `contract_destroyed`: `after` is null.

Stderr prints a line per change under its value: the block, the `kind`, the values before and after, and the first candidate's function name, marked `(names the subject)` where it does.

Options:
- `--owner-getters`: extra owner functions with no arguments, for example `"ownerAddress()"`.
- `--holder-getters`: extra flag functions that take one address and return a bool, for example `"isBlocked(address)"`.
- `--signatures`: extra function signatures used to name the calls found. `setOwnerAddress(address)` is already included.
- `--samples`: extra evenly spaced reads per value (default 0), to catch a value that changes and changes back.
- `--start-block`, `--end-block`: the window by block number, as in `bnb-report.py`.

Signature lists are separated by semicolons, since signatures contain commas. A value the token does not expose is skipped, and stderr says `not present`.

Limits:
- A value that changes and changes back between two reads of the search is not seen. `--samples` narrows the gaps.
- The script finds the block, not the call. Where several non-routine calls into the token share a block, all are listed, with any that name the subject first.
- Owners held in storage with no getter need a getter passed with `--owner-getters`.

## Request volume

BNB Smart Chain produced a block every 0.75 seconds until the Fermi hard fork on January 14, 2026 at 02:30 UTC, and every 0.45 seconds since. At those nominal intervals, January 1 to December 2, 2026 is about 63 million blocks:

| Period | Days | Blocks per day | Blocks |
|---|---|---|---|
| Jan 1 to Jan 14 02:30 UTC | 13.1 | 115,200 | about 1.5 million |
| Jan 14 02:30 UTC to Dec 2 | 321.9 | 192,000 | about 61.8 million |

At 10,000 blocks per `eth_getLogs` request, each log filter takes about 6,300 requests over that window. The wallet report runs:
- 4 filters for token logs
- at least 4 for admin events
- 2 for staking

That's about 63,000 `eth_getLogs` requests per wallet, before balance searches and traces. In testing, a full-year run of one wallet had not finished after several hours. This is the cost the Streams filter removes. For RPC runs over long windows, run wallets in parallel, or raise `--workers` if the endpoint's rate limit allows.

`bnb-admin-state.py`, and the admin state search in `bnb-report.py`, do not grow with the window the same way: about 26 reads find each change over a full year, and a value that did not change costs two reads.

## Streams with a filter: bnb-stream-filter.js

The filter reads the **Block with Receipts + debug_trace** dataset (`block_with_receipts_debug_trace`). Each delivery holds, for each block, the block with its transactions, every receipt, and the `callTracer` trace of every transaction.

### What it writes

Every delivery produces one message, rows or not:

```
{"from_block_number": …, "to_block_number": …,
 "blocks": [{"block_number", "block_hash", "parent_hash", "timestamp_utc", "transactions", "receipts",
             "traces", "untraced", "missing_receipts"}, …],
 "rows": [...]}
```

The rows are:
- **`transfer`**: BNB from every `callTracer` frame that moves value to or from a listed wallet (reverted frames and the frames under them are skipped), and token movements from logs.
- **`fee`**: one per transaction and listed wallet that sent it, moved something in it, or emitted an event in it (a contract or EIP-7702 wallet).
- **`supply`**: every mint, burn, and `sent_to_zero` of a `TOKENS` token.
- **`admin`**: every admin event of a `TOKENS` token, and every holder or ownership event naming a listed wallet from any contract.
- **`staking`**: every StakeHub staking event with a listed wallet as delegator.
- **`call`**: every call that is not reverted and that either goes into a `TOKENS` token with a method other than a routine one, or has a listed wallet as its only argument, such as `freeze(wallet)` or `addBlackList(wallet)` on any contract. Routine methods are transfers, approvals, permits, WBNB wraps, and reads made with `CALL` rather than `STATICCALL` (`balanceOf`, `allowance`, `decimals`, `symbol`, `name`, `totalSupply`, `nonces`, `owner`, `paused`, and the `isBlacklisted`, `isBlackListed`, and `isFrozen` flags). Fields: `contract`, `from` (the caller, such as an issuer's Safe), `trace_address`, `method_id`, `input` (cut to 2,000 characters), `wallets` (the listed wallets that fill an argument), and `watched` (whether the contract is in `TOKENS`).

The `blocks` list makes completeness checkable: `compare-bnb.py` confirms that every block number in the range arrived, that each block's parent hash is the previous block's hash, and that each block had a receipt and a trace for every transaction. Where traces did not arrive, the block entry says what the payload held instead (`payload_keys`).

### Configuring the filter

At the top of `bnb-stream-filter.js`:
- **`WALLETS`**: the wallets to report on, lowercase. It ships empty, as the Ethereum filter does. Add the wallets to report on, or for a stream test, the test's wallets (step 3 of the tests below).
- **`TOKENS`**: the tokens whose mints, burns, admin events, and calls to report, each with its `symbol` (as the contract's `symbol()` returns it), `decimals`, and the `zeroIsHolder` and `wrapped` flags. It ships with BSC-USD (whose `symbol()` is `USDT`), USDC, WBNB, USD1, and FDUSD, all with 18 decimals: the main stablecoins and the wrapped native token, as the Ethereum filter ships with USDC, USDT, WETH, and PYUSD. Replace or extend them with the tokens to report on. The symbols and decimals are checked against `bnb-report.py`'s on-chain reads by the compare: a wrong one shows as a field difference.

### Why Streams for this

- **One pass for every wallet and token.** Each block is read once for all of them. The RPC script runs nonce and balance searches, log queries, and traces per wallet, and a full-year run of one wallet had not finished after several hours.
- **Internal BNB from every trace.** The stream sees the trace of every transaction, including transfers into contract and EIP-7702 wallets, without the balance-search assumption.
- **Admin calls with no event.** `call` rows record the calls behind freezes, pauses, and owner changes, whether or not they log anything.
- **Live and historical from one filter.** The same filter backfills the window and then keeps up with new blocks.

### How stream rows differ from RPC rows

| | `bnb-report.py` | Stream |
|---|---|---|
| `wallet` field | Not present (one wallet per run) | Present on `transfer`, `fee`, `admin` (where a wallet is named), and `staking` rows |
| `discovered_by` / `source` | `sent`, `balance_change`, `token_log`, and so on / `Quicknode BNB Smart Chain RPC` | `stream` / `Quicknode Streams` |
| `symbol`, `amount` | Every token, from its contract | `TOKENS` only; null otherwise |
| `sent_to_zero` | From the zero address's balance | From the token's `zeroIsHolder` flag; `TOKENS` only |
| `credit_contract` on `staking` rows | From the StakeHub | Null |
| `balance_verified`, `symbol_flags`, `status`, `stake_status`, `unexplained` | Present | Not present; they need state |
| Admin changes with no known event | `admin` rows with `discovered_by` `state_change` | `call` rows |
| Pauses of tokens a wallet moved, outside `TOKENS` | Present | Not present; which tokens those are is only known over the whole window |
| `fee` row for a call into a contract wallet that moved nothing and emitted no event | Present where the transaction was found | Not present |

### Setting up the stream in the Quicknode dashboard

1. Open **Streams** in the Quicknode dashboard and click **+ New Stream**.
2. Name the stream and select **BNB Smart Chain Mainnet**.
3. On the same step, set the range:
   - **Start** and **End**: a test range from the next section, or for the full report, block **73631159**, the first block of 2026, and an open end. `bnb-report.py --start 2026-01-01T00:00:00Z` prints the same block as the first block of its run.

   Set the batch size (blocks per delivery) here too. Click **Next**.
4. Select the **Block with Receipts + debug_trace** dataset. Click **Fetch payload** to preview a block.
5. Click **Customize your payload** to open the filter editor. Choose JavaScript, replace the code with the contents of `bnb-stream-filter.js` with your `WALLETS` filled in, and click **Run test**.
   - Every block returns a `blocks` entry, with rows only where a listed wallet or token appears.
   - If `untraced` is above 0 in the test output, traces did not arrive in the payload. `payload_keys` then shows what the payload held instead.

   Save the filter.
6. Select **PostgreSQL** as the destination and fill in **Host**, **Port**, **Database**, **Schema**, **Username**, **Password**, **Table**, and **Use SSL**. Click **Check Connection**.
7. Click **Create a Stream**. The Streams dashboard shows deliveries and logs, and lets you pause the stream or change its settings.

The table must exist before the stream starts. This is the layout the Aptos stream wrote to; the table name `bnb_streams` is an example, so use your own in the commands below:

```sql
CREATE TABLE public.bnb_streams (
    from_block_number bigint NOT NULL,
    to_block_number bigint NOT NULL,
    network character varying NOT NULL,
    stream_id uuid NOT NULL,
    data jsonb NOT NULL,
    CONSTRAINT bnb_streams_pkey PRIMARY KEY (from_block_number, to_block_number, network)
);
```

Each delivery lands as one row, with the filter's output in `data`. Check the [PostgreSQL destination page](https://www.quicknode.com/docs/streams/destinations/postgresql) for the current layout before creating a table for a new stream.

Streams bills API credits per block processed, whatever the filter returns. At about 192,000 blocks a day, a full 2026 backfill from block 73631159 is about 63 million blocks; the [API Credits Calculator](https://www.quicknode.com/docs/streams/billing) estimates the cost of a range.

### Testing the stream against bnb-report.py

Three tests, each around an event found in the RPC tests, so that the stream is checked on staking, internal BNB, an EIP-7702 wallet, an issuer freeze, and a logged admin event. Each covers 250 blocks either side of the event's block, about four minutes of chain:

| Test | Around | Blocks | Wallets | What it exercises |
|---|---|---|---|---|
| S1 | Block 137203698: `0x41831c…c9ba` (an EIP-7702 wallet) claims 1.009497720283155699 BNB from stBscScan (T3 claim 2) | 137203448 to 137203948 | W1, W2 | A `staking` row, the claim as an `internal_call` transfer, an EIP-7702 wallet's fees, and the mints and burns of the `TOKENS` tokens in the range |
| S2 | Block 130552374: USD1 freezes `0x5227f6…2f8c` (T8) | 130552124 to 130552624 | W1, W2 | An issuer freeze through `freeze(address)` that logs no event the scripts know: an `admin` row found from state, the stream's `call` rows naming the wallet, and `bnb-admin-state.py`'s change in the same block |
| S3 | Block 90773092: USD1 upgrades its implementation to `0x694a…1f08` through `upgradeToAndCall` (T8) | 90772842 to 90773342 | W1, W2 | A logged admin event: USD1's `Upgraded` as an `admin` row on both sides, the upgrade as a stream `call` row made through an intermediate contract, and `bnb-admin-state.py`'s implementation change in the same block |

Run them one at a time into an empty table: `compare-bnb.py` checks that the stream's blocks are contiguous, so two separate ranges in one table read as missing blocks.

**1. Set up the shell.** From the repository root. These are shell variables, so set them again in each new terminal; a variable left over from another session, such as an Aptos wallet in `W1`, stops `bnb-report.py` with an address error.

```
export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
export PG='postgresql://<user>:<password>@<host>:5432/<database>'
TOKENS=0x55d398326f99059ff775485246999027b3197955,0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d,0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c,0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d,0xc5f0f7b66764f6ec8c8dff7ba683102295e16409
W1=0x41831c533cbd2cc63e6c3b7866faa5a18721c9ba
W2=0x5227f603c1ee34ce3c06efe6477003bdfccb2f8c
mkdir -p out
```

In zsh, pasted lines that start with `#` run as commands unless comments are on. Run `setopt interactivecomments` once, or add it to `~/.zshrc`.

To check the first block of 2026 over RPC, run a one-second supply window; its first line should read `blocks 73631159..73631160, first block hash 0xc2d85b3806365a283ebf82dc367177a81e8af5e8fb41072d49c772e952d05575`:

```
python bnb/bnb-report.py --supply-tokens 0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c \
  --start 2026-01-01T00:00:00Z --end 2026-01-01T00:00:01Z 2>&1 >/dev/null | head -1
```

**2. Clear the table.** Pause or delete any earlier BNB stream that writes to it first, then:

```
psql "$PG" -c "TRUNCATE public.bnb_streams"
```

If other streams share the table, delete only this stream's rows instead, with the stream's ID from the dashboard:

```
psql "$PG" -c "DELETE FROM public.bnb_streams WHERE stream_id = 'STREAM_ID'"
```

**3. Set the filter's wallets and run the stream.** In the filter's `WALLETS`, list the test's wallets from the table above, W1 and W2, lowercase. Then run the stream over the test's blocks (Start and End in step 3 of the dashboard setup). Wait until the dashboard shows the stream finished at the last block before exporting in step 5: an export taken before the stream delivers is empty, and `compare-bnb.py` stops with `No blocks in the stream file`.

**4. Run the RPC scripts over the same blocks.** `--watch-tokens $TOKENS` makes each wallet run check every `TOKENS` token's flags, as the stream watches calls into all of them:

```
T=s1; FROM=137203448; TO=137203948; WS="$W1 $W2"
for W in ${=WS}; do
  python bnb/bnb-report.py --address $W --watch-tokens $TOKENS --start-block $FROM --end-block $TO \
    > out/cmp_${T}_$W.jsonl 2> out/cmp_${T}_$W.log
done
python bnb/bnb-report.py --supply-tokens $TOKENS --start-block $FROM --end-block $TO \
  > out/cmp_${T}_supply.jsonl 2> out/cmp_${T}_supply.log
python bnb/bnb-admin-state.py --tokens $TOKENS --holders ${WS// /,} --start-block $FROM --end-block $TO \
  > out/cmp_${T}_admin_state.jsonl 2> out/cmp_${T}_admin_state.log
```

`${=WS}` splits the list in zsh; in bash, write `$WS`.

**5. Check the table, export the stream, and compare.** First check that the table holds exactly the test's blocks, with `FROM` and `TO` still set from step 4. This catches a table that still holds an earlier test's rows, or a stream that has not finished delivering:

```
read MIN MAX N COVERED <<< "$(psql "$PG" -At -F' ' -c "SELECT min(from_block_number), max(to_block_number), count(*), sum(to_block_number - from_block_number + 1) FROM public.bnb_streams")"
if [ "$MIN" = "$FROM" ] && [ "$MAX" = "$TO" ] && [ "$COVERED" = "$((TO - FROM + 1))" ]; then
  echo "# table: blocks $MIN..$MAX, $COVERED blocks in $N deliveries -> READY"
else
  echo "# table: blocks ${MIN:-none}..${MAX:-none}, ${COVERED:-0} of $((TO - FROM + 1)) blocks in $N deliveries -> NOT READY"
fi
```

| Result | Meaning |
|---|---|
| `READY` | The table starts at `FROM`, ends at `TO`, and its deliveries cover each block once |
| `NOT READY`, first or last block outside `FROM` to `TO` | The table still holds another test's rows: clear it (step 2) and run the stream again |
| `NOT READY`, ends before `TO` or covers fewer blocks | The stream has not finished: wait for the dashboard to show the last block, then check again |
| `NOT READY`, covers more blocks than the range | Deliveries overlap, for example after a restart or a restream on reorg: clear the table and run the stream again |
| `NOT READY`, `none..none` | The table is empty: the stream has not delivered yet, or writes to another table |

Only compare once the check says `READY`. Then give each `--wallet` its own address and its own file:

```
psql "$PG" -At -c "SELECT data FROM public.bnb_streams ORDER BY from_block_number" > out/cmp_${T}_stream.jsonl
python bnb/compare-bnb.py --stream out/cmp_${T}_stream.jsonl --supply out/cmp_${T}_supply.jsonl \
  --wallet $W1 out/cmp_${T}_$W1.jsonl --wallet $W2 out/cmp_${T}_$W2.jsonl \
  --admin-state out/cmp_${T}_admin_state.jsonl
```

Before comparing rows, `compare-bnb.py` checks its inputs and fails the run (`# result: DIFFERENCES`) where:

| Input | Error | Usual cause |
|---|---|---|
| A `--wallet` address that is not `0x` and 40 hex characters | Usage error naming the address | A stale or wrong variable |
| An RPC file with no rows | `# error: … has no rows: the bnb-report.py run failed or was cut short; check its log` | The run stopped on an error; its `.log` says why. Without this check, a failed run would read as a wallet with no activity |
| A wallet file whose `status` rows name a different wallet | `# error: … has no status row for <wallet> … (its status rows name <other>)` | The `--wallet` pairs are swapped, or the file is from another run |
| A supply file with no `status` rows | `# error: … has no status rows: it is not a complete bnb-report.py --supply-tokens run` | The supply run stopped before its last token |

To list the stream's `call` rows, or its rows of one type:

```
jq -c '.rows[] | select(.record == "call")' out/cmp_${T}_stream.jsonl
```

**6. Repeat for the other tests:** clear the table each time, set the test's wallets in the filter, run the stream over the test's blocks, and run steps 4 and 5 with:
- S2: `T=s2; FROM=130552124; TO=130552624; WS="$W1 $W2"`
- S3: `T=s3; FROM=90772842; TO=90773342; WS="$W1 $W2"`

What a passing run shows:
- the table check in step 5 says `READY`
- no `# error:` lines: every RPC file is a complete run for the wallet it is paired with
- `# stream:` every block in the range, no parent-hash breaks, and no incomplete payloads
- `# transfer`, `# fee`, `# supply`, `# admin`, and `# staking`: all rows matched, with none stream only or RPC only. S1 has one `staking` row (the claim) and the claim's `internal_call` transfer. S3 has one `admin` row, USD1's `Upgraded`, which on the RPC side comes from the supply run
- `# calls`: every change found from state has a stream call into the contract in its block. A stream call is tied to a change where it goes into the changed contract in that block, or names the change's subject in that block; the second `# calls` line counts the calls tied to none, which is informational, not a failure. In S2:
  - `bnb-admin-state.py` finds USD1's `frozen(address)` for `0x5227f6…2f8c` changing at block 130552374.
  - The wallet run for W2 prints `# state USD1 frozen(address) for the wallet: False -> True, 1 changes` and writes an `admin` row with `discovered_by` `state_change` at that block.
  - The stream's calls there are `freeze(address)` (`0x8d1fdf2f`) naming the wallet, both tied to the change.

  In S3, `bnb-admin-state.py` finds USD1's `eip1967_implementation` changing at block 90773092, and the stream's `upgradeToAndCall(address,bytes)` (`0x4f1ef286`) call into USD1 in that block names the new implementation.
- `# result: MATCH`

### Stream test results

S1 to S3 ran on December 4, 2026, and all three match. Each compared the stream with `bnb-report.py` wallet runs with `--watch-tokens $TOKENS`, a supply run on `TOKENS`, and `bnb-admin-state.py` on `TOKENS` with the test's wallets as holders.

**S1: MATCH.** Stream over blocks 137203448 to 137203948:

| Check | Result |
|---|---|
| Blocks | 501 of 501, none missing, no parent-hash breaks, no incomplete payloads |
| `staking` | 1 stream row and 1 RPC row, matched: W1's claim in transaction `0xb524053c7ed272026388edfe1d78d2c49a2588d96110f749fdf23ae14b98ef7c` (block 137203698, `log_index` 405) of 1.009497720283155699 BNB from validator `0x0c5c547215c6516603c3de9525abef86f66d3a54`. The stream's `credit_contract` is null and the RPC's is `0xf378f76a9c334f9c337bd3aa1704278d7fd3f0e1`, as designed |
| `transfer` | 3 and 3, all matched. Among them the claim's payout: `in`, 1.009497720283155699 BNB, `via` `internal_call`, `trace_address` `[0,0,1]`, counterparty the StakeCredit contract `0xf378f76a…f0e1` |
| `fee` | 5 and 5, all matched: W1's five sent transactions in the range, including the claim's 0.00000357885 BNB (71,577 gas at 0.05 gwei) |
| `supply` | 7,134 stream rows and 7,134 RPC rows, all matched with no field differences |
| `admin`, changes found from state, `call` rows | None on either side |

The W1 wallet run reconciles on its own as well:
- `nonce: rose by 5, 5 sent transactions found -> OK`
- `unbonding BNB: 1.009497720283155699 -> 0, undelegated 0, claimed 1.009497720283155699 -> OK`
- the EIP-7702 warning (delegate `0xd2e28229f6f2c235e57de2ebc727025a1d0530fb`)
- what is left with stBscScan after the claim is 1 share, worth 1 wei

**S2: MATCH.** Stream over blocks 130552124 to 130552624:

| Check | Result |
|---|---|
| Blocks | 501 of 501, none missing, no parent-hash breaks, no incomplete payloads |
| `supply` | 4,083 stream rows and 4,083 RPC rows, all matched with no field differences |
| `transfer`, `fee`, `admin`, `staking` | 0 rows on both sides. Neither wallet moved anything in the window, and USD1's freeze logs no event the scripts know |
| Changes found from state | 2, both USD1 `frozen(address)` for `0x5227f6…2f8c` at block 130552374: one from the W2 wallet run (`admin` row, `discovered_by` `state_change`) and one from `bnb-admin-state.py`. Both have a stream call into USD1 in that block naming the wallet |
| Stream `call` rows | 2, both `freeze(address)` naming W2 in transaction `0xd8d07d304fb7025b797a3d686dd13e271cd5d7d039ffe94efcb3395c0e435dc3`: one into USD1 (`watched` true) and one into the issuer contract `0xee9b1a09aedaced9dcda74964ea447feb93861c2` that called it. Both are tied to the freeze, so 0 calls are tied to no change |

The W2 wallet run, which before `--watch-tokens` and the USD1 and FDUSD checks printed only the StakeHub status line, now prints:
- `# state USD1 frozen(address) for the wallet: False -> True, 1 changes`
- `# state FDUSD frozen(address) for the wallet: False -> False, 0 changes`: FDUSD froze the wallet at block 130571000, after the window
- status at block 130552624: USD1 frozen `True`, with the warning that the wallet cannot move its USD1; FDUSD and the StakeHub clear

The W1 run in S2 found no activity: nonce and BNB `OK`, not frozen by USD1 or FDUSD, and a position of 1.008953696445427534 BNB with stBscScan, the stake it later undelegated and claimed in S1. USDT, USDC, and WBNB have no `# state` or `# status` lines: they have no pause, blacklist, or freeze function.

**S3: MATCH.** Stream over blocks 90772842 to 90773342:

| Check | Result |
|---|---|
| Blocks | 501 of 501, none missing, no parent-hash breaks, no incomplete payloads |
| `admin` | 1 stream row and 1 RPC row (from the supply run), matched with no field differences: USD1's `Upgraded` event at `log_index` 243 of transaction `0x275bea6dc82da344b661fe985fa2d340eedc720e602d712e64a9d35fa672afd8`, `action` `implementation_upgraded`, `subject` the new implementation `0x694aa534bdef8ed63244eb902e7914e527891f08`. `previous` is null on both sides, since `Upgraded` carries only the new implementation |
| `supply` | 4,542 stream rows and 4,542 RPC rows, all matched with no field differences |
| `transfer`, `fee`, `staking` | 0 rows on both sides. Neither wallet moved anything in the window |
| Changes found from state | 1, from `bnb-admin-state.py`: USD1's `eip1967_implementation` changed at block 90773092 from `0x3398385c205c060ef54744ee817c1487e28a6616` to `0x694aa534bdef8ed63244eb902e7914e527891f08`, with `upgradeToAndCall(address,bytes)` marked `(names the subject)`. The stream has a call into USD1 in that block naming the new implementation. The USDC and FDUSD implementations did not change; USDT and WBNB have no EIP-1967 slots |
| Stream `call` rows | 1: `upgradeToAndCall` (`0x4f1ef286`) into USD1 at `trace_address` `[0,3,0]`, called by `0xa032fe6c496732bdfc0d235066f55f171fa4aece` in a transaction sent by `0xc5c20349006c8ecce65049d5a4e03b94d5baf0f7`. It is tied to the change, so 0 calls are tied to no change |

S3 is the first stream test with a logged admin event; S1 and S2 had none. The upgrade reached USD1 through an intermediate contract: the call sits three frames deep, and its caller is not the transaction's sender. The stream records it because it reads the trace of every transaction; a filter that read only top-level transactions would miss it.

**Input checks, on the S2 files:** `bnb-report.py --address` with an Aptos address stopped with the address error before any request; `compare-bnb.py` with the W1 and W2 files swapped printed both `has no status row` errors, each naming the wallet the file belongs to, and `# result: DIFFERENCES`; with the files paired correctly it printed `# result: MATCH`. These checks were added after an S2 run in which `W1` still held an Aptos wallet from another session: the W1 run stopped on its first request and wrote no rows, and the compare at the time read the empty file as a wallet with no activity.

**Run test outputs.** The two `BNBCHAIN_MAINNET-BLOCK_WITH_RECEIPTS_DEBUG_TRACE-<block>.json` files in this folder are the filter's output for one block each, from the dashboard's Run test:
- **Block 130552374 (S2):** `untraced` 0, with a receipt and a trace for each of the block's 60 transactions. It also showed `balanceOf` calls into USDC, USDT, and WBNB as `call` rows; the filter now counts reads made with `CALL` as routine, and the S2 stream had none.
- **Block 90773092 (S3):** `untraced` 0, with a receipt and a trace for each of the block's 104 transactions, at 2026-04-05 13:59:51 UTC. It holds USD1's `Upgraded` `admin` row and the `upgradeToAndCall` `call` row above, and the block's WBNB mint and burn `supply` rows.

These outputs were taken while the filter shipped with W1 and W2 in `WALLETS`; it now ships empty.

## SQL Explorer: bnb-sql-explorer.sql

Quicknode SQL Explorer's `evm-mainnet` cluster holds indexed BNB Smart Chain data under the network name `bsc`, from block 0, so the transfer, fee, supply, admin, and staking rows come from SQL with no stream or destination to run. Use it for history, ad hoc ranges, and backfills; use Streams for continuous delivery.

| Table | Used for |
|---|---|
| `evm_blocks` | Block coverage, base fee, block and parent hashes |
| `evm_native_transfers` | BNB moved in top-level and internal calls, with `trace_address`, including staking claims |
| `evm_transfer_candidates` | Token transfer logs and WBNB `Deposit`/`Withdrawal` |
| `evm_logs` | Admin events, StakeHub staking events, and events a contract or EIP-7702 wallet's own code emitted |
| `evm_transactions` | Gas used, effective gas price, blob gas |

The file has six queries:
- block coverage
- transfers
- fees
- supply
- admin
- staking

Each starts with its own parameters: `wallets` (lowercase hex without `0x`; replace the placeholder), `tokens` (BSC-USD, USDC, WBNB, USD1, and FDUSD, as in the filter's `TOKENS`), and `first_block` and `last_block`, both inclusive. They ship set to the S1 and S3 ranges. For the 2026 window, `first_block` is 73631159. Run each query in the SQL Explorer dashboard on the `evm-mainnet` cluster, or through the SQL Explorer REST API with `clusterId` `evm-mainnet`.

### How the queries differ from the Ethereum ones

`bnb-sql-explorer.sql` is `evm/evm-sql-explorer.sql` with these changes:
- **Network and wrapped token.** `network` is `bsc`, and WBNB takes WETH's place. Only WBNB gets `sent_to_zero` rows.
- **No USDT `Issue`, `Redeem`, or `DestroyedBlackFunds`.** BSC-USD is a Binance-Peg token and changes supply through `Transfer` events.
- **Fees.** `burnt_wei` is null and the whole fee is `priority_wei`, as in `bnb-report.py` (see Fees). Fee rows also cover transactions in which a wallet's own code emitted an event, as the stream's do.
- **Admin.** Adds the StakeHub's `BlackListed` and `UnBlackListed`: 18 events in all, the same as `bnb-report.py`.
- **Staking.** A sixth query writes `staking` rows like the stream's, with `credit_contract` and `credit_contract_to` null.

### Test results (December 10, 2026)

Run on the ranges of stream tests S1 and S3, with W1 and W2 as wallets, and compared with the stream and RPC results above:

| Query | Range | Result |
|---|---|---|
| Block coverage | S1, blocks 137203448 to 137203948 | 501 of 501 blocks, no parent-hash breaks, 99,093 transactions |
| Transfers | S1 | 3 rows, as in the stream and RPC: the claim's `in` 1.009497720283155699 BNB, `via` `internal_call`, `trace_address` `[0,0,1]`, counterparty `0xf378f76a…f0e1`; and W1's two sends |
| Fees | S1 | 5 rows, as in the stream and RPC, all paid by W1; the claim's is 3,578,850,000,000 wei (71,577 gas at 0.05 gwei), and two sends carry a zero gas price |
| Supply | S1 | 7,134 rows, the count the stream and RPC matched: 2,679 WBNB mints and 4,455 WBNB burns. No mint or burn of the other four tokens in the range |
| Admin | S3, blocks 90772842 to 90773342 | 1 row, as in the stream and RPC: USD1's `Upgraded` at `log_index` 243 of transaction `0x275bea6d…afd8`, `subject` `0x694aa534…1f08`, `previous` null |
| Staking | S1 | 1 row, as in the stream and RPC: `claim` at `log_index` 405, validator `0x0c5c5472…3a54`, 1.009497720283155699 BNB |

These compare row counts and the values given above, not every field with `compare-bnb.py`. The staking query first returned no rows: its outer `concat('0x', delegator) AS delegator` shadowed the inner column the filter read. It now uses separate inner names, and the file's header describes the trap.

The first block of 2026 was found with SQL Explorer as well: block 73631159 has timestamp 1767225600 (2026-01-01 00:00:00 UTC) and hash `0xc2d85b3806365a283ebf82dc367177a81e8af5e8fb41072d49c772e952d05575`, and block 73631158 is at 2025-12-31 23:59:59 UTC.

### Limits

- **Row cap.** SQL Explorer returns at most 10,000 rows per query. Page with `LIMIT 10000 OFFSET n`, or split the block range. WBNB alone gave 7,134 supply rows in S1's 501 blocks.
- **Admin query cost.** It reads every log with an admin topic across the range: 10.5 seconds for S3's 501 blocks. Split long ranges.
- **No state.** `status` and `stake_status` rows, `balance_verified`, `symbol_flags`, `unexplained` rows, and staking rewards need state and come from `bnb-report.py`.
- **Admin changes with no known event.** USD1's freeze logs no event the queries know, so they miss it. `bnb-report.py` and `bnb-admin-state.py` find it from state, and the stream from its `call` rows.
- **Not exercised yet,** because nothing of the kind happened in the test ranges:
  - token transfer rows for a wallet
  - `sent_to_zero`
  - mints and burns of BSC-USD, USDC, USD1, and FDUSD
  - admin events whose subject or previous is a wallet, including StakeHub `BlackListed`
  - `Delegated`, `Undelegated`, and `Redelegated`
- **Fields not carried,** as in the Ethereum queries: `timestamp_utc`, `success`, `sender`, `to`, `method_id`, transfer `symbol`, scaled amounts, and admin `tx_from`. `spam_suspect` is not computed. `trace_address` is `[]` on token rows, where the stream has null.

## Tests

Every test runs on public wallets that `find-test-wallets.py` picks from recent StakeHub activity, or on public addresses that issuers froze. Run from the repo root. Each test writes its rows to `out/<test>.jsonl` and its reconciliations to `out/<test>.log`.

```
export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
mkdir -p out
python bnb/find-test-wallets.py > out/test-commands.sh
cat out/test-commands.sh
```

The finder prints commands for:
- **T2:** delegators
- **T3:** claimers
- **T4:** dormant stakers with at least 0.01 BNB staked

Pin `--end` on any T2 or T3 command left open, so reruns check the same blocks. A two-day window is enough for T4. The earlier T1 (a plain wallet over one day) is covered by T2 and T3, whose wallets send, receive, swap, and pay fees. Then run them, plus the supply, 30-day, and admin state tests:

```
sh out/test-commands.sh

# T5: the supply report on BSC-USD and WBNB over one hour
python bnb/bnb-report.py \
  --supply-tokens 0x55d398326f99059ff775485246999027b3197955,0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c \
  --start 2026-12-03T14:00:00Z --end 2026-12-03T15:00:00Z > out/t5_supply.jsonl 2> out/t5_supply.log

# T6: two wallets over 30 days (about 5.8 million blocks and 5,800 eth_getLogs requests each), one idle and one active
python bnb/bnb-report.py --address 0xe348a08faf26a5eef14d391961c167211509d012 \
  --start 2026-11-03T00:00:00Z --end 2026-12-03T00:00:00Z > out/t6_30d.jsonl 2> out/t6_30d.log
python bnb/bnb-report.py --address 0x41831c533cbd2cc63e6c3b7866faa5a18721c9ba \
  --start 2026-11-03T00:00:00Z --end 2026-12-03T00:00:00Z > out/t6_30d_active.jsonl 2> out/t6_30d_active.log

# T7: admin state of BSC-USD and WBNB over 2026, following the T6 wallets' flags (a control: nothing should change)
python bnb/bnb-admin-state.py \
  --tokens 0x55d398326f99059ff775485246999027b3197955,0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c \
  --holders 0xe348a08faf26a5eef14d391961c167211509d012,0x41831c533cbd2cc63e6c3b7866faa5a18721c9ba \
  --end 2026-12-03T00:00:00Z > out/t7_admin_state.jsonl 2> out/t7_admin_state.log

# T8: admin state with real 2026 changes: USD1 and FDUSD freezes, and two contracts whose owner changed
python bnb/bnb-admin-state.py \
  --tokens 0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d,0xc5f0f7b66764f6ec8c8dff7ba683102295e16409,0x969d040296f6b502741684cc247e90d9b05e8005,0x0b29c05950e79e28b313fcc308524717f71be97f \
  --holders 0x5227f603c1ee34ce3c06efe6477003bdfccb2f8c,0x28c6c06298d514db089934071355e5743bf21d60,0xbfc2a477ef19acbddfed6fbae3959c54f3d72c6d \
  --end 2026-12-03T00:00:00Z > out/t8_admin_state.jsonl 2> out/t8_admin_state.log
```

Checks:

```
grep -H -E "MISMATCH|unexplained|Traceback|error:" out/*.log
grep -H -E "\-> (OK|MISMATCH|UNCONFIRMED)|nonce:|staked BNB|unbonding BNB|status at block" out/*.log
cat out/t7_admin_state.log
grep -E "^#   block" out/t8_admin_state.log
for f in out/*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
```

The first grep should print nothing; an `error:` line there is a run that stopped on its inputs. A `MISMATCH` on a token with `symbol_flags` or `spam_suspect` rows is still worth a look, but is most likely a fake token.

| Test | Passes when |
|---|---|
| T2 delegate | There is a `staking` row with `action` `delegate`, `st<Validator>` and govBNB mint rows, and an outgoing BNB `transfer` to StakeHub. BNB, the nonce, and the staking tokens say `OK` |
| T3 claim | The unbonding line says `OK`, and the claim shows as an incoming `internal_call` transfer from the StakeCredit contract |
| T4 dormant | The nonce rose by 0, there is a `stake_status` row with pooled BNB rising, and rewards accrued are above zero |
| T5 supply | Both tokens say `OK` against the `totalSupply()` change, and WBNB deposits and withdrawals show as mints and burns |
| T6 30 days | BNB, the nonce, and every real token say `OK` across the 30 days, with no `unexplained` rows |
| T7 admin state, control | Each token has an `admin_state` row for every value it exposes, none changes, and the owner matches the `owner` in T5's `status` rows |
| T8 admin state, changes | The ten change lines in Test results: each freeze `value_changed` with `freeze(address) (names the subject)`; FDUSD's flag for `0xbfc2…`, which only USD1 froze, stays `false`; each owner-change contract shows `contract_created`, then `value_changed` naming `acceptOwnership()` or `transferOwnership(address)` |

## Test results (December 3, 2026)

These runs came before the admin state search in `bnb-report.py` (step 7), its `frozen(address)` reads, and its USD1 and FDUSD checks for every wallet. Rerun any of them with the current script to get its `# state` lines and `holder_flag_view`.

| Test | Wallet | Result |
|---|---|---|
| T2 delegate 1 | `0x6c0941d9e16ba75f92f4bf754e08c0f75ed53163` | Pass. Delegated 1.5 BNB to stThe48Club. BNB, nonce, govBNB, and stThe48Club `OK`. Four fake tokens `UNCONFIRMED`, and one with no working `balanceOf` `balance unreadable` |
| T2 delegate 2 | `0xe348a08faf26a5eef14d391961c167211509d012` | Pass. Delegated 1.952 BNB to stInfStones. BNB, nonce, govBNB, and stInfStones `OK`. Seven fake tokens `UNCONFIRMED` |
| T2 delegate 3 | `0xd7559b578b52d76cfd6985150edd0ef0f2b6b1e4` | Pass. Delegated 6.53 BNB to stFigment. Everything `OK` |
| T3 claim 1 | `0x25fa25cfa5ee8feefc01d28b7460b204b5f6906b` | Pass. Claimed 1.419142597391243743 BNB as an internal call from stLegendVII's StakeCredit contract; unbonding `OK` |
| T3 claim 2 | `0x41831c533cbd2cc63e6c3b7866faa5a18721c9ba` | Pass. EIP-7702 wallet. Claimed 1.009497720283155699 BNB from stBscScan; unbonding, BNB, and nonce `OK` |
| T3 claim 3 | `0xa42ebf548f8ff0825726ebc3a3931ae78d3ca7de` | Pass. Claimed 5.005283100958481809 BNB from stLegendIII; unbonding `OK` |
| T4 dormant 1 | `0x0d55fbbe9e132c358d9254469e2422975e5a8d29`, December 1 to 3 | Pass. Nonce rose by 0. 20.06 BNB staked with three validators earned about 0.001117 BNB with no events |
| T4 dormant 2 | `0x985bc6a1adf49d2f8e111bc4bee6b457160c4678`, December 1 to 3 | Pass. 7.46 BNB with stFigment earned about 0.000360 BNB |
| T4 dormant 3 | `0x80f1a035e052a5a8160e9811620c952bca1a37e0`, December 1 to 3 | Pass. 3.78 BNB with stFigment earned about 0.000183 BNB. Per share, the same rate as dormant 2 on the same validator |
| T5 supply | BSC-USD and WBNB, 14:00 to 15:00 UTC | Pass. Both `OK` against `totalSupply()`; 116,470 mint and burn rows across the two tokens |
| T6 30 days, idle | `0xe348a08faf26a5eef14d391961c167211509d012`, November 3 to December 3 | Pass. No sends; its idle stInfStones position earned about 0.004129 BNB. Its end value of 7.998813093679162290 BNB matches the start of T2 delegate 2 |
| T6 30 days, active | `0x41831c533cbd2cc63e6c3b7866faa5a18721c9ba`, November 3 to December 3 | Pass. 6 sends found for a nonce rise of 6. BNB, govBNB, Cake, ATOM, GPT, TWT, and stBscScan `OK`. Undelegated 1.009497720283155699 BNB, unbonding `OK`; the same amount it claimed in T3 claim 2 |
| T7 admin state, control | BSC-USD and WBNB | Pass. BSC-USD `owner()` and `getOwner()` both `0xf68a4b64162906eff0ff6ae34e2bb1cd42fef62d` with no change; no pause, blacklist, or freeze function (Binance-Peg). WBNB exposes none of the values |
| T8 admin state, freezes | USD1 and FDUSD | Pass. USD1 `frozen` of `0x5227f603…`, `0x28c6c062…`, and `0xbfc2a477…` each `false -> true` at blocks 130552374, 130553490, and 130662017, the blocks in the public freeze record. FDUSD `frozen` of `0x5227f603…` and `0x28c6c062…` `false -> true` at block 130571000 (October 30, about 00:42 UTC, the time of FDUSD's freeze transaction in the public record); of `0xbfc2a477…` stayed `false`. Every freeze line named `freeze(address)` first, marked `(names the subject)` |
| T8 admin state, upgrade | USD1 | Pass. `eip1967_implementation` changed at block 90773092 from `0x3398…` to `0x694a…`, the same `StablecoinV2` upgrade as on Ethereum, with `upgradeToAndCall(address,bytes)` marked `(names the subject)`. Matched against the stream in S3 |
| T8 admin state, owners | `0x969d040296f6b502741684cc247e90d9b05e8005` (a Chainlink CCIP token pool) and `0x0b29c05950e79e28b313fcc308524717f71be97f` | Pass. `0x969d…`: `contract_created` at block 109418792 with owner `0xe014…`, then `value_changed` at block 109419024 to `0xe0b9…` with `acceptOwnership()`. `0x0b29…`: `contract_created` at block 95000000 with owner `0xff4d…` and no candidate call, then `value_changed` at block 95584078 to `0x…dead` with `transferOwnership(address)` marked `(names the subject)`. Both match BscScan |

T7 was run before `kind`, `names_subject`, and `input` were added. T8 was run with them. The `acceptOwnership()` call names no address in its input, so it is not marked; it is the only candidate in its block.

An earlier T4 pick held only 1-wei positions and was not a valid case, so the finder now requires 0.01 BNB staked. That wallet's forged `B⁯N⁯B` transfers are the address poisoning example above.
