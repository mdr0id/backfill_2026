# Aptos wallet and asset report

The report has two parts:
- **Wallet report:** for each wallet and time window, one row per asset movement in or out of the wallet, one row per transaction fee, and the admin changes that affect the wallet: freezes and blocklistings of the wallet, and changes to who controls its assets.
- **Supply report:** for each fungible asset, every mint and burn in the window and every change to who controls the asset.

| File | Approach |
|---|---|
| `aptos-report.py` | Quicknode Aptos REST API (RPC). Finds one wallet's activity, or one asset's supply changes, without scanning the chain. |
| `aptos-stream-filter.js` | Quicknode Streams filter. Reads every block once and writes the same transfer, fee, and supply rows, plus the state writes behind admin changes. |
| `compare-aptos.py` | Compares the stream's rows with `aptos-report.py`'s rows over the same blocks, block by block and row by row. |

Both approaches write JSON Lines. Section 3 covers the checks that need onchain state, which the stream does not read.

## Rows

`transfer`: one row per asset movement in or out of the wallet.

| Field | Meaning |
|---|---|
| `tx_hash`, `version`, `timestamp_utc`, `success` | The transaction and its ledger version |
| `function` | Entry function called, for example `0x1::primary_fungible_store::transfer`. For a multisig transaction, the function it executes. Null for a script |
| `payload_type` | The transaction's payload type, for example `entry_function_payload`, `multisig_payload`, or `script_payload` |
| `sender`, `replay_protection` | Transaction sender, and `sequence_number` or `nonce` (orderless transactions). For a multisig transaction, the sender is the owner who submitted it |
| `multisig_address` | For a multisig transaction, the multisig account the function ran as: the account that actually acted. Null otherwise |
| `direction` | `in` or `out` |
| `kind` | `mint`, `burn`, or `transfer` (see below) |
| `asset` | Fungible asset metadata address (APT is `0x…0a`), or the coin type for legacy coin events |
| `symbol`, `amount` | Asset symbol and amount scaled by its decimals. The stream fills these only for APT and the assets in its `ASSETS` list |
| `amount_base_units` | Unscaled amount (octas for APT) |
| `counterparty` | The other side of the movement: one address, a list when there are several, or null |
| `event_index` | The position of the movement's deposit or withdrawal event in the transaction's events. Together with the wallet and version, it names the movement on chain |
| `discovered_by`, `source` | How the row was found, and by which approach |

The transaction fields (`tx_hash` through `multisig_address`, plus `discovered_by` and `source`) are on every `transfer`, `fee`, `admin`, `supply`, and stream `state` row.

`kind` is `mint` for a movement in, and `burn` for a movement out, when both hold:
- the transaction wrote the asset's supply: a `0x1::fungible_asset::ConcurrentSupply` or `Supply` resource at the asset's metadata address, or `0x1::coin::CoinInfo<…>` for a coin type
- no movement of the same asset runs the other way in the transaction

Otherwise it is `transfer`. Aptos has no mint or burn event in the framework, so the supply write is what marks one.

`fee`: one row per transaction.

| Field | Meaning |
|---|---|
| `payer` | The fee payer for sponsored (`fee_payer_signature`) transactions, otherwise the sender. For a multisig transaction, that is the owner who submitted it, not the multisig account |
| `fee_octas` | Net fee: `gas_used × gas_unit_price − storage_fee_refund_octas` |
| `fee_apt` | `fee_octas` in APT |
| `fee_detail` | `gas_used`, `gas_unit_price`, `storage_fee_refund_octas`, and `execution_gas_units`, `io_gas_units`, and `storage_fee_octas` from the transaction's `FeeStatement` event |

`admin` (RPC only): one row per admin change found by reading state, with the transaction at the version where it happened.

| `action` | Found by |
|---|---|
| `frozen`, `unfrozen` | `0x1::primary_fungible_store::is_frozen` for the wallet's store of a tracked asset (`view` null), or an issuer holder flag view whose name contains `frozen` (`view` names it) |
| `blocklisted`, `unblocklisted` | An issuer holder flag view whose name contains `blocklist`, `blacklist`, or `denylist`, or a function passed with `--blocklist-views` (`asset` null). `view` names it |
| `paused`, `unpaused` | An issuer pause view, for example `pausable::is_paused(0xbae2…)` on Circle's USDC object or `regulated_token::is_paused` for USD1. `view` names the call and `subject` is the paused object |
| `ownership_transferred` | `0x1::object::owner` of a tracked asset's metadata object, or of an object between it and the package (see Issuer controls). `object` names whose owner changed |
| `package_ownership_transferred` | `0x1::object::owner` of the package object that issues the asset. That owner can upgrade the package's code. `package` names the package |
| `role_changed` | An issuer role view, for example `usdt::admin` or `ownable::owner(0xbae2…)`, or a role field of an issuer resource, for example `trust_service::Roles.master(0x…)`. `view` names the call with its argument, or the resource type and field with the address that holds the resource |

For the three control actions, `subject` is the new value and `previous` the old one. That is an address, except for a role field holding a vector or option of addresses, such as BUIDL's `Roles.issuers` or TruAPT's `Settings.pending_admin`. Those are sorted lists, and an empty option is `[]`. A null `previous` means the value became readable at that version, for example when the package was published.

For holder flag actions, `subject` is the wallet. A view that returns several bools also fills `flags` and `previous_flags`. Tether's `usdt::is_frozen` returns `[sending, receiving]`. The action is `frozen` or `blocklisted` while any flag is set, so a change from `[true, false]` to `[true, true]` is still `frozen`, and the flags show what changed.

One transaction can produce two rows for the same freeze when the issuer sets two flags. USD1's `regulated_token::freeze_account` sets both the framework store flag and its own list, so its freeze appears once with `view` null and once with `view` `regulated_token::is_frozen`. Tether's and Circle's freezes set only their own list.

An issuer acting through a multisig account, as Tether's freeze did, has `payload_type` `multisig_payload`. `multisig_address` names the issuer's multisig account, and `sender` names the owner who submitted the transaction.

`status` (RPC only): at the window's last version, one row per tracked asset with:
- its controls: `owner` (of the metadata object), `objects` (a map from each object between the metadata object and the package to its owner), `package`, `coin` (the coin type the asset is paired with, or null), `package_owner`, `roles` (a map from each role call and role field to its value), and `paused` (a map from each pause call to its value)
- its `decimals` and its `supply`, as a string
- whether the wallet's store is frozen (`holder_frozen`)
- `holder_flags`: a map from each issuer holder flag view to what it returns for the wallet

