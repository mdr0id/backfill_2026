#!/usr/bin/env python3
"""
Polkadot endpoint probe for the report's requirements (R1 to R10), run before the report is built.

Reads the Quicknode endpoint in QN_DOT_URL with plain JSON-RPC and decodes storage and events with scalecodec. By
default it reads Polkadot Asset Hub, which Quicknode serves at the endpoint's /asset-hub path; --relay reads the relay
chain instead. Each line names the requirement it checks:
  R1   the first block of 2026, and state readable there
  R2   storage keys built locally, account state at past blocks, events decoded at past blocks: what a wallet report
       without a block scan needs
  R3   the fee event (TransactionPayment.TransactionFeePaid) decodes
  R6-R10  the events the runtime has for mint, owner change, burn, freeze and block, and the USDT and USDC roles
Nothing is written. The endpoint URL is read from the environment only, and neither it nor its token is printed,
including in error messages.

Usage
  export QN_DOT_URL=https://<name>.dot-mainnet.quiknode.pro/<token>/
  python polkadot/dot-probe.py | tee out/dot_probe.log            # Asset Hub
  python polkadot/dot-probe.py --relay | tee out/dot_probe_rc.log # relay chain
Needs: pip install requests scalecodec xxhash
"""
import argparse
import collections
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests
import xxhash
from scalecodec.base import RuntimeConfigurationObject, ScaleBytes
from scalecodec.type_registry import load_type_registry_preset
from scalecodec.utils.ss58 import ss58_decode

BASE = os.environ.get("QN_DOT_URL", "").strip().strip("'\"").rstrip("/")
if not BASE.startswith(("http://", "https://")):
    sys.exit("Set QN_DOT_URL to your Quicknode Polkadot endpoint URL (starting with https://).")
SESSION = requests.Session()
TREASURY = b"modlpy/trsry" + bytes(20)  # the treasury pallet account
ASSETS = {1984: "USDT", 1337: "USDC"}
EXPECTED = {  # pallet: [(event, requirement)]
    "Balances": [("Transfer", "R2"), ("Withdraw", "R2"), ("Deposit", "R2"), ("Minted", "R6"), ("Burned", "R8")],
    "TransactionPayment": [("TransactionFeePaid", "R3")],
    "Assets": [("Issued", "R6"), ("Burned", "R8"), ("Transferred", "R2"), ("OwnerChanged", "R7"),
               ("TeamChanged", "R7"), ("Frozen", "R9"), ("Thawed", "R9"), ("AssetFrozen", "R9"),
               ("AssetThawed", "R9"), ("Blocked", "R10")],
    "Proxy": [("ProxyAdded", "R7"), ("ProxyRemoved", "R7")],
}
FAILS = []
RUNTIMES = {}
TARGET = {"url": BASE, "headers": {}}


def safe(e):
    """An exception as text, without the request URL that requests puts in its connection and HTTP errors."""
    return type(e).__name__ if isinstance(e, requests.RequestException) else f"{type(e).__name__}: {e}"


def post(url, headers, method, params=None):
    out = SESSION.post(url, headers=headers, timeout=60,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}).json()
    if "error" in out:
        raise RuntimeError(f"{method}: {json.dumps(out['error'])[:200]}")
    return out["result"]


def rpc(method, params=None):
    return post(TARGET["url"], TARGET["headers"], method, params)


def show(req, ok, label, detail):
    if not ok:
        FAILS.append(label)
    print(f"{'OK  ' if ok else 'FAIL'} [{req}] {label}: {detail}", flush=True)


def choose_asset_hub():
    """Point TARGET at Asset Hub: the /asset-hub path with the token in the URL, or with the token in x-token."""
    parts = urlsplit(BASE)
    token = parts.path.strip("/")
    tries = [(BASE + "/asset-hub", {}, "token in path, /asset-hub after it")]
    if token:
        tries.append((f"{parts.scheme}://{parts.netloc}/asset-hub", {"x-token": token}, "token in x-token header"))
    for url, headers, how in tries:
        try:
            chain = post(url, headers, "system_chain")
        except Exception as e:
            print(f"     asset hub via {how}: {safe(e)[:120]}", flush=True)
            continue
        if "asset hub" in chain.lower():
            TARGET.update(url=url, headers=headers)
            print(f"     asset hub via {how}: {chain!r}", flush=True)
            return
        print(f"     asset hub via {how}: answered {chain!r}, not Asset Hub", flush=True)
    sys.exit("FAIL no Asset Hub JSON-RPC at this endpoint's /asset-hub path; run with --relay for the relay chain")


