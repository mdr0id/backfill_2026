#!/usr/bin/env python3
"""
Aptos wallet report over Quicknode RPC, without a full-chain scan.

For one wallet and a time window (default 2026-01-01T00:00:00Z to now) this finds:
  - every transaction the wallet sent, from the account's transaction summaries, which include
    nonce-based (orderless) transactions that the sequence-numbered transaction list leaves out
  - every other transaction that changed the wallet's balance of a tracked asset, found by
    binary-searching historical balances between the wallet's sent transactions
and writes JSON Lines to stdout:
  transfer  one row per asset movement in or out of the wallet, with its counterparty
  fee       one row per transaction hash: net fee after storage refunds, and who paid it
Every row also carries the transaction's sender and its replay protection (sequence_number or nonce).
On stderr it prints a reconciliation per asset: the wallet's balance change over the window
against the transfers and fees found. A mismatch means activity the report missed.

The balance search assumes the wallet's balances only rise between its own transactions. Gas the
wallet pays for other senders' transactions (fee payer) breaks that: a sponsored fee exactly offset
by a deposit inside one search interval would go unseen. Stderr counts sponsored transactions so
those runs can be cross-checked against an indexer.

Usage
  export QN_APTOS_URL=https://<name>.aptos-mainnet.quiknode.pro/<token>/
  python aptos-report.py --address 0x... [--start ISO] [--end ISO] [--metadata 0x...,0x...]

Tracked assets: APT (0xa), every fungible asset the wallet sent in the window, and --metadata.
An asset the wallet only received, and never sent, is invisible without an indexer: pass it
with --metadata. Needs an archive endpoint, since balances are read at past ledger versions.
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
FA_EVENTS = {"0x1::fungible_asset::Deposit": "in", "0x1::fungible_asset::Withdraw": "out"}
COIN_EVENTS = {"0x1::coin::CoinDeposit": "in", "0x1::coin::CoinWithdraw": "out"}
SESSION = requests.Session()


# ---------- helpers ----------

def aptos_url():
    url = os.environ.get("QN_APTOS_URL", "").strip().removeprefix("curl ").strip().strip("'\"").rstrip("/")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_APTOS_URL to your Quicknode Aptos endpoint URL (starting with https://).")
    return url if url.endswith("/v1") else url + "/v1"


def http(method, url, retries=6, **kwargs):
    for attempt in range(retries):
        resp = SESSION.request(method, url, timeout=60, **kwargs)
        if resp.status_code != 429 and resp.status_code < 500:
            resp.raise_for_status()
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    resp.raise_for_status()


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


def store_writes(tx):
    """(store address, metadata) for each FungibleStore the transaction wrote."""
    return [(apt(c["address"]), apt(c["data"]["data"]["metadata"]["inner"]))
            for c in tx.get("changes", [])
            if c.get("type") == "write_resource" and c["data"]["type"] == "0x1::fungible_asset::FungibleStore"]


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


@functools.lru_cache(maxsize=None)
def balance(url, wallet, metadata, version):
    body = {"function": "0x1::primary_fungible_store::balance",
            "type_arguments": ["0x1::fungible_asset::Metadata"], "arguments": [wallet, metadata]}
    return int(http("POST", f"{url}/view", params={"ledger_version": version}, json=body)[0])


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


# ---------- rows ----------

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


def parse_tx(url, tx, wallet, wallet_stores, discovered_by):
    # FA events name a store, not an owner. The owner and asset come from the ObjectCore and
    # FungibleStore writes in the same transaction (both live in the store's resource group).
    owners = {apt(c["address"]): apt(c["data"]["data"]["owner"]) for c in tx.get("changes", [])
              if c.get("type") == "write_resource" and c["data"]["type"] == "0x1::object::ObjectCore"}
    metas = dict(store_writes(tx))
    legs = []  # (direction, owner, asset, amount)
    for ev in tx.get("events", []):
        data = ev["data"]
        if ev["type"] in FA_EVENTS:
            store = apt(data["store"])
            owner = owners.get(store) or (wallet if store in wallet_stores else None)
            asset = metas.get(store) or wallet_stores.get(store)
            legs.append((FA_EVENTS[ev["type"]], owner, asset, int(data["amount"])))
        elif ev["type"] in COIN_EVENTS:
            legs.append((COIN_EVENTS[ev["type"]], apt(data["account"]), data["coin_type"], int(data["amount"])))

    base = {"chain": "aptos", "tx_hash": tx["hash"], "version": int(tx["version"]),
            "timestamp_utc": iso(int(tx["timestamp"]) // 1_000_000), "success": tx["success"],
            "function": (tx.get("payload") or {}).get("function"),
            "sender": apt(tx["sender"]) if tx.get("sender") else None,
            "replay_protection": "nonce" if tx.get("replay_protection_nonce") else "sequence_number",
            "discovered_by": discovered_by, "source": "Quicknode Aptos REST"}
    rows = []
    for direction, owner, asset, amount in legs:
        if owner != wallet:
            continue
        others = sorted({o for d, o, a, _ in legs if a == asset and d != direction and o and o != wallet})
        symbol, decimals = asset_info(url, asset)
        rows.append({"record": "transfer", **base, "direction": direction, "asset": asset, "symbol": symbol,
                     "amount_base_units": amount, "amount": scaled(amount, decimals),
                     "counterparty": others[0] if len(others) == 1 else (others or None)})
    rows.append(fee_row(tx, base))
    return rows


# ---------- report ----------

def report(url, wallet, start_iso, end_iso, extra_metadata, workers):
    start_v = version_at(url, to_unix(start_iso))
    end_v = version_at(url, to_unix(end_iso)) - 1 if end_iso else int(http("GET", url)["ledger_version"])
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
            sent += pool.map(lambda v: http("GET", f"{url}/transactions/by_version/{v}"),
                             sorted(set(summarized) - listed))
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
        found_txs = list(pool.map(lambda v: http("GET", f"{url}/transactions/by_version/{v}"), sorted(found)))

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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", required=True)
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest ledger version")
    parser.add_argument("--metadata", default="", help="extra fungible asset metadata addresses, comma-separated")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    report(aptos_url(), apt(args.address), args.start, args.end,
           [m for m in args.metadata.split(",") if m], args.workers)


if __name__ == "__main__":
    main()