The supply report's status row carries the controls, decimals, and supply, without the holder fields. There is also one row per `--blocklist-views` function, with `blocklisted`. A value the chain does not return, for example the supply of an asset that does not track one, is null.

`supply`: one row per version where a listed asset's supply changed: `kind` (`mint` or `burn`), `amount_base_units` (a string), `amount`, `supply_after` (the supply after the change, as a string), and `accounts`, the owners of the stores that moved the asset in that direction in the transaction. The RPC side takes the change from the supply before and after the version; the stream takes it from the asset's deposits less its withdrawals in the transaction and `supply_after` from the supply write, so the two are independent readings.

`state` (stream only): one row per write in a transaction that can carry an admin change, with `state` saying which:

| `state` | Written when | Fields |
|---|---|---|
| `store_frozen` | A listed wallet's fungible store is written: every deposit and withdrawal, and a framework freeze or unfreeze | `wallet`, `asset`, `address` (the store), `frozen` |
| `object_owner` | The `ObjectCore` of a watched address (an asset in `ASSETS` or one of its control addresses) is written | `asset`, `address`, `owner` |
| `package` | The `PackageRegistry` at a watched address is written: a package upgrade or publish | `asset`, `address`, `packages` (name@upgrade number) |
| `resource` | Any other resource at a watched address is written and has fields named like a control (owner, admin, pause, freeze, block, minter, master, issuer, and so on), or holds a listed wallet's address | `asset`, `address`, `type`, `fields` (those fields, cut to 300 characters), `wallets` (the listed wallets whose address appears anywhere in the resource's data, read before the cut) |
| `table_item` | A table item is written or deleted whose raw key or value holds a listed wallet's 32 bytes, as an issuer's freeze or block list keyed by address does | `wallet`, `handle`, `key`, `deleted` |

Turning a write into an `admin` row needs the value before the write, which a filter does not have, so `admin` and `status` rows stay with `aptos-report.py`. `compare-aptos.py` checks that every admin row has a state write in the same transaction.

`wallets` lists every listed wallet whose address appears anywhere in the resource's data, whatever field holds it. That covers the wallets in an issuer's inline freeze or block list. USD1 keeps its freeze list as a `BPlusTreeMap` in `frozen_accounts` of its `TokenState` resource; the addresses sit past the 300-character cut, so `fields` alone shows only that the list was written. A freeze or blocklisting adds the wallet, so the write after it lists the wallet in `wallets`. An unfreeze removes it, so that write does not. Once such a map outgrows its root node, its other nodes are kept in a table, and their writes arrive as table items, which the `table_item` row checks. Tether keeps its freeze list in tables keyed by address, so its freezes arrive as `table_item` rows.

A wallet in `wallets` is not necessarily frozen or blocklisted: it can also hold a role. USD1's `access_control::AccessControlState` sits at the same address as `TokenState` and is written in the same transaction, and it lists USD1's freezer `0x15f9…aeec` in `wallets`. The row's `fields` show only `admin` and `pending_admin`, so the freezer's address is held in the part of the resource the filter does not show, most likely its role members. The resource `type` says which kind of list the wallet is in: `TokenState` for USD1's freeze list, `AccessControlState` for its roles. The second `# admin` line of `compare-aptos.py` accepts any `resource` row in the transaction whose `wallets` lists the frozen wallet, whatever its type. A frozen wallet that also holds a role in the same issuer would therefore count as named even without a freeze-list write.

Run test on block 1149337900 (December 3, 2026), which holds USD1's freeze of `0xac19…ed98` at version 7830786225, confirmed both. The filter wrote these rows for the freeze transaction:
- `fee` for the sender `0x15f9…aeec`, with fee payer `0x6dd1…3724`
- `store_frozen` for `0xac19…ed98`'s USD1 store `0x43cb…f696`, with `frozen` true
- `object_owner` for `TokenState` `0x4859…62ed`, owned by the package `0x6feb…7daa`
- `resource` `access_control::AccessControlState<…::regulated_token::Role>` at `0x4859…62ed`, with `admin` `0xe567…019a`, `pending_admin` `0x0`, and `wallets` `[0x15f9…aeec]`
- `resource` `regulated_token::TokenState` at `0x4859…62ed`, with `frozen_accounts` cut at 300 characters, `paused` false, and `wallets` `[0xac19…ed98]`

Transfers are read from `0x1::fungible_asset::Deposit` and `Withdraw` events and from legacy `0x1::coin::CoinDeposit` and `CoinWithdraw` events. A fungible asset event names a store, not an owner, so the owner and asset come from the store's `ObjectCore` and `FungibleStore` writes in the same transaction.

## 1. RPC: aptos-report.py

### Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode Aptos mainnet endpoint with archive data. The script reads balances and other state at past ledger versions.

### Run

```
export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
python aptos-report.py --address 0x... [--start ISO] [--end ISO] [--metadata 0x...,0x...] \
    [--blocklist-views 0x...::module::function] > wallet.jsonl
python aptos-report.py --supply-assets 0x...,0x... [--start ISO] [--end ISO] [--max-changes N] > supply.jsonl
```

- `--start` defaults to `2026-01-01T00:00:00Z`.
- Without `--end`, the window runs to the latest ledger version. With `--end`, it stops at the last version before the first block at or after that time.
- `--start-block` and `--end-block` set the window by block height instead: from the first version of the first block to the last version of the last block. Use them to cover exactly the blocks a stream delivers.
- `--metadata` adds fungible assets to track (see Limits).
- `--blocklist-views` adds issuer view functions that take one address and return bools, comma-separated. The script finds an issuer's views on its own (see Issuer controls), so this is only for an issuer whose package it does not find.
- `--max-changes` caps the supply changes found per asset in the supply report (default 1,000).
- `--workers` sets the number of concurrent requests (default 8).

### Issuer controls

The framework's freeze flag and the metadata object's owner are not the only controls an issuer has. The three stablecoins tested are laid out three different ways:

