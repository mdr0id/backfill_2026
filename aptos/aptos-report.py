#!/usr/bin/env python3
"""
Aptos wallet and asset report over Quicknode RPC, without a full-chain scan.

Wallet report (--address). For one wallet and a time window (default 2026-01-01T00:00:00Z to now) this finds:
  - every transaction the wallet sent, from the account's transaction summaries, which include
    nonce-based (orderless) transactions that the sequence-numbered transaction list leaves out
  - every other transaction that changed the wallet's balance of a tracked asset, found by
    binary-searching historical balances between the wallet's sent transactions
  - every version at which, for a tracked asset, the wallet was frozen or unfrozen (by the framework's
    store flag or by an issuer flag view) or one of the asset's controls changed (see Issuer controls),
    and at which a --blocklist-views flag for the wallet changed, found by binary-searching those
    values over the window
and writes JSON Lines to stdout:
  transfer  one row per asset movement in or out of the wallet, with its counterparty and the index of its
            event in the transaction. kind is mint or burn where the transaction wrote the asset's supply
            and the movement has no opposite leg of the same asset in the transaction, otherwise transfer
  fee       one row per transaction hash: net fee after storage refunds, and who paid it
  admin     one row per freeze, unfreeze, blocklisting, owner change, role change, or pause found
  status    at the window's last version: per tracked asset, its controls, decimals, and supply, whether
            the wallet's store is frozen, and what each issuer flag view returns for the wallet; per
            --blocklist-views function, whether it lists the wallet
Every transfer, fee, and admin row also carries the transaction's sender, the multisig account it
executed for (if any), and its replay protection (sequence_number or nonce). On stderr it prints a
reconciliation per asset: the wallet's balance change over the window against the transfers and fees
found. A mismatch means activity the report missed.

The balance search assumes the wallet's balances only rise between its own transactions. Gas the
wallet pays for other senders' transactions (fee payer) breaks that: a sponsored fee exactly offset
by a deposit inside one search interval would go unseen. Stderr counts sponsored transactions so
those runs can be cross-checked against an indexer.

Supply report (--supply-assets). For each fungible asset given, this reads its supply at the version
before the window and at its last version, finds each version where the supply changed (up to
--max-changes per asset) and each version where one of the asset's controls changed, and writes:
  supply    one row per supply change: mint or burn, the amount, the supply after it, and the accounts
            whose stores moved the asset in that direction in the transaction
  admin     one row per control change
  status    one row per asset at the window's last version: its controls, decimals, and supply

Issuer controls. The framework's store flag is not the only way an issuer freezes or administers an
asset: Tether's USDt keeps its own freeze list (usdt::is_frozen returns sending and receiving flags)
and its own admin (usdt::admin), Circle's USDC keeps its owner, upgrade admin, and pause in a separate
package it depends on (ownable, manageable, pausable), and USD1's metadata object is owned by a
TokenState object that the regulated_token package owns. The package that issues an asset owns its
metadata object, directly or through such objects, so for each asset the script follows the owner chain
up to the first address that publishes modules. A coin migrated from the legacy coin standard, such as
Ondo's USDY or Amnis's amAPT, is the exception: the framework owns its paired metadata object from 0xa,
so its package is the account that published the coin type, named by the metadata's
0x1::coin::PairedCoinType resource. The script reads the ABIs of that package and of the non-framework
packages it depends on, and checks, without being told their names:
  - holder flag views (issuing package): take one address, return bools, named with frozen,
    blocklist, blacklist, or denylist
  - role views: return one address, are named with a role word (ROLE_WORDS), and take either nothing
    (issuing package) or one address or object, called with the asset's address, each object on the
    chain, and the package's address (issuing package and dependencies)
  - role fields (issuing package): fields of its key resources that hold an address, a vector of
    addresses, or an optional address, are named with a role word, and have no role view of the same
    name, such as BUIDL's trust_service::Roles.master or TruAPT's staker::Settings.admin. Each resource
    is read where it is held: at an address on the owner chain or one that a view of the package
    taking nothing returns, such as BUIDL's trust_service::trust_data_store_address
  - pause views: return one bool, named with paused, called the same way as role views
  - the owner of each object on the chain, and of the package where the package is an object
alongside the owner of the metadata object itself.

Every search halves a range of versions until it finds each version where a value changed. A value
that changes and changes back between two reads is not seen.

The window is a time range (--start, --end) or a block range (--start-block, --end-block). A block range
covers exactly the blocks a Quicknode Stream delivers for the same heights, so compare-aptos.py can pair
the two row for row.

Usage
  export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
  python aptos-report.py --address 0x... [--start ISO] [--end ISO] [--metadata 0x...,0x...]
                         [--blocklist-views 0x...::module::function,...]
  python aptos-report.py --supply-assets 0x...,0x... [--start ISO] [--end ISO] [--max-changes N]
  either run with --start-block N --end-block M in place of --start and --end

Tracked assets: APT (0xa), every fungible asset the wallet sent in the window, and --metadata.
An asset the wallet only received, and never sent, is invisible without an indexer: pass it
with --metadata. Needs an archive endpoint, since state is read at past ledger versions.
"""
import argparse
import functools
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import requests