def twox128(name):
    return b"".join(xxhash.xxh64(name.encode(), seed=i).intdigest().to_bytes(8, "little") for i in (0, 1)).hex()


def blake2_128_concat(data):
    return hashlib.blake2b(data, digest_size=16).hexdigest() + data.hex()


def storage_key(pallet, item, *keys):
    return "0x" + twox128(pallet) + twox128(item) + "".join(blake2_128_concat(k) for k in keys)


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def block_hash(n):
    return rpc("chain_getBlockHash", [n])


def timestamp(h):
    raw = rpc("state_getStorage", [storage_key("Timestamp", "Now"), h])
    return int.from_bytes(bytes.fromhex(raw[2:]), "little") if raw else None


def runtime(h):
    """(spec version, type registry, metadata) of the runtime at a block, built once per spec version."""
    spec = rpc("state_getRuntimeVersion", [h])["specVersion"]
    if spec not in RUNTIMES:
        rc = RuntimeConfigurationObject()
        rc.update_type_registry(load_type_registry_preset("core"))
        md = rc.create_scale_object("MetadataVersioned", data=ScaleBytes(rpc("state_getMetadata", [h])))
        md.decode()
        rc.add_portable_registry(md)
        RUNTIMES[spec] = (rc, md)
    return (spec,) + RUNTIMES[spec]


def decode_storage(h, pallet, item, *keys):
    """The decoded value of a storage item at a block, or None where the pallet or entry does not exist."""
    _, rc, md = runtime(h)
    p = md.get_metadata_pallet(pallet)
    if p is None:
        return None
    raw = rpc("state_getStorage", [storage_key(pallet, item, *keys), h])
    if raw is None:
        return None
    obj = rc.create_scale_object(p.get_storage_function(item).get_value_type_string(), data=ScaleBytes(raw))
    obj.decode()
    return obj.value


def metadata_body(md):
    """The versioned metadata body (pallets and type lookup) from a decoded MetadataVersioned value."""
    v = md.value
    if isinstance(v, dict) and "metadata" in v:
        v = v["metadata"]
    elif isinstance(v, (list, tuple)):
        v = v[-1]
    while isinstance(v, dict) and len(v) == 1 and str(next(iter(v))).startswith("V"):
        v = next(iter(v.values()))
    return v


def event_names(md, pallet):
    """The event names a pallet declares in the metadata, or None where the runtime has no such pallet."""
    body = metadata_body(md)
    lookup = body.get("lookup") or body.get("types")  # scalecodec names the type lookup "types"
    entries = lookup["types"] if isinstance(lookup, dict) else lookup
    types = {t["id"]: t["type"] for t in entries}
    for p in body["pallets"]:
        if p["name"] == pallet:
            ev = p.get("event") or p.get("events")
            if not ev:
                return []
            tid = ev.get("ty", ev.get("type")) if isinstance(ev, dict) else ev
            return [x["name"] for x in types[tid]["def"]["variant"]["variants"]]
    return None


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


def events(h):
    return [split_event(r.get("event", r)) for r in decode_storage(h, "System", "Events") or []]


def section(fn):
    try:
        fn()
    except Exception as e:
        show("--", False, fn.__name__, safe(e))


# ---------- checks ----------

state = {}


def endpoint():
    chain = rpc("system_chain")
    props = rpc("system_properties")
    head = rpc("chain_getFinalizedHead")
    top = int(rpc("chain_getHeader", [head])["number"], 16)
    rv = rpc("state_getRuntimeVersion", [head])
    dec = props.get("tokenDecimals", 10)
    state.update(chain=chain, head=head, top=top, decimals=dec[0] if isinstance(dec, list) else dec)
    show("--", True, "endpoint", f"chain {chain!r}, {rv['specName']} spec {rv['specVersion']}, finalized {top}, "
                                 f"properties {json.dumps(props)}")


def key_hashing():
    ok = (storage_key("System", "Account") == "0x26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9"
          and storage_key("Timestamp", "Now") == "0xf0c365c3cf59d671eb72da0e7a4113c49f1f0515f462cdcf84e0f1d6045dfcbb")
    show("R2", ok, "storage key hashing", "System.Account and Timestamp.Now keys match the known values" if ok
         else "computed keys do not match the known values")