- **Tether's USDt** keeps its own freeze list and admin in its package `0xf73e…73cb`, which owns the metadata object directly. `usdt::freeze_accounts` sets separate sending and receiving flags, and `usdt::is_frozen(address)` returns both, so a frozen wallet's primary store reads as not frozen. `usdt::admin()` changes through `transfer_admin` and `accept_admin`, and the pending admin sits in `usdt::Management` at the metadata object. The package is an object owned by `0x76ff…`, which can upgrade the code. `0x76ff…` is a multisig account; its freezes are submitted by its owners.
- **Circle's USDC** keeps its blocklist, master minter, and metadata updater in its package `0xe5c5…71be`, which owns the metadata object directly. Its owner, upgrade admin, and pause sit in a separate package it depends on, `0x98bc…aae0` (`aptos_extensions`), and those views take an argument: `ownable::owner` and `pausable::is_paused` / `pausable::pauser` take the USDC object, and `manageable::admin` takes the package account. Circle's package is a resource account, not an object, so it has no object owner.
- **USD1** (World Liberty Financial, `0x05fa…37d2`) is a Chainlink `regulated_token`. Its metadata object is owned by a `TokenState` object `0x4859…62ed`, which holds the freeze list and publishes no code. That object is owned by the package `0x6feb…7daa`, an object owned by `0xe567…019a`. The views are in the package and take no argument, apart from the holder flag: `regulated_token::is_frozen(address)`, `is_paused()`, `admin()`, `owner()`, and `pending_admin()`.

So, for each tracked asset, the script follows the owner chain from the metadata object: its owner, that owner's owner, and so on, until it reaches an address that publishes modules. That address is the package. Addresses passed on the way (USD1's `TokenState`) are kept as the asset's objects. It stops at a framework address (`0x0` to `0xf`) or after 3 objects.

**Paired coins.** A coin migrated from the legacy coin standard has a fungible asset metadata object that the framework creates and owns from `0xa`, so its owner chain stops there at once. Examples:
- Ondo's USDY (`0xf087…eda1`, paired with `0xcfea…53cc::usdy::USDY`)
- Amnis's amAPT and stAPT (`0xa259…8e62` and `0xb614…e627`, paired with coins at `0x111a…542a`)
- Thala's thAPT and sthAPT (`0xa0d9…e011` and `0x0a9c…4abe`, paired with coins at `0xfaf4…31f6`)

When the chain stops at a framework address, the script reads the metadata's `0x1::coin::PairedCoinType` resource and takes the account that published the coin type as the package. The status row names the coin in `coin`, and stderr prints `from paired coin …` after the package. APT is paired with `0x1::aptos_coin::AptosCoin`, a framework address, so APT still has no package. Where neither the owner chain nor a paired coin leads to a package, the script reports no package.

It reads the ABIs of the package and of the non-framework packages it depends on, which it gets from the package's `0x1::code::PackageRegistry` resource. From those it takes:
- **Holder flag views** (issuing package only): take one `address`, return only bools, and have `frozen`, `blocklist`, `blacklist`, or `denylist` in the name.
- **Role views:** return one `address` and have a role word in the name: `owner`, `admin`, `manager`, `pauser`, `minter`, `burner`, `freezer`, `blocklister`, `blacklister`, `denylister`, `updater`, `operator`, `governance`, `governor`, `guardian`, `master`, `issuer`, `agent`, `exchange`, or `whitelist` (`ROLE_WORDS` in the script). Views that take nothing are taken from the issuing package. Views that take one `address` or `Object<…>` are taken from the issuing package and its dependencies, and called with each address on the owner chain: the asset, each object, and the package. Each call the chain answers at the run's last version is kept.
- **Role fields** (issuing package only): fields of the package's resources (structs with the `key` ability and no type parameters) that hold an `address`, a `vector<address>`, or an `Option<address>`, have a role word in the name, and have no role view of the same name (`admin` is skipped where `admin()` or `get_admin()` is a role view). Each resource is read at every address that holds it at the run's last version, out of:
  - the addresses on the owner chain: the asset, each object, and the package
  - the addresses returned by the package's views that take nothing and return an address, such as BUIDL's `trust_service::trust_data_store_address`, which names the object holding BUIDL's roles
- **Pause views:** return one bool and have `paused` in the name, found and called the same way as role views.

Role fields cover issuers that keep a role with no view that returns it:

| Asset | Resource | Fields read | Held at |
|---|---|---|---|
| BUIDL | `trust_service::Roles` | `master`, `issuers`, `transfer_agents`, `exchanges` | `0x1489…c033`, the object returned by `trust_service::trust_data_store_address`. The only view is `get_role(address) -> u8` |
| TruAPT | `staker::Settings` | `admin`, `pending_admin` (an option) | The package `0x6f8c…bc80`. The only view is `is_admin(address) -> bool` |
| amAPT, stAPT | `governance::AmnisGovernance`, `pegging::AmnisPegging` | `admin` and the pegging `operator`. `pending_admin`, `treasury_operator`, and `whitelistor` have role views, so they are read through those | The package `0x111a…542a` |
| USDt | `usdt::Management` | `pending_admin`. `admin` has a role view | The metadata object `0x357b…dc2b` |

It also checks the owner of each object on the chain, and of the package where the package is an object. Stderr prints, per asset, the package, the objects it went through, its dependencies, and how many views and fields of each kind it found, then each value at both ends of the window. On stderr, a vector or option field prints as a Python tuple, such as `('0x193e…',)`; the JSON rows hold it as a list.

The role-word rule keeps out views that return an address but hold no control. Before it, the script read every view returning one address. That included fixed values such as `usdt::usdt_address` and Circle's `stablecoin_address`, which never changed and produced no rows. It also included Thala's `pool_router::get_most_underutilized_pool`, which returns the validator pool Thala's router stakes into next. That value changed at version 5306229864 (2026-05-17 09:46:56 UTC) when Thala's multisig `0x4dca…5ee9` called `pool_router::set_target_utilization`, and the script wrote it as a `role_changed` row for thAPT and for sthAPT. It was a parameter change, not a change of control.

The rule still keeps two views that return a fixed storage address because their names contain a role word: BUIDL's `bulk_operator::bulk_operator_data_store_address` and Amnis's `delegation_manager::delegation_manager_address`. They do not change, so they produce no rows.

### How the wallet report finds the wallet's activity