APT = "0x" + "0" * 63 + "a"
DEFAULT_START = "2026-01-01T00:00:00Z"
SOURCE = "Quicknode Aptos REST"
METADATA = "0x1::fungible_asset::Metadata"
OBJECT_CORE = "0x1::object::ObjectCore"
OBJECT_PARAM = "0x1::object::Object<"
FA_EVENTS = {"0x1::fungible_asset::Deposit": "in", "0x1::fungible_asset::Withdraw": "out"}
COIN_EVENTS = {"0x1::coin::CoinDeposit": "in", "0x1::coin::CoinWithdraw": "out"}
SUPPLY_TYPES = {"0x1::fungible_asset::ConcurrentSupply", "0x1::fungible_asset::Supply"}
COIN_INFO = "0x1::coin::CoinInfo<"
PAIRED_COIN = "0x1::coin::PairedCoinType"
FLAG_ACTIONS = {"frozen": ("frozen", "unfrozen"), "blocklisted": ("blocklisted", "unblocklisted"),
                "paused": ("paused", "unpaused")}
CONTROL_ACTIONS = {"owner": "ownership_transferred", "package_owner": "package_ownership_transferred",
                   "role": "role_changed"}
FLAG_WORDS = {"frozen": "frozen", "blocklist": "blocklisted", "blacklist": "blocklisted", "denylist": "blocklisted"}
# A view or field holding an address is a role only if its name says so: Thala's
# pool_router::get_most_underutilized_pool returns an address too, but it is a routing value.
ROLE_WORDS = ("owner", "admin", "manager", "pauser", "minter", "burner", "freezer", "blocklister",
              "blacklister", "denylister", "updater", "operator", "governance", "governor", "guardian",
              "master", "issuer", "agent", "exchange", "whitelist")
ROLE_FIELD_TYPES = {"address", "vector<address>", "0x1::option::Option<address>"}
FRAMEWORK = {"0x" + f"{i:x}".rjust(64, "0") for i in range(16)}  # special addresses 0x0 to 0xf
MAX_CHAIN = 3  # objects followed from the metadata object's owner toward the package
SESSION = requests.Session()


class EndpointError(Exception):
    """A connection failure, described without the endpoint URL, which holds the token."""


class EndpointHTTPError(requests.HTTPError):
    """An HTTP error status, described without the endpoint URL, which holds the token."""


def safely(send, *args, **kwargs):
    """send(*args, **kwargs), with a connection failure described without the URL."""
    try:
        return send(*args, **kwargs)
    except requests.RequestException as e:
        raise EndpointError(f"{type(e).__name__} reaching the endpoint") from None  # its message holds the URL


def raise_for_status(resp):
    """raise_for_status(resp), with a message that leaves out the URL."""
    if resp.status_code >= 400:
        raise EndpointHTTPError(f"HTTP {resp.status_code} from the endpoint", response=resp)



# ---------- helpers ----------

