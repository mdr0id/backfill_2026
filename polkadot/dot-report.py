#!/usr/bin/env python3
"""
Polkadot Asset Hub wallet and asset report over Quicknode RPC, without a full-chain scan.

Since the Asset Hub migration, DOT balances, USDT (asset 1984) and USDC (asset 1337) live on Asset Hub, which
Quicknode serves at the endpoint's /asset-hub path. Substrate RPC has no index from an account to its extrinsics, so
the report finds the blocks that touched the wallet by binary-searching its state over the window: its System.Account
entry (nonce, free and reserved DOT), its proxies, and for each asset given its Assets.Account entry (balance and
status) and the asset roles it holds. Every extrinsic the wallet signs raises its nonce, which only goes back to 0
when the account is removed (reaped), and a wallet without proxies can only lose DOT or an asset through an extrinsic
it signs, so for such a wallet the search finds every block where any of that changed. The block's System.Events then
give each movement, its counterparty, and the extrinsic it came from.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the finalized head).
JSON Lines rows:
    transfer     one row per Balances or Assets event that moved the wallet's DOT or a listed asset. DOT kinds:
                 transfer, fee_withdraw (the fee charged up front when the wallet signs), fee_refund (the part
                 returned after the call), deposit, withdraw, minted, burned, dust_lost, slashed, and the other
                 Balances events that change free plus reserved. Asset kinds: transfer, transfer_approved, mint,
                 burn, deposit, withdraw
    fee          one row per extrinsic the wallet paid for: TransactionPayment.TransactionFeePaid actual_fee (tip
                 included), or AssetTxFeePaid where the fee was paid in another asset
    admin        a proxy added to or removed from the wallet (proxy_added, proxy_removed; a proxy of type Any is
                 control of the account), the wallet's asset account frozen, blocked or thawed (account_frozen,
                 account_blocked, account_thawed), and an asset role (owner, issuer, admin, freezer) gained or lost
    unexplained  a block where the wallet's DOT or asset balance changed by more than its events account for
    status       at the window's last block: whether the account exists, nonce, free, reserved and frozen DOT,
                 proxies, for each asset the balance, status and roles held, and the heights where it was reaped

Asset report (--supply-assets): for each asset, every block where its supply, roles or status changed. Supply rows for
each event that changes the supply: Assets.Issued (mint) and Assets.Burned (burn), which the issuer and holders call,
and Assets.Deposited (deposit) and Assets.Withdrawn (withdraw), which the runtime emits when it credits or debits an
account outside a transfer, such as a fee paid in the asset or a cross-chain transfer. Admin rows for each role or
status change, and a status row with the supply at both ends. "dot" gives Balances.TotalIssuance at both ends.

Reconciliation. Stderr prints, per asset, the wallet's balance change over the window against the rows found, and the
nonce change against the fee rows (not compared where the account was reaped, which resets the nonce). Fee rows are
not counted in the balance: fee_withdraw and fee_refund are the movements, and the fee is what the two leave paid. The
asset report prints the supply change against the supply rows.

The window is a time range (--start, --end) or a height range (--start-height, --end-height). Errors never include
the endpoint URL, which holds its token.

Usage
  export QN_DOT_URL=https://<name>.dot-mainnet.quiknode.pro/<token>/
  python polkadot/dot-report.py --address <SS58 or 0x public key> [--assets 1984,1337] [--start ISO] [--end ISO]
  python polkadot/dot-report.py --supply-assets dot,1984,1337 [--start ISO] [--end ISO]
Needs: pip install requests scalecodec xxhash
"""
import argparse
import functools
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit

import requests
import xxhash
from scalecodec.base import RuntimeConfigurationObject, ScaleBytes
from scalecodec.type_registry import load_type_registry_preset
from scalecodec.utils.ss58 import ss58_decode, ss58_encode