1. **Window.** It converts the start and end times to ledger versions with a binary search on block timestamps (`/blocks/by_height`), or reads the first and last versions of `--start-block` and `--end-block`.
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
6. **Admin changes.** An issuer's freeze, blocklisting, pause, or control change is a transaction the wallet neither sent nor received funds in, so steps 2 and 4 cannot find it. Instead, for each tracked asset it reads, at the version before the window and at its last version:
   - whether the wallet's store is frozen (`0x1::primary_fungible_store::is_frozen`)
   - each issuer holder flag view for the wallet
   - the owner of the asset's metadata object, of each object on its owner chain, and of its package object, each issuer role call and role field, and each pause call
   - each `--blocklist-views` function for the wallet

   Where a value differs between the two ends, it halves the range until it finds each version where the value changed. On Aptos a version is a single transaction, so the `admin` row names the exact transaction.
7. **Reconciliation.** For each tracked asset, stderr prints the wallet's balance change over the window against the rows found, as `OK` or `MISMATCH by n`. A mismatch means activity the report missed. It also prints each admin value at both ends and the number of changes found.

Rows come in this order: transfer and fee rows by version, then `admin` rows, then `status` rows.

To check an asset's controls over a long window without its supply search, run the wallet report on any wallet with the asset passed in `--metadata`. A wallet that never held the asset costs two balance reads per asset; the control checks are the same as in the supply report.

### How the supply report works

For each fungible asset given with `--supply-assets`, it:
1. reads `0x1::fungible_asset::supply` at the version before the window and at its last version
2. halves the range until it finds each version where the supply changed, up to `--max-changes`, and writes a `supply` row for each
3. does the same for the asset's controls (owners on the owner chain, package owner, issuer role calls and role fields, and pause calls) and writes an `admin` row per change
4. prints the supply at both ends, the number of changes, and their sum on stderr, then each control at both ends

Each change costs about 30 view calls to locate, so this suits assets with a modest number of mints and burns. An asset that mints and burns constantly hits `--max-changes`; stderr then reports the run as `INCOMPLETE`, and Streams is the way to cover it. APT changes supply with every transaction's gas, so it is not a useful input.

The sum of the changes equals the supply change by construction, since both come from the same reads. The check that matters is the list of mint and burn transactions itself.

### Limits

- **Received-only assets.** An asset the wallet only received in the window, and never moved in a transaction of its own, is not tracked unless it is passed with `--metadata`. That applies to its freeze and control checks as well.
- **Sponsored fees.** If the wallet pays gas for other senders' transactions (fee payer), its balance can fall between its own sends. A sponsored fee exactly offset by a deposit inside one search interval would be missed. Stderr counts sponsored transactions so those runs can be cross-checked.
- **Multisig wallets.** When the wallet given with `--address` is itself a multisig account, its transactions are submitted by its owners, so they are not in its own sent list. The balance search still finds the versions where its balance changed, and those rows carry its address in `multisig_address`. But its balance can then fall between "its own" sends, so a withdrawal exactly offset by a deposit inside one search interval would be missed, as with sponsored fees. Assets it only moved through multisig transactions are not tracked unless passed with `--metadata`.
- **Primary stores only.** The balance search and the framework freeze check read primary fungible stores. A freeze set on a legacy `CoinStore` is not read.
- **Values that change back.** A freeze lifted, an owner changed and changed back, or a supply minted and burned by the same amount inside one search interval is not seen.
- **Issuer views are found by shape and name.** Holder flag views must take one address, return only bools, and have `frozen`, `blocklist`, `blacklist`, or `denylist` in the name. Role views must return exactly one address and have a role word in the name (see Issuer controls). Not read:
  - views that return an option or a list, such as `ownable::pending_owner`, `treasury::get_minter`, or USD1's `get_minters` and `get_freezers`
  - views whose name has no role word, such as LayerZero's `oapp_core::get_delegate` in Ethena's USDe and sUSDe packages; add the word to `ROLE_WORDS` to read it
  - views with an argument other than an address on the owner chain, such as a minter or controller address, or USD1's `get_role_member(role, index)`
  - packages that are neither the issuing package nor one of its dependencies
  - a package more than 3 objects up the owner chain

  Stderr names the package, the objects on the chain, its dependencies, and the view and field counts per asset, so a miss is visible. Pass any other holder flag view with `--blocklist-views`.
- **Role fields are found by type and name.** Only the issuing package's resources are read, not its dependencies'. Thala's thAPT and sthAPT show no role views or fields; their admin may sit in the `ThalaManager` package they depend on (`0x93aa…2a8d`), which is not checked. Not read:
  - fields inside a table, a nested struct, or a vector of structs, such as role members kept in a `SmartTable`
  - fields whose name has no role word
  - resources of a generic struct
  - resources held at an address that is not on the owner chain and that no view of the package taking nothing returns
- **Coin capabilities.** A legacy coin's issuer mints, burns, and freezes with capability resources (`MintCapability`, `BurnCapability`, `FreezeCapability`) that it keeps in its own account's resources. Those are not views or address fields, so moving a capability to another account is not read. For a paired coin, only the views in the coin's package and its dependencies and the role fields in its package are read. Ondo's USDY package exposes no role or pause views and no role fields, so none of its controls are read.
- **Views and fields found at the run's last version.** The packages, their views and resources, and which calls answer are read at the latest ledger version. A view added, or a resource first created, inside the window reads as null before that version. For a flag or pause, that null-to-off transition is not written as an admin row; for a role, it is written with a null `previous`.
- **Legacy coin types** (`0x…::module::Type`) are left unscaled, with `symbol` and `amount` null, and get no freeze, control, or supply reads. For a coin paired with a fungible asset, pass the paired asset's metadata address with `--metadata` instead. Its `0x1::coin::PairedCoinType` resource names the coin, and the script reads the controls of the coin's package. Panora's token list (`faAddress`) maps coin types to their paired addresses.

### Test results (December 3, 2026)

Wallets and assets are public; no client addresses were used. Unless a row says otherwise, the window is all of 2026, starting at version 4029728067. Apart from the USDt freeze rerun and the later scans, the runs below came before `multisig_address` was added; their rows do not have it. Only the last two R7 runs used the role-word rule, and only the last read role fields. None of the runs below has `event_index`, `supply_after`, or status `decimals`; rerun with the current script before comparing with a stream.