def archive():
    t1 = timestamp(block_hash(1))
    if t1:
        show("R1", True, "state at block 1", iso(t1))
    else:
        print("     note: no state at block 1 on this chain; R1 needs state from 2026-01-01, checked below", flush=True)


def start_of_2026():
    target = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    lo, hi = 1, state["top"]
    while lo < hi:
        mid = (lo + hi) // 2
        t = timestamp(block_hash(mid))
        if t is None:
            raise RuntimeError(f"no state at block {mid}: the endpoint is not archival")
        if t < target:
            lo = mid + 1
        else:
            hi = mid
    h = block_hash(lo)
    state.update(start=lo, start_hash=h)
    before = timestamp(block_hash(lo - 1))
    show("R1", before < target <= timestamp(h), "first block of 2026",
         f"{lo} at {iso(timestamp(h))}; block {lo - 1} at {iso(before)}")


def account_at_start():
    for label, h in (("2026-01-01", state["start_hash"]), ("finalized head", state["head"])):
        acct = decode_storage(h, "System", "Account", TREASURY)
        if acct is None:
            show("R2", True, f"System.Account at {label}", "treasury account has no entry on this chain then")
            continue
        data, d = acct["data"], 10 ** state["decimals"]
        show("R2", True, f"System.Account at {label}",
             f"treasury nonce {acct['nonce']}, free {int(data['free']) / d:,.4f}, "
             f"reserved {int(data['reserved']) / d:,.4f}, frozen {int(data.get('frozen', data.get('misc_frozen', 0))) / d:,.4f}")


def recent_events():
    for n in range(state["top"], state["top"] - 30, -1):
        evs = events(block_hash(n))
        fees = [a for name, a in evs if name.endswith("TransactionFeePaid")]
        if fees:
            counts = collections.Counter(name for name, _ in evs)
            show("R3", True, f"events at block {n}", ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
            show("R3", True, "fee event", json.dumps(fees[0], default=str)[:300])
            return
    show("R3", False, "fee event", "no TransactionFeePaid decoded in the last 30 blocks")


def start_events():
    spec = runtime(state["start_hash"])[0]
    counts = collections.Counter(name for name, _ in events(state["start_hash"]))
    show("R2", True, f"events at first block of 2026 (spec {spec})",
         ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none in this block")


def declared_events():
    _, _, md = runtime(state["head"])
    for pallet, wanted in EXPECTED.items():
        names = event_names(md, pallet)
        if names is None:
            show("/".join(sorted({r for _, r in wanted})), False, f"{pallet} pallet", "not in this runtime")
            continue
        for event, req in wanted:
            show(req, event in names, f"{pallet}.{event} event", "declared" if event in names else "not declared")
        others = sorted(set(names) - {e for e, _ in wanted})
        if others:
            print(f"     {pallet} also declares: {', '.join(others)}", flush=True)


def asset_roles():
    head = state["head"]
    for asset, name in ASSETS.items():
        d = decode_storage(head, "Assets", "Asset", asset.to_bytes(4, "little"))
        if d is None:
            show("R6-R10", False, f"asset {asset} ({name})", "no Assets pallet or no such asset on this chain")
            continue
        m = decode_storage(head, "Assets", "Metadata", asset.to_bytes(4, "little")) or {}
        show("R6-R10", True, f"asset {asset} ({name})",
             f"symbol {m.get('symbol')}, decimals {m.get('decimals')}, supply {d.get('supply')}, status {d.get('status')}, "
             f"owner {d.get('owner')}, issuer {d.get('issuer')}, admin {d.get('admin')}, freezer {d.get('freezer')}")
        holder = d.get("owner")
        if isinstance(holder, str):
            pub = bytes.fromhex(ss58_decode(holder).removeprefix("0x"))
            a = decode_storage(head, "Assets", "Account", asset.to_bytes(4, "little"), pub)
            show("R9/R10", True, f"asset {asset} holder status (owner account)",
                 json.dumps(a, default=str)[:200] if a else "owner holds no balance entry")


parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--relay", action="store_true", help="read the relay chain instead of Asset Hub")
if not parser.parse_args().relay:
    choose_asset_hub()
for check in (endpoint, key_hashing, archive, start_of_2026, account_at_start, recent_events, start_events,
              declared_events, asset_roles):
    if check in (account_at_start, start_events) and "start_hash" not in state:
        continue
    section(check)
print(f"# {len(FAILS)} checks failed" + (": " + ", ".join(FAILS) if FAILS else ""), flush=True)