DEFAULT_START = "2026-01-01T00:00:00Z"
SOURCE = "Quicknode Polkadot Asset Hub RPC"
CHAIN = "polkadot-asset-hub"
DOT_DECIMALS = 10
SS58_PREFIX = 0  # Polkadot addresses start with 1
ROLES = ("owner", "issuer", "admin", "freezer")
DOT_EFFECTS = {  # Balances event: ((account field, sign on free plus reserved), ...)
    "Transfer": (("from", -1), ("to", 1)),
    "Deposit": (("who", 1),), "Withdraw": (("who", -1),),
    "Minted": (("who", 1),), "Burned": (("who", -1),),
    "Restored": (("who", 1),), "Suspended": (("who", -1),),
    "Slashed": (("who", -1),), "DustLost": (("account", -1),), "BurnedHeld": (("who", -1),),
    "ReserveRepatriated": (("from", -1), ("to", 1)),
    "TransferOnHold": (("source", -1), ("dest", 1)), "TransferAndHold": (("source", -1), ("dest", 1)),
}
ASSET_EFFECTS = {  # Assets event: ((account field, sign on the balance), ...)
    "Transferred": (("from", -1), ("to", 1)),
    "TransferredApproved": (("owner", -1), ("destination", 1)),
    "Issued": (("owner", 1),), "Burned": (("owner", -1),),
    "Deposited": (("who", 1),), "Withdrawn": (("who", -1),),
}
ASSET_KINDS = {"Transferred": "transfer", "TransferredApproved": "transfer_approved", "Issued": "mint",
               "Burned": "burn", "Deposited": "deposit", "Withdrawn": "withdraw"}
SUPPLY_EFFECTS = {  # Assets event that changes the supply: (kind, sign, account field)
    "Assets.Issued": ("mint", 1, "owner"), "Assets.Burned": ("burn", -1, "owner"),
    "Assets.Deposited": ("deposit", 1, "who"), "Assets.Withdrawn": ("withdraw", -1, "who"),
}
SESSION = requests.Session()
TARGET = {"url": None, "headers": {}}
RUNTIMES = {}


# ---------- helpers ----------

class RpcError(Exception):
    pass


def http(payload, retries=6):
    for attempt in range(retries):
        try:
            resp = SESSION.post(TARGET["url"], headers=TARGET["headers"], json=payload, timeout=120)
        except requests.RequestException as e:
            raise RuntimeError(f"{type(e).__name__} reaching the endpoint") from None  # its message holds the URL
        if resp.status_code != 429 and resp.status_code < 500:
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code} from the endpoint")
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise RuntimeError(f"HTTP {resp.status_code} from the endpoint after {retries} tries")