def aptos_url():
    url = os.environ.get("QN_APTOS_URL", "").strip().removeprefix("curl ").strip().strip("'\"").rstrip("/")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_APTOS_URL to your Quicknode Aptos endpoint URL (starting with https://).")
    return url if url.endswith("/v1") else url + "/v1"


def http(method, url, retries=6, **kwargs):
    for attempt in range(retries):
        resp = safely(SESSION.request, method, url, timeout=60, **kwargs)
        if resp.status_code != 429 and resp.status_code < 500:
            raise_for_status(resp)
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise_for_status(resp)


def apt(addr):
    return "0x" + addr.lower().removeprefix("0x").rjust(64, "0")


def primary_store(owner, metadata):
    """Owner's primary fungible store for a metadata object: sha3_256(owner | metadata | 0xFC)."""
    raw = bytes.fromhex(apt(owner)[2:]) + bytes.fromhex(apt(metadata)[2:]) + b"\xfc"
    return "0x" + hashlib.sha3_256(raw).hexdigest()


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def flag_on(value):
    """Whether a flag value is set: a bool, or a tuple of bools where any is set."""
    return any(value) if isinstance(value, tuple) else bool(value)


def call_name(via):
    """Display name of a check's view: a function, a (function, args) call, or an address."""
    if isinstance(via, tuple):
        function, args = via
        return f"{function}({', '.join(args)})" if args else function
    return via


def store_writes(tx):
    """(store address, metadata) for each FungibleStore the transaction wrote."""
    return [(apt(c["address"]), apt(c["data"]["data"]["metadata"]["inner"]))
            for c in tx.get("changes", [])
            if c.get("type") == "write_resource" and c["data"]["type"] == "0x1::fungible_asset::FungibleStore"]


def supply_writes(tx):
    """Assets whose supply the transaction wrote: fungible asset metadata addresses and coin types."""
    written = set()
    for c in tx.get("changes", []):
        if c.get("type") != "write_resource":
            continue
        rtype = c["data"]["type"]
        if rtype in SUPPLY_TYPES:
            written.add(apt(c["address"]))
        elif rtype.startswith(COIN_INFO) and rtype.endswith(">"):
            written.add(rtype[len(COIN_INFO):-1])
    return written


# ---------- chain reads ----------

def version_at(url, unix_ts):
    """First ledger version at or after unix_ts (binary search on block timestamps)."""
    info = http("GET", url)
    lo, hi = int(info["oldest_block_height"]), int(info["block_height"])
    while lo < hi:
        mid = (lo + hi) // 2
        if int(http("GET", f"{url}/blocks/by_height/{mid}")["block_timestamp"]) < unix_ts * 1_000_000:
            lo = mid + 1
        else:
            hi = mid
    return int(http("GET", f"{url}/blocks/by_height/{lo}")["first_version"])


def window(url, start_iso, end_iso, start_block=None, end_block=None):
    """The run's ledger versions [start_v, end_v].

    From the first version of --start-block, or of the first block at or after --start, to the last version of
    --end-block, or the last version before the first block at or after --end, or the latest version.
    """
    if start_block is not None:
        start_v = int(http("GET", f"{url}/blocks/by_height/{start_block}")["first_version"])
    else:
        start_v = version_at(url, to_unix(start_iso))
    if end_block is not None:
        end_v = int(http("GET", f"{url}/blocks/by_height/{end_block}")["last_version"])
    elif end_iso:
        end_v = version_at(url, to_unix(end_iso)) - 1
    else:
        end_v = int(http("GET", url)["ledger_version"])
    return start_v, end_v


def sent_transactions(url, wallet, start_v, end_v):
    """Sequence-numbered transactions the wallet sent with versions in [start_v, end_v], via the account's own list."""
    try:
        count = int(http("GET", f"{url}/accounts/{wallet}")["sequence_number"])
    except requests.HTTPError:
        return []  # the account has never sent a sequence-numbered transaction

    def version_of(seq):
        return int(http("GET", f"{url}/accounts/{wallet}/transactions", params={"start": seq, "limit": 1})[0]["version"])

    lo, hi = 0, count
    while lo < hi:
        mid = (lo + hi) // 2
        if version_of(mid) < start_v:
            lo = mid + 1
        else:
            hi = mid
    sent, seq = [], lo
    while seq < count:
        page = http("GET", f"{url}/accounts/{wallet}/transactions", params={"start": seq, "limit": 100})
        if not page:
            break
        for tx in page:
            if int(tx["version"]) > end_v:
                return sent
            sent.append(tx)
        seq += len(page)
    return sent


def summary_versions(url, wallet, start_v, end_v):
    """Versions of every transaction the wallet sent in [start_v, end_v], from its transaction summaries.

    Summaries list nonce-based (orderless) transactions as well as sequence-numbered ones.
    Returns None if the endpoint does not serve them.
    """
    versions, start = [], start_v
    while start <= end_v:
        try:
            page = http("GET", f"{url}/accounts/{wallet}/transaction_summaries",
                        params={"start_version": start, "end_version": end_v + 1, "limit": 100})
        except requests.HTTPError:
            return None
        if not page:
            break
        versions += [int(s["version"]) for s in page if start_v <= int(s["version"]) <= end_v]
        start = int(page[-1]["version"]) + 1
    return versions


def transaction(url, version):
    return http("GET", f"{url}/transactions/by_version/{version}")


@functools.lru_cache(maxsize=None)
def balance(url, wallet, metadata, version):
    body = {"function": "0x1::primary_fungible_store::balance",
            "type_arguments": [METADATA], "arguments": [wallet, metadata]}
    return int(http("POST", f"{url}/view", params={"ledger_version": version}, json=body)[0])


@functools.lru_cache(maxsize=None)
def view(url, function, type_args, args, version):
    """A view function's result list at a ledger version, or None where the call fails."""
    body = {"function": function, "type_arguments": list(type_args), "arguments": list(args)}
    try:
        return http("POST", f"{url}/view", params={"ledger_version": version}, json=body)
    except requests.HTTPError:
        return None


def asset_supply(url, asset, version):
    """0x1::fungible_asset::supply at a version, or None where the asset does not track supply."""
    out = view(url, "0x1::fungible_asset::supply", (METADATA,), (asset,), version)
    vec = out[0].get("vec") if out and isinstance(out[0], dict) else None
    return int(vec[0]) if vec else None


def asset_owner(url, asset, version):
    """0x1::object::owner of the asset's metadata object at a version."""
    out = view(url, "0x1::object::owner", (METADATA,), (asset,), version)
    return apt(out[0]) if out else None


def object_owner(url, obj, version):
    """0x1::object::owner of any object at a version, or None where the address is not an object."""
    out = view(url, "0x1::object::owner", (OBJECT_CORE,), (obj,), version)
    return apt(out[0]) if out else None


def store_frozen(url, wallet, asset, version):
    """0x1::primary_fungible_store::is_frozen for the wallet's store of the asset at a version."""
    out = view(url, "0x1::primary_fungible_store::is_frozen", (METADATA,), (wallet, asset), version)
    return bool(out[0]) if out else None


def flag_view(url, function, wallet, version):
    """An issuer view function taking one address and returning bools, at a version.

    One bool comes back as a bool, several as a tuple: Tether's usdt::is_frozen returns (sending, receiving).
    """
    out = view(url, function, (), (wallet,), version)
    if not out:
        return None
    flags = tuple(bool(v) for v in out)
    return flags if len(flags) > 1 else flags[0]


def role_view(url, function, args, version):
    """An issuer view function returning one address, called with args, at a version."""
    out = view(url, function, (), args, version)
    return apt(out[0]) if out else None


def pause_view(url, function, args, version):
    """An issuer view function returning one bool, called with args, at a version."""
    out = view(url, function, (), args, version)
    return bool(out[0]) if out else None


@functools.lru_cache(maxsize=None)
def resource(url, address, rtype, version):
    """A resource's data at a ledger version, or None where the address does not hold it."""
    try:
        return http("GET", f"{url}/accounts/{address}/resource/{rtype}", params={"ledger_version": version})["data"]
    except requests.HTTPError:
        return None


def role_field(url, rtype, field, address, version):
    """A role field of an issuer resource at a version.

    An address comes back as an address; a vector or option of addresses as a sorted tuple, so a
    reordering is not read as a change and an empty option is ().
    """
    data = resource(url, address, rtype, version)
    if data is None:
        return None
    value = data[field]
    if isinstance(value, dict):  # an option: {"vec": [] or [address]}
        value = value["vec"]
    return tuple(sorted(map(apt, value))) if isinstance(value, list) else apt(value)


@functools.lru_cache(maxsize=None)
def published_modules(url, address):
    """Modules published at an address, with their ABIs, or [] where it publishes none."""
    try:
        return http("GET", f"{url}/accounts/{address}/modules")
    except requests.HTTPError:
        return []


@functools.lru_cache(maxsize=None)
def package_deps(url, address):
    """Non-framework addresses whose packages the packages published at an address depend on."""
    try:
        registry = http("GET", f"{url}/accounts/{address}/resource/0x1::code::PackageRegistry")["data"]
    except requests.HTTPError:
        return ()
    deps = {apt(d["account"]) for p in registry["packages"] for d in p["deps"]}
    return tuple(sorted(deps - FRAMEWORK - {apt(address)}))


@functools.lru_cache(maxsize=None)
def paired_coin(url, asset):
    """The coin type a fungible asset is paired with, as 0x..::module::Type, or None where it has none.

    Read at the latest version: a pairing, once made, does not change.
    """
    try:
        coin = http("GET", f"{url}/accounts/{asset}/resource/{PAIRED_COIN}")["data"]["type"]
    except requests.HTTPError:
        return None
    name = lambda field: bytes.fromhex(coin[field].removeprefix("0x")).decode()  # module and struct names are hex
    return f"{apt(coin['account_address'])}::{name('module_name')}::{name('struct_name')}"


def takes_one_target(params):
    """Whether a view takes exactly one address or object, which an address on the owner chain can fill."""
    return len(params) == 1 and (params[0] == "address" or params[0].startswith(OBJECT_PARAM))


@functools.lru_cache(maxsize=None)
def issuer_controls(url, asset, version):
    """The controls of a fungible asset, from the ABIs of the package that issues it and its dependencies.

    The package is the first address that publishes modules on the asset's owner chain: the owner of
    its metadata object, that owner's owner, and so on for up to MAX_CHAIN objects, stopping at a
    framework address. Where the chain stops at a framework address and the asset is paired with a coin,
    the package is the account that published the coin type. Returns a dict:
      package  the package address, or None, in which case the entries after coin are empty
      coin     the coin type the asset is paired with, such as Ondo's 0xcfea..::usdy::USDY, or None
      objects  objects on the chain between the metadata object and the package, such as USD1's TokenState
      deps     non-framework packages the package depends on, such as Circle's aptos_extensions
      flags    holder flag views in the package, as (kind, function), the kind taken from FLAG_WORDS
      roles    calls returning one address with a ROLE_WORDS word in the view's name, as (function, args):
               views in the package that take nothing, and views in the package or its dependencies that
               take one address or object and answer for the asset's address, an object's address, or
               the package's address at this version
      fields   role fields of the package's resources, as (resource type, field, holder): fields of a
               ROLE_FIELD_TYPES type with a ROLE_WORDS word in the name and no role view of that name
               (field or get_field), in key resources held at this version by an address on the owner
               chain or one that a view of the package taking nothing returns
      pauses   calls returning one bool with "paused" in the view's name, found the same way as roles
    """
    objects, address = [], asset_owner(url, asset, version)
    while address and address not in FRAMEWORK and not published_modules(url, address) and len(objects) < MAX_CHAIN:
        objects.append(address)
        address = object_owner(url, address, version)
    coin = paired_coin(url, asset)
    if coin and (not address or address in FRAMEWORK):
        # The framework creates a paired coin's metadata object and owns it from 0xa, so the owner chain
        # never reaches the issuer. The coin type names the account that published it. APT's coin is
        # 0x1::aptos_coin::AptosCoin, a framework address, so APT still has no package.
        address = coin.split("::")[0]
    if not address or address in FRAMEWORK or not published_modules(url, address):
        return {"package": None, "coin": coin, "objects": (), "deps": (), "flags": (), "roles": (),
                "fields": (), "pauses": ()}
    package = address
    targets = (asset, *objects, package)
    deps = package_deps(url, package)
    flags, roles, pauses, stores = [], [], [], []
    for address in (package, *deps):
        for module in published_modules(url, address):
            abi = module.get("abi") or {}
            for fn in abi.get("exposed_functions", []):
                if not fn.get("is_view") or fn.get("generic_type_params"):
                    continue
                name = f"{apt(abi['address'])}::{abi['name']}::{fn['name']}"
                params, returns = fn["params"], fn["return"]
                if address == package and params == ["address"] and returns and set(returns) == {"bool"}:
                    kind = next((k for word, k in FLAG_WORDS.items() if word in fn["name"]), None)
                    if kind:
                        flags.append((kind, name))
                        continue
                if address == package and not params and returns == ["address"]:
                    stores.append(name)  # may name where the package keeps its resources
                if returns == ["address"] and any(word in fn["name"] for word in ROLE_WORDS):
                    found = roles
                elif returns == ["bool"] and "paused" in fn["name"]:
                    found = pauses
                else:
                    continue
                if not params and address == package:
                    found.append((name, ()))
                elif takes_one_target(params):
                    # Try the view on each address of the owner chain; keep the calls the chain answers.
                    found += [(name, (target,)) for target in targets
                              if view(url, name, (), (target,), version) is not None]

    # Role fields the package keeps without a view, such as BUIDL's trust_service::Roles.master. A field
    # named like a role view (admin for admin or get_admin) is already read through the view.
    viewed = {name.rsplit("::", 1)[1].removeprefix("get_") for name, _ in roles}
    holders = list(dict.fromkeys([*targets, *filter(None, (role_view(url, name, (), version) for name in stores))]))
    fields = []
    for module in published_modules(url, package):
        abi = module.get("abi") or {}
        for struct in abi.get("structs", []):
            if "key" not in struct["abilities"] or struct["generic_type_params"]:
                continue
            names = [f["name"] for f in struct["fields"] if f["type"] in ROLE_FIELD_TYPES
                     and any(word in f["name"] for word in ROLE_WORDS) and f["name"] not in viewed]
            if not names:
                continue
            rtype = f"{apt(abi['address'])}::{abi['name']}::{struct['name']}"
            fields += [(rtype, field, holder) for holder in holders
                       if resource(url, holder, rtype, version) is not None for field in names]
    return {"package": package, "coin": coin, "objects": tuple(objects), "deps": deps,
            "flags": tuple(sorted(flags)), "roles": tuple(sorted(roles)), "fields": tuple(fields),
            "pauses": tuple(sorted(pauses))}


def changes_in(url, wallet, metadata, lo, hi):
    """Versions v in (lo, hi] where the wallet's balance of metadata changed.

    The wallet sends nothing inside this range, so its balance can only rise (unless it pays gas
    for someone else's transaction, which report() counts): equal balances at both ends mean no
    deposits, and any difference is narrowed down by halving the range.
    """
    found, stack = [], [(lo, balance(url, wallet, metadata, lo), hi, balance(url, wallet, metadata, hi))]
    while stack:
        lo, blo, hi, bhi = stack.pop()
        if blo == bhi:
            continue
        if hi - lo == 1:
            found.append(hi)
            continue
        mid = (lo + hi) // 2
        bmid = balance(url, wallet, metadata, mid)
        stack += [(lo, blo, mid, bmid), (mid, bmid, hi, bhi)]
    return found


def value_changes(read, lo, hi, limit=None):
    """(version, before, after) for each version v in (lo, hi] where read(v) differs from read(v - 1), in order.

    Found by halving the range, so a value that changes and changes back between two reads is not seen.
    Returns (changes, complete): with a limit, the search stops after that many changes, and complete
    says whether any changed range was left unsearched.
    """
    found, stack = [], [(lo, read(lo), hi, read(hi))]
    while stack:
        lo, vlo, hi, vhi = stack.pop()
        if vlo == vhi:
            continue
        if hi - lo == 1:
            found.append((hi, vlo, vhi))
            if limit is not None and len(found) >= limit:
                return found, not any(a != b for _, a, _, b in stack)
            continue
        mid = (lo + hi) // 2
        vmid = read(mid)
        stack += [(mid, vmid, hi, vhi), (lo, vlo, mid, vmid)]  # the earlier half is searched first
    return found, True


@functools.lru_cache(maxsize=None)
def asset_info(url, asset):
    """Symbol and decimals for a fungible asset; coin types (0x..::module::Type) stay unscaled."""
    if not asset or "::" in asset:
        return None, None
    try:
        meta = http("GET", f"{url}/accounts/{asset}/resource/0x1::fungible_asset::Metadata")["data"]
        return meta["symbol"], int(meta["decimals"])
    except requests.HTTPError:
        return None, None


# ---------- state checks ----------
# A check is ((kind, (asset, via)), read): read(version) returns the value searched over the window.
# kind is a FLAG_ACTIONS or CONTROL_ACTIONS key. via is the view function for holder flags, a
# (function, args) call for roles and pauses (for a role field, ("type.field", (holder,))), the package
# address for package_owner, an object on the owner chain for that object's owner, or None.

def holder_checks(url, wallet, asset, version):
    """The wallet's flags on an asset: the framework's store freeze and each issuer holder flag view."""
    checks = [(("frozen", (asset, None)), functools.partial(store_frozen, url, wallet, asset))]
    checks += [((kind, (asset, f)), functools.partial(flag_view, url, f, wallet))
               for kind, f in issuer_controls(url, asset, version)["flags"]]
    return checks


def control_checks(url, asset, version):
    """An asset's controls: the owner of its metadata object, of each object on the owner chain, and of its
    package, each role view and role field, and each pause."""
    controls = issuer_controls(url, asset, version)
    package = controls["package"]
    checks = [(("owner", (asset, None)), functools.partial(asset_owner, url, asset))]
    checks += [(("owner", (asset, obj)), functools.partial(object_owner, url, obj)) for obj in controls["objects"]]
    if package and object_owner(url, package, version) is not None:  # a resource account has no owner
        checks.append((("package_owner", (asset, package)), functools.partial(object_owner, url, package)))
    checks += [(("role", (asset, call)), functools.partial(role_view, url, *call)) for call in controls["roles"]]
    checks += [(("role", (asset, (f"{rtype}.{field}", (holder,)))), functools.partial(role_field, url, rtype, field, holder))
               for rtype, field, holder in controls["fields"]]
    checks += [(("paused", (asset, call)), functools.partial(pause_view, url, *call)) for call in controls["pauses"]]
    return checks


def control_status(url, asset, version):
    """An asset's controls at a version, for its status row."""
    controls = issuer_controls(url, asset, version)
    package = controls["package"]
    return {"decimals": asset_info(url, asset)[1], "owner": asset_owner(url, asset, version),
            "objects": {obj: object_owner(url, obj, version) for obj in controls["objects"]},
            "package": package, "coin": controls["coin"],
            "package_owner": object_owner(url, package, version) if package else None,
            "roles": {**{call_name(call): role_view(url, *call, version) for call in controls["roles"]},
                      **{call_name((f"{rtype}.{field}", (holder,))): role_field(url, rtype, field, holder, version)
                         for rtype, field, holder in controls["fields"]}},
            "paused": {call_name(call): pause_view(url, *call, version) for call in controls["pauses"]}}


def reportable(check, before, after):
    """False where a flag view only became readable, with the flag off: its package was published in the window."""
    return not (check[0] in FLAG_ACTIONS and before is None and not flag_on(after))


def check_name(url, check):
    kind, (asset, via) = check
    return " ".join(filter(None, [asset and (asset_info(url, asset)[0] or asset), call_name(via), kind]))


def controls_note(url, asset, version):
    controls = issuer_controls(url, asset, version)
    name = asset_info(url, asset)[0] or asset
    coin = f" from paired coin {controls['coin']}" if controls["coin"] else ""
    if not controls["package"]:
        return (f"# {name}: no issuer package (no address publishing modules on the owner chain from "
                f"{asset_owner(url, asset, version)}{coin and ', nor' + coin}); framework freeze and owner only")
    via = f" via {', '.join(controls['objects'])}" if controls["objects"] else ""
    deps = f" (depends on {', '.join(controls['deps'])})" if controls["deps"] else ""
    return (f"# {name}: package {controls['package']}{coin}{via}{deps}, {len(controls['flags'])} holder flag views, "
            f"{len(controls['roles'])} role views, {len(controls['fields'])} role fields, "
            f"{len(controls['pauses'])} pause views")


# ---------- rows ----------

def tx_base(tx, discovered_by):
    payload = tx.get("payload") or {}
    # A multisig transaction is submitted by one of the owners (sender) and executes, as the multisig
    # account, the function it wraps.
    inner = payload.get("transaction_payload") or {}
    multisig = payload.get("multisig_address")
    return {"chain": "aptos", "tx_hash": tx["hash"], "version": int(tx["version"]),
            "timestamp_utc": iso(int(tx["timestamp"]) // 1_000_000), "success": tx["success"],
            "function": payload.get("function") or inner.get("function"), "payload_type": payload.get("type"),
            "sender": apt(tx["sender"]) if tx.get("sender") else None,
            "multisig_address": apt(multisig) if multisig else None,
            "replay_protection": "nonce" if tx.get("replay_protection_nonce") else "sequence_number",
            "discovered_by": discovered_by, "source": SOURCE}


def fee_row(tx, base):
    stmt = next((e["data"] for e in tx.get("events", []) if e["type"] == "0x1::transaction_fee::FeeStatement"), {})
    price, gas_used = int(tx["gas_unit_price"]), int(tx["gas_used"])
    refund = int(stmt.get("storage_fee_refund_octas", 0))
    sig = tx.get("signature") or {}
    payer = sig.get("fee_payer_address") if sig.get("type") == "fee_payer_signature" else tx["sender"]
    net = gas_used * price - refund
    return {"record": "fee", **base, "payer": apt(payer), "fee_octas": net, "fee_apt": scaled(net, 8),
            "fee_detail": {"gas_used": gas_used, "gas_unit_price": price, "storage_fee_refund_octas": refund,
                           **{k: int(stmt[k]) for k in ("execution_gas_units", "io_gas_units", "storage_fee_octas") if k in stmt}}}


def tx_legs(tx, wallet, wallet_stores):
    """(direction, owner, asset, amount, event index) for every deposit and withdrawal event in the transaction."""
    # FA events name a store, not an owner. The owner and asset come from the ObjectCore and
    # FungibleStore writes in the same transaction (both live in the store's resource group).
    owners = {apt(c["address"]): apt(c["data"]["data"]["owner"]) for c in tx.get("changes", [])
              if c.get("type") == "write_resource" and c["data"]["type"] == OBJECT_CORE}
    metas = dict(store_writes(tx))
    legs = []
    for index, ev in enumerate(tx.get("events", [])):
        data = ev["data"]
        if ev["type"] in FA_EVENTS:
            store = apt(data["store"])
            owner = owners.get(store) or (wallet if store in wallet_stores else None)
            asset = metas.get(store) or wallet_stores.get(store)
            legs.append((FA_EVENTS[ev["type"]], owner, asset, int(data["amount"]), index))
        elif ev["type"] in COIN_EVENTS:
            legs.append((COIN_EVENTS[ev["type"]], apt(data["account"]), data["coin_type"], int(data["amount"]), index))
    return legs


def leg_kind(legs, direction, asset, supplied):
    """mint or burn where the transaction wrote the asset's supply and no leg of the asset runs the other way."""
    if asset not in supplied:
        return "transfer"
    opposite = "out" if direction == "in" else "in"
    if any(a == asset and d == opposite for d, _, a, *_ in legs):
        return "transfer"
    return "mint" if direction == "in" else "burn"


def parse_tx(url, tx, wallet, wallet_stores, discovered_by):
    legs = tx_legs(tx, wallet, wallet_stores)
    supplied = supply_writes(tx)
    base = tx_base(tx, discovered_by)
    rows = []
    for direction, owner, asset, amount, index in legs:
        if owner != wallet:
            continue
        others = sorted({o for d, o, a, *_ in legs if a == asset and d != direction and o and o != wallet})
        symbol, decimals = asset_info(url, asset)
        rows.append({"record": "transfer", **base, "direction": direction,
                     "kind": leg_kind(legs, direction, asset, supplied), "asset": asset, "symbol": symbol,
                     "amount_base_units": amount, "amount": scaled(amount, decimals),
                     "counterparty": others[0] if len(others) == 1 else (others or None), "event_index": index})
    rows.append(fee_row(tx, base))
    return rows


def admin_row(url, check, version, before, after, subject):
    """An admin row for a change found by a state search, with the transaction at that version."""
    kind, (asset, via) = check
    row = {"record": "admin", **tx_base(transaction(url, version), "state_change")}
    if kind in CONTROL_ACTIONS:
        return {**row, "action": CONTROL_ACTIONS[kind], "asset": asset,
                "view": call_name(via) if kind == "role" else None,
                "package": via if kind == "package_owner" else None,
                "object": (via or asset) if kind == "owner" else None, "subject": after, "previous": before}
    if kind == "paused":
        _, args = via
        subject = args[0] if args else asset  # the paused object, not the wallet
    on, off = FLAG_ACTIONS[kind]
    return {**row, "action": on if flag_on(after) else off, "asset": asset, "view": call_name(via),
            "subject": subject, "previous": None, "flags": list(after) if isinstance(after, tuple) else None,
            "previous_flags": list(before) if isinstance(before, tuple) else None}


# ---------- reports ----------

def report(url, wallet, start_iso, end_iso, extra_metadata, blocklist_views, workers, start_block=None, end_block=None):
    start_v, end_v = window(url, start_iso, end_iso, start_block, end_block)
    with ThreadPoolExecutor(workers) as pool:
        # Sequence-numbered sends from the account's list, plus nonce-based sends from its summaries.
        sent = sent_transactions(url, wallet, start_v, end_v)
        listed = {int(tx["version"]) for tx in sent}
        summarized = summary_versions(url, wallet, start_v, end_v)
        if summarized is None:
            print("# warning: endpoint serves no transaction summaries, so nonce-based transactions the wallet "
                  "sent are not listed and the balance search assumes there are none", file=sys.stderr)
        else:
            if listed - set(summarized):
                print(f"# warning: transaction summaries left out {len(listed - set(summarized))} sent transactions",
                      file=sys.stderr)
            sent += pool.map(lambda v: transaction(url, v), sorted(set(summarized) - listed))
            sent.sort(key=lambda tx: int(tx["version"]))
        sent_versions = [int(tx["version"]) for tx in sent]

        # Track APT, every asset the wallet moved in its own transactions, and --metadata.
        assets = {APT, *map(apt, extra_metadata)}
        for tx in sent:
            assets |= {meta for store, meta in store_writes(tx) if primary_store(wallet, meta) == store}
        wallet_stores = {primary_store(wallet, a): a for a in assets}

        # Segments between the wallet's own transactions, where its balances can only rise.
        bounds = [start_v - 1, *sent_versions]
        segments = []
        for asset in assets:
            for i, lo in enumerate(bounds):
                hi = bounds[i + 1] - 1 if i + 1 < len(bounds) else end_v
                if hi > lo:
                    segments.append((asset, lo, hi))
        found = set().union(*pool.map(lambda s: changes_in(url, wallet, *s), segments)) - set(sent_versions)
        found_txs = list(pool.map(lambda v: transaction(url, v), sorted(found)))

        # Freezes, blocklistings, and control changes, from the values at each version.
        checks = []
        for asset in sorted(assets):
            checks += holder_checks(url, wallet, asset, end_v) + control_checks(url, asset, end_v)
        checks += [(("blocklisted", (None, f)), functools.partial(flag_view, url, f, wallet)) for f in blocklist_views]
        state = list(pool.map(lambda c: value_changes(c[1], start_v - 1, end_v)[0], checks))

    txs = sorted([(tx, "sent") for tx in sent] + [(tx, "balance_change") for tx in found_txs],
                 key=lambda pair: int(pair[0]["version"]))
    explained = defaultdict(int)
    sponsored = 0
    for tx, how in txs:
        for row in parse_tx(url, tx, wallet, wallet_stores, how):
            print(json.dumps(row), flush=True)
            if row["record"] == "transfer" and row["asset"]:
                explained[row["asset"]] += row["amount_base_units"] * (1 if row["direction"] == "in" else -1)
            elif row["record"] == "fee" and row["payer"] == wallet:
                explained[APT] -= row["fee_octas"]
                sponsored += row["sender"] != wallet

    for (check, _), changes in zip(checks, state):
        for version, before, after in changes:
            if reportable(check, before, after):
                print(json.dumps(admin_row(url, check, version, before, after, wallet)), flush=True)
    for asset in sorted(assets):
        supply = asset_supply(url, asset, end_v)
        print(json.dumps({"record": "status", "chain": "aptos", "version": end_v, "asset": asset,
                          "symbol": asset_info(url, asset)[0], **control_status(url, asset, end_v),
                          "supply": None if supply is None else str(supply), "holder": wallet,
                          "holder_frozen": store_frozen(url, wallet, asset, end_v),
                          "holder_flags": {f: flag_view(url, f, wallet, end_v)
                                           for _, f in issuer_controls(url, asset, end_v)["flags"]},
                          "view": None, "source": SOURCE}), flush=True)
    for function in blocklist_views:
        print(json.dumps({"record": "status", "chain": "aptos", "version": end_v, "asset": None, "symbol": None,
                          "holder": wallet, "view": function,
                          "blocklisted": flag_view(url, function, wallet, end_v), "source": SOURCE}), flush=True)

    nonce_sent = sum(1 for tx in sent if tx.get("replay_protection_nonce"))
    print(f"# versions {start_v}..{end_v}: {len(sent)} sent ({nonce_sent} nonce-based), "
          f"{len(found)} found by balance change", file=sys.stderr)
    if sponsored:
        print(f"# note: the wallet paid gas for {sponsored} transactions sent by others; a sponsored fee exactly "
              "offset by a deposit inside one search interval would be missed, so cross-check APT against an indexer",
              file=sys.stderr)
    for asset in sorted(assets):
        actual = balance(url, wallet, asset, end_v) - balance(url, wallet, asset, start_v - 1)
        status = "OK" if actual == explained[asset] else f"MISMATCH by {actual - explained[asset]}"
        name = asset_info(url, asset)[0] or asset
        print(f"# {name}: balance change {actual}, explained {explained[asset]} -> {status}", file=sys.stderr)
    for asset in sorted(assets):
        print(controls_note(url, asset, end_v), file=sys.stderr)
    for (check, read), changes in zip(checks, state):
        print(f"# {check_name(url, check)}: {read(start_v - 1)} -> {read(end_v)}, {len(changes)} changes",
              file=sys.stderr)


def supply_report(url, assets, start_iso, end_iso, max_changes, workers, start_block=None, end_block=None):
    start_v, end_v = window(url, start_iso, end_iso, start_block, end_block)
    print(f"# versions {start_v}..{end_v}", file=sys.stderr)
    for asset in assets:
        symbol, decimals = asset_info(url, asset)
        name = symbol or asset
        s0, s1 = asset_supply(url, asset, start_v - 1), asset_supply(url, asset, end_v)
        if s0 is None or s1 is None:
            print(f"# {name}: supply not readable (not a fungible asset, or it does not track supply); skipped",
                  file=sys.stderr)
            continue
        changes, complete = value_changes(functools.partial(asset_supply, url, asset), start_v - 1, end_v,
                                          limit=max_changes)
        controls = control_checks(url, asset, end_v)
        with ThreadPoolExecutor(workers) as pool:
            txs = list(pool.map(lambda c: transaction(url, c[0]), changes))
            control_changes = list(pool.map(lambda c: value_changes(c[1], start_v - 1, end_v)[0], controls))

        total = 0
        for (version, before, after), tx in zip(changes, txs):
            if before is None or after is None:
                print(f"# warning: {name} supply unreadable around version {version}; change skipped", file=sys.stderr)
                continue
            delta = after - before
            total += delta
            direction = "in" if delta > 0 else "out"
            accounts = sorted({o for d, o, a, *_ in tx_legs(tx, None, {}) if a == asset and d == direction and o})
            print(json.dumps({"record": "supply", **tx_base(tx, "supply_change"), "asset": asset, "symbol": symbol,
                              "kind": "mint" if delta > 0 else "burn", "amount_base_units": str(abs(delta)),
                              "amount": scaled(abs(delta), decimals), "supply_after": str(after),
                              "accounts": accounts}), flush=True)
        for (check, _), found in zip(controls, control_changes):
            for version, before, after in found:
                if reportable(check, before, after):
                    print(json.dumps(admin_row(url, check, version, before, after, None)), flush=True)
        print(json.dumps({"record": "status", "chain": "aptos", "version": end_v, "asset": asset, "symbol": symbol,
                          **control_status(url, asset, end_v), "supply": str(s1), "source": SOURCE}), flush=True)

        state = "complete" if complete else f"INCOMPLETE: stopped at --max-changes {max_changes}; use Streams for this asset"
        print(f"# {name}: supply {s0} -> {s1}, {len(changes)} changes summing to {total} ({state})", file=sys.stderr)
        print(controls_note(url, asset, end_v), file=sys.stderr)
        for (check, read), found in zip(controls, control_changes):
            print(f"# {check_name(url, check)}: {read(start_v - 1)} -> {read(end_v)}, {len(found)} changes",
                  file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--address", help="wallet to report on")
    mode.add_argument("--supply-assets", help="fungible asset metadata addresses for the supply report, comma-separated")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest ledger version")
    parser.add_argument("--start-block", type=int, help="first block height of the window, in place of --start")
    parser.add_argument("--end-block", type=int, help="last block height of the window, in place of --end")
    parser.add_argument("--metadata", default="", help="extra fungible asset metadata addresses, comma-separated")
    parser.add_argument("--blocklist-views", default="",
                        help="extra issuer view functions taking one address and returning bools, comma-separated, "
                             "for issuers whose package the script does not find on its own")
    parser.add_argument("--max-changes", type=int, default=1000, help="supply changes to find per asset (supply report)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    url = aptos_url()
    if args.address:
        report(url, apt(args.address), args.start, args.end, [m for m in args.metadata.split(",") if m],
               [f.strip() for f in args.blocklist_views.split(",") if f.strip()], args.workers,
               args.start_block, args.end_block)
    else:
        supply_report(url, [apt(a) for a in args.supply_assets.split(",") if a.strip()], args.start, args.end,
                      args.max_changes, args.workers, args.start_block, args.end_block)


if __name__ == "__main__":
    main()