| Requirement | Test | Result |
|---|---|---|
| R6 mint, R8 burn | Supply report, USDC (`0xbae2…6f3b`), 2026-11-06 15:00 to 16:00 UTC (versions 7933907487 to 7934867633) | Pass. 13 supply changes (6 mints, 7 burns), complete. Supply went from 291,108,830.590156 to 291,579,056.753746 USDC, a net change of +470,226.16359. Rerun with the issuer-controls code gave the same result. One hour held 13 changes, so a full-2026 run would likely hit `--max-changes`; Streams is the approach for that |
| R6 mint, R8 burn | Supply report, USDt (`0x357b…dc2b`) | Pass. 2 supply changes, complete. Supply went from 1,229,843,921.934195 to 629,832,921.984195 USDt, a net change of −600,010,999.95 |
| R9 freeze | Wallet report, `0x4863…89ce` (listed by blocklist.fyi as a USDT freeze), USDt passed with `--metadata`, no `--blocklist-views` | Pass. The script found `usdt::is_frozen` on its own. One `frozen` row at version 7891743722, 2026-11-04 03:11:25 UTC, tx `0x4822eda5af8eebc5c3d823e54ff0e81162609911fd774c7b7ef096803a0bf45d`, function `usdt::freeze_accounts`, a `multisig_payload` that ran as `multisig_address` `0x76ff…f6fd` (Tether's admin, the same address `usdt::admin` returns) and was submitted by its owner `0xd7b5…89b8`. Flags went from `[false, false]` to `[true, true]`: both sending and receiving are frozen. The framework store flag stayed false throughout, and the status row shows `holder_frozen: false` next to `holder_flags` `[true, true]` |
| R9 freeze | Wallet report, `0xac19…ed98` (listed by blocklist.fyi as a USD1 freeze, and present in USD1's `TokenState.frozen_accounts`), USD1 passed with `--metadata` | Pass. The script followed the owner chain to the package `0x6feb…7daa` through `TokenState` `0x4859…62ed`. Two `frozen` rows for one transaction at version 7830786225, 2026-10-30 12:43:55 UTC, tx `0x1f84281dae03f7667657e2b662e26c112d58f5d7652e0ef3b6da774c141bfa34`, function `regulated_token::freeze_account`, sent by `0x15f9…aeec` (USD1's freezer role): one from the framework store flag and one from `regulated_token::is_frozen`, since USD1 sets both. The status row shows `holder_frozen: true` and `holder_flags` true. The wallet's APT balance reconciled (1 received transaction) |
| R7 owner change | USDt: metadata owner, package owner, and `usdt::admin` | Pass, no change in 2026. The metadata owner is the package `0xf73e…73cb`. The package owner and `usdt::admin` are both `0x76ff…f6fd` at both ends of the window. Unchanged after the dependency-package change |
| R7 owner change | USDC: wallet report on `0x4863…89ce` with USDt and USDC passed in `--metadata` | Pass, no change in 2026. The script found Circle's dependency package `0x98bc…aae0` and read 7 role calls and 1 pause call at both ends of the window: the USDC owner (`ownable::owner(0xbae2…)`, `0x4f45…eae4`), the upgrade admin (`manageable::admin(0xe5c5…)`, `0xd154…a6d8`), the pauser (`pausable::pauser(0xbae2…)`, `0xabd0…a1a1`), the master minter (`0x853d…49bb`), the blocklister (`0xc3b8…687b`), the metadata updater (`0x0bd3…a354`), and `stablecoin_address` (no longer read under the role-word rule). USDC was not paused at either end. The metadata owner stayed `0xe5c5…71be`, and `package_owner` is null because Circle's package is a resource account |
| R7 owner change | USD1, same run as its R9 test | Pass, no change in 2026. At both ends of the window: metadata owner `0x4859…62ed` (`TokenState`), `TokenState` owner `0x6feb…7daa` (the package), package owner `0xe567…019a`, `admin()` and `owner()` both `0xe567…019a`, pending admin `0x0`, not paused. USD1's contracts already existed before the window, so there are no creation rows. Its one recorded ownership transfer predates 2026 |
| R7 owner change | Batch scan: wallet report on `0x4863…89ce` with USDe, sUSDe, BUIDL, and TruAPT in `--metadata` | No change in 2026. The script found the packages: USDe `0x9674…24b3` and sUSDe `0xa84f…15e5` (4 role views and 2 holder flag views each, 20 dependency packages), BUIDL `0x4de5…808a` (8 role views, 1 pause view), and TruAPT `0x6f8c…bc80` (2 role views, 1 dependency) |
| R7 owner change | Paired-coin scan: wallet report on `0x4863…89ce` with USDY, amAPT, stAPT, thAPT, and sthAPT in `--metadata`, with the paired-coin fallback | All five resolved to their coin package. Amnis `0x111a…542a` (amAPT, stAPT): 9 role views, no change. Thala `0xfaf4…31f6` (thAPT, sthAPT, depending on ThalaManager `0x93aa…2a8d`): 1 role view and 1 pause view, with one `role_changed` row per asset for `pool_router::get_most_underutilized_pool`, which is not a control (see Issuer controls); the role-word rule now leaves it out. The pause did not change. Ondo `0xcfea…53cc` (USDY): no role or pause views. So no control change in 2026 |
| R7 owner change | Role-word rerun: wallet report on `0x4863…89ce` with all 12 assets above in `--metadata`, before `master`, `issuer`, `agent`, `exchange`, and `whitelist` were role words | No change in 2026, and the only admin row was the USDt freeze at version 7891743722. Role views read: USDC 6, USD1 5, amAPT and stAPT 3 each, USDt, BUIDL, USDe, and sUSDe 1 each, and TruAPT, thAPT, sthAPT, and USDY 0. Package owners unchanged: USDt `0x76ff…f6fd`, USD1 `0xe567…019a`, BUIDL `0x9184…977b`, USDe and sUSDe `0x84c7…76b9` (the same address `oapp_core::get_admin` returns) |
| R7 owner change | Role-field rerun: the same run with role fields and the added role words | No change in 2026, and the only admin row was again the USDt freeze at version 7891743722. Role fields read, all unchanged at both ends: BUIDL `trust_service::Roles` at `0x1489…c033` (`master` `0x9184…977b`, the same address that owns BUIDL's package; `issuers` `[0x193e…6299]`; `transfer_agents` `[0xe2a4…29c4]`; `exchanges` `[]`), TruAPT `staker::Settings` (`admin` `0x5e10…481b`, the same address `staker::whitelist` returns; no pending admin), Amnis `AmnisGovernance.admin` `0x2bfb…8ffe` and `AmnisPegging.operator` `0xf11d…9508`, and USDt `usdt::Management.pending_admin` `0x0`. Role views added: Amnis `governance::whitelistor` (`0xd351…98d6`) and TruAPT `staker::whitelist`. USD1 and USDC have no role fields beyond their role views. In all, 38 role views and fields, 5 package owners, and the metadata and object owners of 11 assets from 9 issuers |
| R10 blocklist | USDC, same runs | Mechanism found, no positive case. The script found `blocklistable::is_blocklisted` on its own and read `False -> False` for the test wallet. Circle's Aptos blocklist holds 0 addresses (`BlocklistState.blocklist.length` is 0), and blocklist.fyi lists no USDC events on Aptos, so no public wallet exists to test a blocklisting. The read and search path is the one that found the USDt and USD1 freezes |

Before the issuer-controls change, the USDt freeze was found only by passing `usdt::is_frozen` with `--blocklist-views`. That run read only the sending flag and labeled the change `blocklisted`.

No Aptos asset tested so far has an owner or role change in 2026, across USDt, USDC, USD1, USDe, sUSDe, BUIDL, TruAPT, amAPT, stAPT, thAPT, and sthAPT. USDY's controls could not be read. The search that would find one is the same one that found the USDt and USD1 freezes, so R7 is detectable on Aptos without a 2026 case to show. R7 positive cases exist on BNB (see the BNB report).

## 2. Streams with a filter: aptos-stream-filter.js

The filter reads the **Block with Transactions** dataset (Beta). Each block in that dataset has the same fields as `/v1/blocks/by_height/{height}?with_transactions=true`: `block_height`, `block_hash`, `block_timestamp`, `first_version`, `last_version`, and every transaction with its events and state changes (`changes`). Table item writes arrive as raw BCS, with `data` null.

### What it writes

Every delivery produces one message, rows or not:

```
{"from_block_height": …, "to_block_height": …,
 "blocks": [{"block_height", "block_hash", "timestamp_utc", "first_version", "last_version",
             "transactions", "user_transactions"}, …],
 "rows": [...]}
```

The rows are:
- **`transfer` and `fee`** for each wallet in `WALLETS`, in every transaction where the wallet is the sender, the fee payer, or the owner of a deposit or withdrawal. Same fields and logic as `aptos-report.py`, plus `wallet`.
- **`supply`** for each asset in `ASSETS`, in every transaction that writes its supply. The amount is the asset's deposits less its withdrawals in the transaction; `supply_after` is the value written.
- **`state`** for the writes that can carry an admin change (see Rows).

The `blocks` list is what makes completeness checkable: `compare-aptos.py` confirms that every height in the range arrived, that each block's first version follows the previous block's last, and that each block held `last_version − first_version + 1` transactions.

### Configuring the filter

At the top of `aptos-stream-filter.js`:
- **`WALLETS`**: the wallets to report on. It ships with the four public test wallets used below (R14: public wallets only). Replace them with the wallets to report on.
- **`ASSETS`**: the assets whose mints and burns to report and whose controls to watch, by metadata address, each with its `symbol`, `decimals`, and `control` addresses. It ships with USDt, USDC, and USD1. To build entries for other assets from an `aptos-report.py` run's status rows:

  ```
  python aptos/compare-aptos.py --print-config out/aptos_r7_fields.jsonl
  ```

  The run must come from the current script, which writes `decimals` on status rows. The control addresses it prints are the package, the objects on the owner chain, and every address that a role call, pause call, or role field names.

### Why Streams for this

- **One pass for every wallet.** Each block is read once for all listed wallets. The RPC script runs version searches, balance reads, and transaction fetches per wallet.
- **Nothing to search for.** The stream sees every event in every block. This removes three RPC limits:
  - an asset the wallet only received is captured without `--metadata`
  - a transaction the wallet sponsors as fee payer is captured directly
  - the balance-search assumption is not needed
- **Every mint and burn.** A busy asset such as USDC hits the supply report's `--max-changes`; the stream writes a supply row for each change without a search.
- **Live and historical from one filter.** The same filter backfills the window and then keeps up with new blocks.

### How stream rows differ from RPC rows

| | `aptos-report.py` | Stream |
|---|---|---|
| `wallet` field | Not present (one wallet per run) | Present |
| `discovered_by` / `source` | `sent`, `balance_change`, or `supply_change` / `Quicknode Aptos REST` | `stream` / `Quicknode Streams` |
| `symbol`, `amount` | Every fungible asset, from its metadata | APT and the assets in `ASSETS`; null otherwise |
| `amount_base_units`, `fee_octas`, `fee_detail` numbers | Integers | Strings, as the payload delivers them (`compare-aptos.py` compares them as numbers) |
| Store owner | From the `ObjectCore` write, falling back to the wallet's known primary stores | From the `ObjectCore` write only |
| Supply change | Supply before and after the version | Deposits less withdrawals in the transaction, and the supply written |
| `admin`, `status` rows | Present | Not present; `state` rows record the writes instead |
| Blocks | Not reported | One entry per block |

Where the two can legitimately differ:
- A wallet that pays gas for another sender, or whose deposit and withdrawal of an asset cancel out in one search interval, can have stream rows the RPC search did not find. Those show as `stream only`.
- The RPC side finds an asset's movements only for the assets it tracked; the stream sees every asset. Pass every asset the wallet holds with `--metadata` to compare a wallet fully.

### Setting up the stream in the Quicknode dashboard

1. Open **Streams** in the Quicknode dashboard and click **+ New Stream**.
2. Name the stream and select **Aptos Mainnet**.
3. On the same step, set the range:
   - **Start** and **End**: the test block range from the next section, or for the full report, start at block **551962571** (the first Aptos block of 2026: 2026-01-01 00:00:00.035894 UTC, first version 4029728067) and leave the end open.

   Set the batch size (blocks per delivery) here too. Click **Next**.
4. Select the **Block with Transactions** dataset (Beta). Click **Fetch payload** to preview a block.
5. Click **Customize your payload** to open the filter editor. Choose JavaScript, replace the code with the contents of `aptos-stream-filter.js`, and click **Run test**. Every block returns a message with its `blocks` entry; to see rows, test with a block that holds a known transaction of one of the wallets.

   Save the filter.
6. Select the destination. For PostgreSQL, fill in **Host**, **Port**, **Database**, **Schema**, **Username**, **Password**, **Table**, and **Use SSL**, then click **Check Connection**.
7. Click **Create a Stream**. The Streams dashboard shows deliveries and logs, and lets you pause the stream or change its settings.

The table must exist before the stream starts. The tests used this layout. The table name `aptos_streams` is an example; if yours differs, use it in the commands below:

```sql
CREATE TABLE public.aptos_streams (
    from_block_number bigint NOT NULL,
    to_block_number bigint NOT NULL,
    network character varying NOT NULL,
    stream_id uuid NOT NULL,
    data jsonb NOT NULL,
    CONSTRAINT aptos_streams_pkey PRIMARY KEY (from_block_number, to_block_number, network)
);
```

Each delivery lands as one row: `from_block_number` and `to_block_number` hold its first and last block, and `data` holds the filter's output. The [PostgreSQL destination page](https://www.quicknode.com/docs/streams/destinations/postgresql) gives the layout the destination expects; check it against this one before creating a table for a new stream.

Streams bills API credits per block processed, whatever the filter returns. The [API Credits Calculator](https://www.quicknode.com/docs/streams/billing) estimates the cost of a range.

### Testing the stream against aptos-report.py

Two short tests, each around one of the freezes found in section 1, so that both cover an admin change as well as fees and transfers:

| Test | Around | Blocks | What it exercises |
|---|---|---|---|
| A | Version 7891743722, Tether's USDt freeze of `0x4863…89ce` (2026-11-04 03:11:25 UTC), in block 1159962728 | 1159962478 to 1159962978 | An issuer freeze list (no framework flag), a multisig transaction and its fee, and any USDt, USDC, or USD1 mints and burns nearby |
| B | Version 7830786225, USD1's freeze of `0xac19…ed98` (2026-10-30 12:43:55 UTC), in block 1149337900 | 1149337650 to 1149338150 | A framework freeze (`store_frozen`) and an issuer resource write in the same transaction, and the freezer's fee |

Run them one at a time into an empty table: `compare-aptos.py` checks that the stream's blocks are contiguous, so two separate ranges in one table read as missing blocks.

**1. Set up the shell.** From the repository root:

```
export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
export PG='postgresql://<user>:<password>@<host>:5432/<database>'
USDT=0x357b0b74bc833e95a115ad22604854d6b0fca151cecd94111770e5d6ffc9dc2b
USDC=0xbae207659db88bea0cbead6da0ed00aac12edcdda169e591cd41c94180b46f3b
USD1=0x05fabd1b12e39967a3c24e91b7b8f67719a6dacee74f3c8b9fb7d93e855437d2
W1=0x4863b09914a2dd14580336ebd6d355e2dacfd38ab83f19cc52efcfce36c689ce
W2=0xd7b5cb2f635477f81a12a471c7feb4e169ba01184fbba27ccc7e0c5b9bc989b8
W3=0xac192bddf63854e9575d0383386bcbaac18f3dc0604d20b1779444d9c92bed98
W4=0x15f94a93b75f52b57fdff907d5998e0098a565ebfbe156046b3089ee4e62aeec
```

**2. Find the block ranges.** Each test covers 250 blocks either side of the freeze's block, about two minutes of chain. The table above has the ranges this gave; to recompute them:

```
python3 - <<'EOF'
import os, requests
url = os.environ["QN_APTOS_URL"].strip().rstrip("/")
url = url if url.endswith("/v1") else url + "/v1"
for name, version in (("A", 7891743722), ("B", 7830786225)):
    height = int(requests.get(f"{url}/blocks/by_version/{version}").json()["block_height"])
    print(f"{name}: version {version} is in block {height}; FROM={height - 250} TO={height + 250}")
EOF
```

**3. Clear the table.** Pause or delete any earlier Aptos stream that writes to it first, then:

```
psql "$PG" -c "TRUNCATE public.aptos_streams"
```

If other streams share the table, delete only this stream's rows instead, with the stream's ID from the dashboard:

```
psql "$PG" -c "DELETE FROM public.aptos_streams WHERE stream_id = 'STREAM_ID'"
psql "$PG" -At -c "SELECT count(*) FROM public.aptos_streams"
```

**4. Run the stream** over test A's `FROM` and `TO` (Start and End in step 3 of the dashboard setup). Wait until the dashboard shows the stream finished at `TO`.

**5. Run aptos-report.py over the same blocks.** Set `T`, `FROM`, and `TO` to the test's values from step 2, then:

```
T=a; FROM=…; TO=…
for W in $W1 $W2 $W3 $W4; do
  python aptos/aptos-report.py --address $W --metadata $USDT,$USDC,$USD1 --start-block $FROM --end-block $TO \
    > out/cmp_${T}_$W.jsonl 2> out/cmp_${T}_$W.log
done
python aptos/aptos-report.py --supply-assets $USDT,$USDC,$USD1 --start-block $FROM --end-block $TO \
  > out/cmp_${T}_supply.jsonl 2> out/cmp_${T}_supply.log
```

**6. Export the stream and compare:**

```
psql "$PG" -At -c "SELECT data FROM public.aptos_streams ORDER BY from_block_number" > out/cmp_${T}_stream.jsonl
python aptos/compare-aptos.py --stream out/cmp_${T}_stream.jsonl --supply out/cmp_${T}_supply.jsonl \
  --wallet $W1 out/cmp_${T}_$W1.jsonl --wallet $W2 out/cmp_${T}_$W2.jsonl \
  --wallet $W3 out/cmp_${T}_$W3.jsonl --wallet $W4 out/cmp_${T}_$W4.jsonl
```

Each line of the export is one delivery, so its rows sit under `rows`. To list the `state` rows the stream wrote:

```
jq -c '.rows[] | select(.record == "state")' out/cmp_${T}_stream.jsonl
```

**7. Repeat for test B:** clear the table (step 3), run the stream over B's range, and run steps 5 and 6 with `T=b` and B's `FROM` and `TO`.

What a passing run shows:
- `# stream:` every block in the range, no version gaps, and no incomplete payloads
- `# transfer`, `# fee`, and `# supply`: all rows matched, with none stream only or RPC only
- `# admin`: every RPC admin row with a stream state write in its transaction. Test A has one (the USDt freeze). Test B has two for the one USD1 transaction: the framework freeze must match a `store_frozen` write with `frozen` true, and the issuer freeze a `TokenState` resource write or a table item naming the wallet
- the second `# admin` line: how many issuer freeze and blocklist rows (those read through an issuer view) have a stream write naming the wallet, a `table_item` keyed by it or a `resource` whose `wallets` lists it. Both tests should show `1 of 1`: test A through Tether's table items, and test B through `TokenState`'s `wallets`, which needs a stream run with the filter that writes `wallets`
- `# result: MATCH`

### Stream test results (December 3, 2026)

Both tests ran with one block per delivery.

| Test | Result |
|---|---|
| A | Pass. 501 of 501 blocks, no version gaps, no incomplete payloads. Fee rows matched, including the freeze's `multisig_payload`. The range held no transfer or supply rows on either side. `# admin`: the 1 RPC admin row (the USDt freeze) has a state write in its transaction. Of the 3 stream `state` rows, 1 has no admin row: a `store_frozen` row for `0xd7b5…89b8`'s APT store, written because that owner paid the multisig transaction's gas. Second `# admin` line: `1 of 1` |
| B | Pass. 501 of 501 blocks, no version gaps, no incomplete payloads. The freezer's fee row matched. The range held no transfer or supply rows on either side. `# admin`: both RPC admin rows have a state write in the transaction, and all 4 stream `state` rows belong to it. Second `# admin` line: `0 of 1`, because this stream ran before the filter wrote `wallets`. Run test on block 1149337900 with the current filter lists `0xac19…ed98` in `TokenState`'s `wallets` (see Rows), so a rerun of the range should give `1 of 1` |

The tests settled the two payload questions:
- **A store's `ObjectCore` arrives with its `FungibleStore` write.** The filter named the owner on every `store_frozen` row: `0xd7b5…89b8`'s APT store in test A and `0xac19…ed98`'s USD1 store `0x43cb…f696` in test B. The transfer rows rely on the same pairing, but neither range had a transfer to show it.
- **How each issuer's freeze appears in the write set:**

| Issuer | Freeze | Stream rows in the freeze transaction |
|---|---|---|
| Tether (USDt), test A | Its own tables keyed by address; the framework flag is not set | Two `table_item` rows keyed by `0x4863…89ce`, with handles `0x3dab…a319` and `0x836e…2e48` and `deleted` false. `usdt::is_frozen` returns separate sending and receiving flags, and both went from false to true, so the two tables are most likely one per flag; this has not been checked against Tether's module. An unfreeze would most likely show the same keys with `deleted` true |
| USD1, test B | The framework store flag plus its own `BPlusTreeMap` in `TokenState` | `store_frozen` for `0xac19…ed98`'s USD1 store with `frozen` true, and a `TokenState` `resource` row whose `frozen_accounts` is cut at 300 characters; with the current filter, its `wallets` names the frozen wallet. Unchanged `AccessControlState` and `TokenState` `object_owner` rows arrive too: Aptos writes every member of an object's resource group when one member changes, and their values match the R7 results |

Not yet tested: `transfer` rows (including `event_index` and counterparties) and `supply` rows (including `supply_after`), since neither range had any. A third test around a USDC mint, for example inside the 2026-11-06 15:00 to 16:00 UTC hour that held 13 supply changes in the R6 test, would cover both.

## 3. State checks

The rows record what each transaction's events and writes say happened. Some of the report needs the chain's state as well. Don't treat these as optional.

| Check | What it answers | Read | RPC script | Stream |
|---|---|---|---|---|
| Balance reconciliation | Does the wallet's balance change over the window equal the rows found? | `0x1::primary_fungible_store::balance` (view function) at the version before the window and at its last version, per wallet and asset | Yes (stderr) | No |
| Symbol and decimals | Asset symbol and scaled amounts | `0x1::fungible_asset::Metadata` resource of the asset | Yes | APT and `ASSETS` only, from the filter's list |
| Framework freeze | Is the wallet's store of the asset frozen, and when did that change? | `0x1::primary_fungible_store::is_frozen` (view function) | Yes | The flag at each write (`store_frozen`); a change needs the value before the window |
| Issuer freeze and blocklist | Has the issuer frozen or blocklisted the wallet in its own list, and when did that change? | Holder flag views in the issuer's package, for example `usdt::is_frozen` or `regulated_token::is_frozen`, plus any `--blocklist-views` | Yes | The write (`resource` or `table_item`), not the flag's value. A `table_item` names the wallet, and so does a `resource` whose `wallets` lists it after a freeze or blocklisting |
| Asset controls | Who owns the asset's metadata object, each object on its owner chain, and its package, who holds each issuer role, and when did that change? | `0x1::object::owner` (view function), role views in the issuer's package and its dependencies, for example `usdt::admin` or `ownable::owner`, and role fields of the issuer's resources, for example `trust_service::Roles.master`. For a paired coin, the package comes from `0x1::coin::PairedCoinType` | Yes | Owner and role-field writes at watched addresses (`object_owner`, `resource`, `package`); a view's value is not read |
| Pause | Is the asset paused, and when did that change? | Pause views in the issuer's package and its dependencies, for example `pausable::is_paused` | Yes | The write (`resource`) at a watched address |
| Supply | The asset's supply, and the mints and burns that changed it | `0x1::fungible_asset::supply` (view function) | Yes | Yes, for `ASSETS`: every change, and the supply after it |

With the stream, add a short RPC step at report time. For each wallet and each asset that appears in its rows:
- 2 balance view calls, at the version before the window and at its last version
- 2 reads each of the framework freeze flag, each issuer flag, role, and pause call, each role field, and each owner, plus a search only where a value differs between the two ends; the stream's `state` rows say which versions to look at
- 1 metadata read, 1 read per object on the owner chain, 1 paired-coin read, 1 package registry read, and 1 ABI read per package per asset, plus one probe per one-argument view and chain address and one per resource with role fields and possible holder, cached across wallets

**This is far less RPC work than the RPC-only approach.** These reads are a fixed number per wallet and asset, whatever the window's length or the wallet's activity. `aptos-report.py` instead searches the whole window for each wallet:
- version searches to page its sent transactions
- balance reads that halve every gap between its sends until each change is found
- a fetch of every transaction it finds

So its request count grows with the window and the activity, while Streams carries the transactions and the RPC step only confirms state at the two ends.

This needs the same archive endpoint as `aptos-report.py`, since it reads at past ledger versions. `aptos-report.py` makes these reads today as part of a full run but has no state-only mode yet, so this step would be new code. It is a small amount, built from the script's existing `balance()`, `view()`, `resource()`, `issuer_controls()`, `paired_coin()`, and `asset_info()` functions.