def rpc(method, params=None):
    out = http({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
    if "error" in out:
        raise RpcError(f"{method}: {json.dumps(out['error'])[:300]}")
    return out["result"]


def connect():
    """Point requests at Asset Hub: the /asset-hub path with the token in the URL, or with the token in x-token."""
    base = os.environ.get("QN_DOT_URL", "").strip().strip("'\"").rstrip("/")
    if not base.startswith(("http://", "https://")):
        sys.exit("Set QN_DOT_URL to your Quicknode Polkadot endpoint URL (starting with https://).")
    parts = urlsplit(base)
    token = parts.path.strip("/")
    tries = [(base + "/asset-hub", {}, "token in path")]
    if token:
        tries.append((f"{parts.scheme}://{parts.netloc}/asset-hub", {"x-token": token}, "token in x-token header"))
    for url, headers, how in tries:
        TARGET.update(url=url, headers=headers)
        try:
            chain = rpc("system_chain")
        except (RuntimeError, RpcError, ValueError):
            continue
        if "asset hub" in chain.lower():
            print(f"# endpoint: {chain} ({how})", file=sys.stderr)
            return
    sys.exit("No Polkadot Asset Hub JSON-RPC at this endpoint's /asset-hub path; run polkadot/dot-probe.py.")


def twox128(name):
    return b"".join(xxhash.xxh64(name.encode(), seed=i).intdigest().to_bytes(8, "little") for i in (0, 1)).hex()


def twox64_concat(data):
    return xxhash.xxh64(data, seed=0).intdigest().to_bytes(8, "little").hex() + data.hex()


def blake2_128_concat(data):
    return hashlib.blake2b(data, digest_size=16).hexdigest() + data.hex()


def storage_key(pallet, item, *keys, hasher=blake2_128_concat):
    return "0x" + twox128(pallet) + twox128(item) + "".join(hasher(k) for k in keys)


def asset_key(asset):
    return asset.to_bytes(4, "little")


def account_id(text):
    """The 0x public key of an SS58 address (any network prefix) or a 0x key, or None where it is neither."""
    text = str(text).strip()
    try:
        key = text.lower() if text.startswith("0x") else "0x" + ss58_decode(text).removeprefix("0x").lower()
    except Exception:
        return None
    return key if re.fullmatch(r"0x[0-9a-f]{64}", key) else None


def norm(value):
    """An account from a decoded event or storage value as a 0x public key."""
    return account_id(value) if isinstance(value, str) else None


def ss58(key):
    return ss58_encode(key, SS58_PREFIX) if key else None


def raw(key):
    return bytes.fromhex(key[2:])


def as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def status_name(value):
    if isinstance(value, dict) and value:
        return next(iter(value))
    return value if isinstance(value, str) else None


def snake(name):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def to_ms(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp() * 1000)


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat() if ms is not None else None


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def split_event(ev):
    """(Pallet.Event, attributes) from a decoded event, in either of scalecodec's shapes."""
    if isinstance(ev, dict) and "module_id" in ev:
        return f"{ev['module_id']}.{ev['event_id']}", ev.get("attributes")
    if isinstance(ev, dict) and len(ev) == 1:
        pallet, inner = next(iter(ev.items()))
        if isinstance(inner, dict) and len(inner) == 1:
            name, attrs = next(iter(inner.items()))
            return f"{pallet}.{name}", attrs
        if isinstance(inner, str):
            return f"{pallet}.{inner}", None
    return str(ev)[:60], None


def extrinsic_index(record):
    """The index of the extrinsic an event record belongs to, or None for block initialization and finalization."""
    phase = record.get("phase")
    if isinstance(phase, dict):
        return phase.get("ApplyExtrinsic")
    return record.get("extrinsic_idx") if phase == "ApplyExtrinsic" else None  # scalecodec's flat record shape


# ---------- chain reads ----------

@functools.lru_cache(maxsize=None)
def finalized_height():
    return int(rpc("chain_getHeader", [rpc("chain_getFinalizedHead")])["number"], 16)


@functools.lru_cache(maxsize=None)
def block_hash(n):
    return rpc("chain_getBlockHash", [n])


@functools.lru_cache(maxsize=None)
def spec_at(h):
    return rpc("state_getRuntimeVersion", [h])["specVersion"]


def runtime(h):
    """(type registry, metadata) of the runtime at a block, built once per spec version."""
    spec = spec_at(h)
    if spec not in RUNTIMES:
        rc = RuntimeConfigurationObject()
        rc.update_type_registry(load_type_registry_preset("core"))
        md = rc.create_scale_object("MetadataVersioned", data=ScaleBytes(rpc("state_getMetadata", [h])))
        md.decode()
        rc.add_portable_registry(md)
        RUNTIMES[spec] = (rc, md)
    return RUNTIMES[spec]


@functools.lru_cache(maxsize=None)
def storage(h, key):
    return rpc("state_getStorage", [key, h])


def decode(h, pallet, item, data):
    rc, md = runtime(h)
    obj = rc.create_scale_object(md.get_metadata_pallet(pallet).get_storage_function(item).get_value_type_string(),
                                 data=ScaleBytes(data))
    obj.decode()
    return obj.value


def read(h, pallet, item, *keys, hasher=blake2_128_concat):
    """The decoded value of a storage item at a block, or None where the pallet or entry does not exist."""
    if runtime(h)[1].get_metadata_pallet(pallet) is None:
        return None
    data = storage(h, storage_key(pallet, item, *keys, hasher=hasher))
    return None if data is None else decode(h, pallet, item, data)


@functools.lru_cache(maxsize=None)
def block_time_ms(n):
    data = storage(block_hash(n), storage_key("Timestamp", "Now"))
    return int.from_bytes(bytes.fromhex(data[2:]), "little") if data else None


def height_at(ms, top):
    """First block at or after ms (binary search on Timestamp.Now); top + 1 where every block is earlier."""
    lo, hi = 1, top + 1
    while lo < hi:
        mid = (lo + hi) // 2
        t = block_time_ms(mid)
        if t is None or t < ms:  # no state there counts as early
            lo = mid + 1
        else:
            hi = mid
    return lo


@functools.lru_cache(maxsize=None)
def events(h):
    """((event index, extrinsic index or None, 'Pallet.Event', attributes), ...) of the block's System.Events."""
    out = []
    for i, record in enumerate(read(h, "System", "Events") or []):
        name, attrs = split_event(record.get("event", record))
        out.append((i, extrinsic_index(record), name, attrs if isinstance(attrs, dict) else {}))
    return tuple(out)


@functools.lru_cache(maxsize=None)
def extrinsic_hashes(h):
    exts = rpc("chain_getBlock", [h])["block"]["extrinsics"]
    return tuple("0x" + hashlib.blake2b(bytes.fromhex(x[2:]), digest_size=32).hexdigest() for x in exts)


def locator(h, evs):
    """A function from an extrinsic index to its tx_hash, extrinsic_index and success."""
    hashes = extrinsic_hashes(h)
    outcome = {ext: name == "System.ExtrinsicSuccess" for _, ext, name, _ in evs
               if name in ("System.ExtrinsicSuccess", "System.ExtrinsicFailed")}

    def where(ext):
        return {"tx_hash": hashes[ext] if ext is not None and ext < len(hashes) else None, "extrinsic_index": ext,
                "success": outcome.get(ext)}
    return where


def account_data(h, wallet):
    """(nonce, free, reserved, frozen, exists) of the wallet's System.Account at a block; zeros where it has none."""
    v = read(h, "System", "Account", raw(wallet))
    if not v:
        return 0, 0, 0, 0, False
    d = v["data"]
    return (int(v["nonce"]), int(d["free"]), int(d["reserved"]), int(d.get("frozen", d.get("misc_frozen", 0))),
            True)


def proxies(h, wallet):
    """((delegate, proxy type JSON, delay), ...) of the wallet's Proxy.Proxies at a block."""
    v = read(h, "Proxy", "Proxies", raw(wallet), hasher=twox64_concat)
    if not v:
        return ()
    defs = v[0] if isinstance(v, (list, tuple)) else next(iter(v.values()))
    return tuple(sorted((norm(p["delegate"]), json.dumps(p["proxy_type"]), int(p["delay"])) for p in defs or []))


def holding(h, asset, wallet):
    """(balance, status) of the wallet's Assets.Account for an asset at a block, or None where it has none."""
    v = read(h, "Assets", "Account", asset_key(asset), raw(wallet))
    return (int(v["balance"]), status_name(v["status"])) if v else None


def asset_detail(h, asset):
    return read(h, "Assets", "Asset", asset_key(asset))


def roles_held(h, asset, wallet):
    d = asset_detail(h, asset) or {}
    return tuple(r for r in ROLES if norm(d.get(r)) == wallet)


@functools.lru_cache(maxsize=None)
def asset_metadata(asset):
    """(symbol, decimals) of an asset, from Assets.Metadata at the finalized head."""
    m = read(block_hash(finalized_height()), "Assets", "Metadata", asset_key(asset)) or {}
    return m.get("symbol"), m.get("decimals")


def value_changes(read_at, lo, hi):
    """(height, before, after) for each height in (lo, hi] where read_at differs from the height before, in order.

    Found by halving each range whose ends differ, so a value that changes and changes back is not seen.
    """
    found, stack = [], [(lo, read_at(lo), hi, read_at(hi))]
    while stack:
        a, va, b, vb = stack.pop()
        if va == vb:
            continue
        if b - a == 1:
            found.append((b, va, vb))
            continue
        m = (a + b) // 2
        vm = read_at(m)
        stack += [(m, vm, b, vb), (a, va, m, vm)]  # the earlier half is searched first
    return found


# ---------- rows ----------

def find_event(evs, names, **match):
    """(event index, extrinsic index) of the first event with one of the names whose fields match, or (None, None)."""
    for i, ext, name, a in evs:
        if name in names and all((norm(a.get(k)) if isinstance(v, str) else as_int(a.get(k))) == v
                                 for k, v in match.items()):
            return i, ext
    return None, None


def event_rows(wallet, assets, base, evs, where):
    """Transfer and fee rows for the wallet's events in one block, and the signed change they explain per asset."""
    rows, moved = [], defaultdict(int)
    fee_at, withdraw_at, refund_at = {}, {}, {}
    for i, ext, name, a in evs:
        if name.endswith("FeePaid") and norm(a.get("who")) == wallet:
            fee_at.setdefault(ext, i)
    for i, ext, name, a in evs:
        if ext in fee_at and norm(a.get("who")) == wallet:
            if name == "Balances.Withdraw":
                withdraw_at.setdefault(ext, i)  # the fee charged before the call runs
            elif name == "Balances.Deposit" and i < fee_at[ext]:
                refund_at[ext] = i  # the last deposit before the fee event is the refund of the unused part
    for i, ext, name, a in evs:
        pallet, _, ev = name.partition(".")
        loc = {**base, **where(ext), "event_index": i, "event": name}
        if pallet == "Balances" and ev in DOT_EFFECTS:
            asset, symbol, decimals, kind = "dot", "DOT", DOT_DECIMALS, snake(ev)
            sides = DOT_EFFECTS[ev]
            amount = int(a.get("amount", a.get("transferred")) or 0)
            if withdraw_at.get(ext) == i:
                kind = "fee_withdraw"
            elif refund_at.get(ext) == i:
                kind = "fee_refund"
        elif pallet == "Assets" and ev in ASSET_EFFECTS and as_int(a.get("asset_id")) in assets:
            asset = as_int(a.get("asset_id"))
            (symbol, decimals), kind = asset_metadata(asset), ASSET_KINDS[ev]
            sides = ASSET_EFFECTS[ev]
            amount = int(a.get("amount", a.get("balance")) or 0)
        elif ev.endswith("FeePaid") and norm(a.get("who")) == wallet:  # TransactionFeePaid or AssetTxFeePaid
            native = ev == "TransactionFeePaid"
            fee = int(a.get("actual_fee") or 0)
            rows.append({"record": "fee", **loc, "payer": ss58(wallet), "fee_base_units": str(fee),
                         "fee": scaled(fee, DOT_DECIMALS) if native else None, "fee_symbol": "DOT" if native else None,
                         "fee_asset": None if native else a.get("asset_id"),
                         "fee_detail": {"tip": str(a.get("tip", 0)),
                                        "events": [n for _, x, n, _ in evs if ext is not None and x == ext]},
                         "discovered_by": "state_search", "source": SOURCE})
            continue
        else:
            continue
        for field, sign in sides:
            if norm(a.get(field)) != wallet:
                continue
            other = next((norm(a.get(f)) for f, _ in sides if f != field), None)
            moved[asset] += sign * amount
            rows.append({"record": "transfer", **loc, "direction": "in" if sign > 0 else "out", "kind": kind,
                         "asset": asset, "symbol": symbol, "amount_base_units": str(amount),
                         "amount": scaled(amount, decimals), "counterparty": ss58(other),
                         "discovered_by": "state_search", "source": SOURCE})
    return rows, moved


def unexplained(base, asset, symbol, decimals, gap, note):
    return {"record": "unexplained", **base, "asset": asset, "symbol": symbol, "amount_base_units": str(gap),
            "amount": scaled(gap, decimals), "source": SOURCE, "note": note}


# ---------- reports ----------

def window(start_iso, end_iso, start_height, end_height):
    top = finalized_height()
    start_h = start_height if start_height is not None else height_at(to_ms(start_iso), top)
    if end_height is not None:
        end_h = end_height
    else:
        end_h = height_at(to_ms(end_iso), top) - 1 if end_iso else top
    if start_h > end_h:
        sys.exit(f"No blocks between height {start_h} and height {end_h}.")
    if end_h > top:
        sys.exit(f"--end-height {end_h} is past the finalized head {top}.")
    if block_time_ms(start_h - 1) is None:
        sys.exit(f"No state at block {start_h - 1}; start the window later.")
    first, last = block_hash(start_h), block_hash(end_h)
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: polkadot asset hub, heights "
          f"{start_h}..{end_h}, first block {iso(block_time_ms(start_h))} hash {first} spec {spec_at(first)}, "
          f"last block {iso(block_time_ms(end_h))} hash {last} spec {spec_at(last)}", file=sys.stderr)
    return start_h, end_h


def report(wallet, assets, start_h, end_h):
    def state(n):
        h = block_hash(n)
        nonce, free, reserved, _, _ = account_data(h, wallet)
        return ((nonce, free, reserved), proxies(h, wallet),
                tuple((holding(h, a, wallet), roles_held(h, a, wallet)) for a in assets))

    found = value_changes(state, start_h - 1, end_h)
    rows, explained, reaped = [], defaultdict(int), []
    for n, prev, cur in found:
        h = block_hash(n)
        base = {"chain": CHAIN, "height": n, "block_hash": h, "timestamp_utc": iso(block_time_ms(n))}
        evs = events(h)
        where = locator(h, evs)
        found_rows, moved = event_rows(wallet, assets, base, evs, where)
        rows += found_rows
        if find_event(evs, ("System.KilledAccount",), account=wallet)[0] is not None:
            reaped.append(n)  # the account's System.Account entry was removed, and its nonce with it

        deltas = {"dot": (cur[0][1] + cur[0][2]) - (prev[0][1] + prev[0][2])}
        for k, asset in enumerate(assets):
            deltas[asset] = (cur[2][k][0] or (0,))[0] - (prev[2][k][0] or (0,))[0]
        for asset, delta in deltas.items():
            explained[asset] += moved[asset]
            if moved[asset] != delta:
                symbol, decimals = ("DOT", DOT_DECIMALS) if asset == "dot" else asset_metadata(asset)
                rows.append(unexplained(base, asset, symbol, decimals, delta - moved[asset],
                                        "balance change in this block that no event found accounts for"))

        before, after = set(prev[1]), set(cur[1])
        for (delegate, ptype, delay), verb in [(p, "added") for p in sorted(after - before)] + \
                                               [(p, "removed") for p in sorted(before - after)]:
            name = f"Proxy.Proxy{verb.capitalize()}"
            i, ext = find_event(evs, (name,), delegator=wallet, delegatee=delegate)
            rows.append({"record": "admin", **base, **where(ext), "event_index": i, "event": name if i is not None
                         else None, "action": f"proxy_{verb}", "subject": ss58(delegate),
                         "permission": json.loads(ptype), "delay": delay, "previous": None, "source": SOURCE})

        for k, asset in enumerate(assets):
            (h0, r0), (h1, r1) = prev[2][k], cur[2][k]
            symbol = asset_metadata(asset)[0]
            s0, s1 = (h0[1] if h0 else None) or "Liquid", (h1[1] if h1 else None) or "Liquid"
            if s0 != s1:
                action = {"Frozen": "account_frozen", "Blocked": "account_blocked"}.get(s1, "account_thawed")
                name = {"account_frozen": "Assets.Frozen", "account_blocked": "Assets.Blocked"}.get(action,
                                                                                                   "Assets.Thawed")
                i, ext = find_event(evs, (name,), asset_id=asset, who=wallet)
                rows.append({"record": "admin", **base, **where(ext), "event_index": i,
                             "event": name if i is not None else None, "action": action, "subject": ss58(wallet),
                             "asset": asset, "symbol": symbol, "previous": s0, "status": s1, "source": SOURCE})
            for role in sorted(set(r0) ^ set(r1)):
                name = "Assets.OwnerChanged" if role == "owner" else "Assets.TeamChanged"
                i, ext = find_event(evs, (name,), asset_id=asset)
                rows.append({"record": "admin", **base, **where(ext), "event_index": i,
                             "event": name if i is not None else None,
                             "action": f"asset_{role}_{'added' if role in r1 else 'removed'}",
                             "subject": ss58(wallet), "asset": asset, "symbol": symbol, "previous": None,
                             "source": SOURCE})
    for row in rows:
        print(json.dumps(row, default=str), flush=True)

    first, last = state(start_h - 1), state(end_h)
    end_hash = block_hash(end_h)
    nonce, free, reserved, frozen, exists = account_data(end_hash, wallet)
    print(json.dumps({
        "record": "status", "chain": CHAIN, "height": end_h, "block_hash": end_hash, "holder": ss58(wallet),
        "public_key": wallet, "account_exists": exists, "reaped_at": reaped, "nonce": nonce,
        "balance": str(free + reserved), "free": str(free), "reserved": str(reserved), "frozen": str(frozen),
        "proxies": [{"delegate": ss58(d), "proxy_type": json.loads(t), "delay": dl} for d, t, dl in last[1]],
        "assets": {str(a): {"symbol": asset_metadata(a)[0], "balance": str(last[2][k][0][0]) if last[2][k][0] else None,
                            "status": last[2][k][0][1] if last[2][k][0] else None, "roles": list(last[2][k][1])}
                   for k, a in enumerate(assets)},
        "source": SOURCE}), flush=True)

    fees = sum(1 for row in rows if row["record"] == "fee")
    print(f"# heights {start_h}..{end_h}: {len(found)} blocks changed the wallet, {fees} extrinsics paid for by the "
          f"wallet", file=sys.stderr)
    actual = {"dot": (last[0][1] + last[0][2]) - (first[0][1] + first[0][2])}
    for k, asset in enumerate(assets):
        actual[asset] = (last[2][k][0] or (0,))[0] - (first[2][k][0] or (0,))[0]
    for asset, change in actual.items():
        name = "DOT" if asset == "dot" else asset_metadata(asset)[0] or str(asset)
        status = "OK" if change == explained[asset] else f"MISMATCH by {change - explained[asset]}"
        print(f"# {name}: balance change {change}, explained {explained[asset]} -> {status}", file=sys.stderr)
    nonces = last[0][0] - first[0][0]
    if reaped:
        print(f"# nonce: change {nonces}, fee rows {fees} -> not compared: the account was reaped at height(s) "
              f"{', '.join(map(str, reaped))}, which removes its System.Account entry and resets its nonce to 0",
              file=sys.stderr)
    else:
        print(f"# nonce: change {nonces}, fee rows {fees} -> "
              f"{'OK' if nonces == fees else 'MISMATCH by ' + str(nonces - fees)}", file=sys.stderr)
    if first[1] or last[1]:
        print("# warning: the wallet has proxies, so its balances can fall without its nonce rising and a change that "
              "reverses between two reads can be missed", file=sys.stderr)
    gaps = sum(1 for row in rows if row["record"] == "unexplained")
    if gaps:
        print(f"# warning: {gaps} unexplained rows: balance changes no event found accounts for", file=sys.stderr)
    counts = Counter(row["action"] for row in rows if row["record"] == "admin")
    if counts:
        print("# admin: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())), file=sys.stderr)


def supply_report(assets, start_h, end_h):
    for asset in assets:
        if asset == "dot":
            s0 = int(read(block_hash(start_h - 1), "Balances", "TotalIssuance") or 0)
            s1 = int(read(block_hash(end_h), "Balances", "TotalIssuance") or 0)
            print(json.dumps({"record": "status", "chain": CHAIN, "height": end_h, "block_hash": block_hash(end_h),
                              "asset": "dot", "symbol": "DOT", "total_supply": str(s1),
                              "total_supply_before_window": str(s0), "change_base_units": str(s1 - s0),
                              "change": scaled(s1 - s0, DOT_DECIMALS), "source": SOURCE}), flush=True)
            print(f"# supply DOT: {s0} at height {start_h - 1} -> {s1} at height {end_h}, change {s1 - s0} "
                  f"(not itemized)", file=sys.stderr)
            continue
        symbol, decimals = asset_metadata(asset)

        def state(n):
            d = asset_detail(block_hash(n), asset)
            return None if d is None else (int(d["supply"]), tuple(norm(d.get(r)) for r in ROLES),
                                           status_name(d.get("status")))

        found = value_changes(state, start_h - 1, end_h)
        rows, totals = [], Counter()
        for n, prev, cur in found:
            h = block_hash(n)
            base = {"chain": CHAIN, "height": n, "block_hash": h, "timestamp_utc": iso(block_time_ms(n))}
            evs = events(h)
            where = locator(h, evs)
            mine = [e for e in evs if e[2].startswith("Assets.") and as_int(e[3].get("asset_id")) == asset]
            counted = 0
            for i, ext, name, a in mine:
                if name not in SUPPLY_EFFECTS:
                    continue
                kind, sign, field = SUPPLY_EFFECTS[name]
                amount = int(a.get("amount", a.get("balance")) or 0)
                counted += sign * amount
                totals[kind] += amount
                rows.append({"record": "supply", **base, **where(ext), "event_index": i, "event": name,
                             "asset": asset, "symbol": symbol, "kind": kind, "account": ss58(norm(a.get(field))),
                             "amount_base_units": str(amount), "amount": scaled(amount, decimals), "source": SOURCE})
            change = (cur[0] if cur else 0) - (prev[0] if prev else 0)
            if counted != change:
                rows.append(unexplained(base, asset, symbol, decimals, change - counted,
                                        "supply change in this block that no Issued, Burned, Deposited or Withdrawn "
                                        "event accounts for; asset events here: " + ", ".join(e[2] for e in mine)))
            if not (prev and cur):
                continue
            for role, old, new in zip(ROLES, prev[1], cur[1]):
                if old != new:
                    i, ext = find_event(mine, ("Assets.OwnerChanged",) if role == "owner" else
                                        ("Assets.TeamChanged", "Assets.AssetStatusChanged"))
                    rows.append({"record": "admin", **base, **where(ext), "event_index": i,
                                 "event": mine[[e[0] for e in mine].index(i)][2] if i is not None else None,
                                 "action": f"{role}_changed", "subject": ss58(new), "previous": ss58(old),
                                 "asset": asset, "symbol": symbol, "source": SOURCE})
            if prev[2] != cur[2]:
                action = ("asset_frozen" if cur[2] == "Frozen" else "asset_thawed" if prev[2] == "Frozen"
                          and cur[2] == "Live" else f"status_{(cur[2] or 'none').lower()}")
                i, ext = find_event(mine, ("Assets.AssetFrozen", "Assets.AssetThawed", "Assets.AssetStatusChanged",
                                           "Assets.DestructionStarted"))
                rows.append({"record": "admin", **base, **where(ext), "event_index": i,
                             "event": mine[[e[0] for e in mine].index(i)][2] if i is not None else None,
                             "action": action, "subject": None, "previous": prev[2], "status": cur[2],
                             "asset": asset, "symbol": symbol, "source": SOURCE})
        for row in rows:
            print(json.dumps(row, default=str), flush=True)

        first, last = state(start_h - 1), state(end_h)
        s0, s1 = (first[0] if first else 0), (last[0] if last else 0)
        detail = asset_detail(block_hash(end_h), asset) or {}
        print(json.dumps({"record": "status", "chain": CHAIN, "height": end_h, "block_hash": block_hash(end_h),
                          "asset": asset, "symbol": symbol, "total_supply": str(s1),
                          "total_supply_before_window": str(s0), "change_base_units": str(s1 - s0),
                          "change": scaled(s1 - s0, decimals), "status": last[2] if last else None,
                          **{r: ss58(norm(detail.get(r))) for r in ROLES}, "accounts": detail.get("accounts"),
                          "source": SOURCE}), flush=True)
        net = totals["mint"] - totals["burn"] + totals["deposit"] - totals["withdraw"]
        status = "OK" if s1 - s0 == net else f"MISMATCH by {s1 - s0 - net}"
        print(f"# supply {symbol or asset}: {s0} at height {start_h - 1} -> {s1} at height {end_h}, change {s1 - s0}; "
              f"{len(found)} blocks changed it; minted {totals['mint']}, burnt {totals['burn']}, deposited "
              f"{totals['deposit']}, withdrawn {totals['withdraw']} -> {status}", file=sys.stderr)
        counts = Counter(row["action"] for row in rows if row["record"] == "admin")
        if counts:
            print(f"# admin {symbol or asset}: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())),
                  file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on: an SS58 address or a 0x public key")
    parser.add_argument("--assets", default="", help="Assets pallet IDs whose balance to follow, comma-separated")
    parser.add_argument("--supply-assets", default="", help="asset IDs (or dot) whose supply and roles to report")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the finalized head")
    parser.add_argument("--start-height", type=int, help="first height of the window, in place of --start")
    parser.add_argument("--end-height", type=int, help="last height of the window, in place of --end")
    args = parser.parse_args()
    wallets = [a.strip() for a in (args.address or "").split(",") if a.strip()]
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    wallet = account_id(wallets[0]) if wallets else None
    if wallets and not wallet:
        parser.error(f"{wallets[0]!r} is not an SS58 address or a 0x public key")
    assets, supply = [], []
    for text, out, allow_dot in ((args.assets, assets, False), (args.supply_assets, supply, True)):
        for item in (t.strip().lower() for t in text.split(",") if t.strip()):
            if allow_dot and item == "dot":
                out.append("dot")
            elif item.isdigit():
                out.append(int(item))
            else:
                parser.error(f"{item!r} is not an asset ID")
    if assets and not wallet:
        parser.error("--assets needs --address")
    if not wallet and not supply:
        parser.error("give --address, --supply-assets, or both")

    connect()
    start_h, end_h = window(args.start, args.end, args.start_height, args.end_height)
    if wallet:
        report(wallet, assets, start_h, end_h)
    if supply:
        supply_report(supply, start_h, end_h)


if __name__ == "__main__":
    main()
