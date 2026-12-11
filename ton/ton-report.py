#!/usr/bin/env python3
"""
TON wallet and jetton report over Quicknode RPC (TON HTTP API v2 and v3), without a full-chain scan.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to now):
  - every transaction of the wallet's account, from /api/v3/transactions, each with the account's balance
    before and after it, its incoming message, and its outgoing messages
  - every jetton transfer to or from the wallet and every jetton burn by it, from /api/v3/jetton/transfers
    and /api/v3/jetton/burns
  - for each jetton the wallet moved or holds, and for USDT and --jettons, the jetton wallet's balance at the
    window's start and end (get_wallet_data at a past masterchain block), and for stablecoin jettons, its
    lock status (get_status), searched over the window by masterchain block
  JSON Lines rows:
    transfer     one row per TON movement: the incoming message's value (kind transfer, or bounce for a
                 bounced message) and each outgoing message's value; and one per jetton transfer or burn
    fee          one row per transaction: what the transaction cost the account beyond the values it sent
                 and received. Where the indexer has the balance before and after it, that is balance before,
                 plus value in, minus values out, minus balance after (fee_basis balance). The indexer keeps a
                 balance only for an account's state at the end of a block, so where the account has several
                 transactions in one block, the states between them have none; then the cost is the receipt's
                 total fees plus the forwarding fees of the outgoing messages, which are charged on top of their
                 values (fee_basis receipt), and the missing balance follows from it. TON accounts pay their own fees
    unexplained  a jetton balance change over the window that no transfer or burn accounts for, such as a mint
    admin        one row per change of a jetton wallet's lock status (stablecoin jettons such as USDT lock a
                 wallet's outgoing or incoming transfers), with the transactions on the jetton wallet in that
                 masterchain block
    status       at the window's end: the wallet's TON balance, and per jetton its balance, lock status, and the
                 jetton's admin, total supply, and whether it is mintable

Supply report (--supply-jettons), for each jetton master:
  - every masterchain block where the total supply or the admin address changed, by binary-searching
    get_jetton_data over masterchain blocks (up to --max-changes per jetton), with the transactions on the
    master in that block
  JSON Lines rows: supply (mint or burn and the amount), admin (admin changed), status (supply, admin, mintable)

Reconciliation. Each transaction records the account's balance before and after it, and an account's balance
changes only in its own transactions. So, in logical-time order, each transaction's balance before must equal the
previous one's balance after; a break means a transaction was left out, or a receipt-based cost was off. Stderr
counts breaks, prints the TON change over the window against the rows found, and prints each jetton's balance
change against its rows.

Usage
  export QN_TON_URL=https://<name>.ton-mainnet.quiknode.pro/<token>/
  python ton-report.py --address <address> [--start ISO] [--end ISO] [--jettons <master>,...]
  python ton-report.py --supply-jettons <master>,<master> [--start ISO] [--end ISO] [--max-changes N]
  Addresses are raw (0:<64 hex>) or user-friendly (EQ.../UQ...); anything else stops the run before any request.

Quicknode has no TON Streams, so this report is the Quicknode route for TON; the window is a time range only.
"""
import argparse
import base64
import functools
import json
import os
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import requests

DEFAULT_START = "2026-01-01T00:00:00Z"
SOURCE = "Quicknode TON HTTP API"
CHAIN = "ton"
NATIVE = "TON"
USDT = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"  # Tether USD jetton master on mainnet, checked for every wallet
LOCK_STATUS = {0: "unlocked", 1: "outgoing_locked", 2: "incoming_locked", 3: "locked"}
PAGE = 1000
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

def ton_url():
    url = os.environ.get("QN_TON_URL", "").strip().removeprefix("curl ").strip().strip("'\"").rstrip("/")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_TON_URL to your Quicknode TON endpoint URL (starting with https://).")
    for suffix in ("/api/v2", "/api/v3", "/jsonRPC"):
        url = url.removesuffix(suffix)
    return url


def http(method, url, retries=6, **kwargs):
    for attempt in range(retries):
        resp = safely(SESSION.request, method, url, timeout=120, **kwargs)
        if resp.status_code != 429 and resp.status_code < 500:
            raise_for_status(resp)
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise_for_status(resp)


def v3(url, path, **params):
    return http("GET", f"{url}/api/v3/{path}", params={k: v for k, v in params.items() if v is not None})


def paged(url, path, key, **params):
    """Every row of a v3 list, read PAGE rows at a time with offset."""
    rows, offset = [], 0
    while True:
        page = v3(url, path, limit=PAGE, offset=offset, **params).get(key) or []
        rows += page
        if len(page) < PAGE:
            return rows
        offset += PAGE


def crc16(data):
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def raw_address(text):
    """An address as raw workchain:HEX (upper case), from raw or user-friendly form; None where it is neither."""
    if not text:
        return None
    text = text.strip()
    if ":" in text:
        wc, _, hexpart = text.partition(":")
        try:
            return f"{int(wc)}:{bytes.fromhex(hexpart).hex().upper()}" if len(hexpart) == 64 else None
        except ValueError:
            return None
    try:
        raw = base64.urlsafe_b64decode(text.replace("+", "-").replace("/", "_") + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        return None
    if len(raw) != 36 or crc16(raw[:34]) != int.from_bytes(raw[34:], "big"):
        return None
    return f"{int.from_bytes(raw[1:2], 'big', signed=True)}:{raw[2:34].hex().upper()}"


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat() if unix_ts is not None else None


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def ton(nanoton):
    return scaled(nanoton, 9)


def num(value):
    return int(value) if value not in (None, "") else 0


# ---------- chain reads ----------

def mc_seqno(url, unix_ts=None):
    """The last masterchain block at or before unix_ts, or the latest one."""
    if unix_ts is None:
        return v3(url, "masterchainInfo")["last"]["seqno"]
    blocks = v3(url, "blocks", workchain=-1, end_utime=unix_ts, sort="desc", limit=1)["blocks"]
    return blocks[0]["seqno"]


@functools.lru_cache(maxsize=None)
def mc_time(url, seqno):
    blocks = v3(url, "blocks", workchain=-1, shard="8000000000000000", seqno=seqno, limit=1)["blocks"]
    return blocks[0]["gen_utime"] if blocks else None


@functools.lru_cache(maxsize=None)
def get_method(url, address, method, seqno):
    """The result stack of a get method at a masterchain block, or None where it fails (no such method, or the
    contract did not exist yet)."""
    try:
        out = http("POST", f"{url}/api/v2/runGetMethod",
                   json={"address": address, "method": method, "stack": [], "seqno": seqno})
    except requests.HTTPError:
        return None
    result = out.get("result") or {}
    if not out.get("ok") or result.get("exit_code") not in (0, 1):
        return None
    return tuple(json.dumps(item) for item in result.get("stack", []))  # hashable, for the cache


def stack_num(stack, i):
    item = json.loads(stack[i]) if stack and len(stack) > i else None
    return int(item[1], 16) if item and item[0] == "num" else None


def stack_address(stack, i):
    """An address held in a slice on the stack, as raw workchain:HEX; None for addr_none. Where the slice cannot
    be read, its serialized bytes stand in, so a change still shows."""
    item = json.loads(stack[i]) if stack and len(stack) > i else None
    if not item or not isinstance(item[1], dict):
        return None
    obj = item[1].get("object") or {}
    try:
        data = base64.b64decode(obj["data"]["b64"])
        bits = "".join(f"{b:08b}" for b in data)[:int(obj["data"]["len"])]
        if bits.startswith("00"):
            return None  # addr_none: the admin was dropped
        wc = int(bits[3:11], 2)
        wc = wc - 256 if wc >= 128 else wc
        return f"{wc}:{int(bits[11:267], 2):064X}"
    except (KeyError, ValueError, TypeError):
        return item[1].get("bytes")


def jetton_balance(url, jetton_wallet, seqno):
    stack = get_method(url, jetton_wallet, "get_wallet_data", seqno)
    return stack_num(stack, 0) if stack is not None else 0  # no contract yet: nothing held


def lock_status(url, jetton_wallet, seqno):
    stack = get_method(url, jetton_wallet, "get_status", seqno)
    return stack_num(stack, 0) if stack is not None else None


def jetton_data(url, master, seqno):
    """(total supply, mintable, admin) of a jetton master at a masterchain block, or Nones."""
    stack = get_method(url, master, "get_jetton_data", seqno)
    if stack is None:
        return None, None, None
    mintable = stack_num(stack, 1)
    return stack_num(stack, 0), None if mintable is None else bool(mintable), stack_address(stack, 2)


@functools.lru_cache(maxsize=None)
def jetton_meta(url, master):
    """(symbol, decimals) of a jetton, from the indexer's metadata."""
    try:
        out = v3(url, "jetton/masters", address=master, limit=1)
    except requests.HTTPError:
        return None, None
    masters = out.get("jetton_masters") or []
    content = (masters[0].get("jetton_content") or {}) if masters else {}
    symbol, decimals = content.get("symbol"), content.get("decimals")
    for meta in (out.get("metadata") or {}).values():
        for info in meta.get("token_info") or []:
            symbol = symbol or info.get("symbol")
            decimals = decimals or (info.get("extra") or {}).get("decimals")
    return symbol, int(decimals) if decimals not in (None, "") else 9  # TEP-64: 9 when unset


def value_changes(read, lo, hi, limit=None):
    """(seqno, before, after) for each masterchain block in (lo, hi] where read differs from the block before.

    Found by halving each range whose ends differ, so a value that changes and changes back between two reads
    is not seen. With a limit, stops after that many changes; returns (changes, complete).
    """
    found, stack = [], [(lo, read(lo), hi, read(hi))]
    while stack:
        a, va, b, vb = stack.pop()
        if va == vb:
            continue
        if b - a == 1:
            found.append((b, va, vb))
            if limit is not None and len(found) >= limit:
                return found, not any(x != y for _, x, _, y in stack)
            continue
        m = (a + b) // 2
        vm = read(m)
        stack += [(m, vm, b, vb), (a, va, m, vm)]  # the earlier half is searched first
    return found, True


def candidates(url, account, seqno):
    """The transactions on an account in a masterchain block: hash, lt, the incoming message's source and opcode."""
    try:
        txs = v3(url, "transactions", account=account, mc_seqno=seqno, limit=50).get("transactions") or []
    except requests.HTTPError:
        return []
    return [{"tx_hash": tx["hash"], "lt": tx["lt"], "from": raw_address((tx.get("in_msg") or {}).get("source")),
             "opcode": (tx.get("in_msg") or {}).get("opcode")} for tx in txs]


# ---------- rows ----------

def tx_base(tx, how):
    return {"chain": CHAIN, "tx_hash": tx["hash"], "lt": tx["lt"], "timestamp_utc": iso(tx.get("now")),
            "mc_seqno": tx.get("mc_block_seqno"), "success": not (tx.get("description") or {}).get("aborted", False),
            "discovered_by": how, "source": SOURCE}


def state_balance(state):
    """The balance of an account state, or None where the indexer did not keep it (a state inside a block)."""
    return None if not state or state.get("balance") is None else num(state["balance"])


def tx_amounts(tx):
    """(value in, value out, receipt cost) of a transaction: the TON it received, the TON it sent, and what its
    receipt says it cost: total fees plus the forwarding fees of its outgoing messages."""
    in_msg = tx.get("in_msg") or {}
    value_in = num(in_msg.get("value")) if in_msg.get("source") else 0
    out_msgs = tx.get("out_msgs") or []
    value_out = sum(num(m.get("value")) for m in out_msgs if m.get("destination"))
    forwarding = sum(num(m.get("fwd_fee")) + num(m.get("ihr_fee")) for m in out_msgs)
    return value_in, value_out, num(tx.get("total_fees")) + forwarding


def parse_tx(tx, wallet, cost, basis):
    """The wallet's TON transfer rows and the fee row for one of its transactions."""
    base = tx_base(tx, "account_transaction")
    rows = []
    in_msg = tx.get("in_msg") or {}
    value_in = num(in_msg.get("value")) if in_msg.get("source") else 0
    if value_in:
        rows.append({"record": "transfer", **base, "direction": "in",
                     "kind": "bounce" if in_msg.get("bounced") else "transfer", "asset": "native", "symbol": NATIVE,
                     "amount_base_units": str(value_in), "amount": ton(value_in),
                     "counterparty": raw_address(in_msg.get("source")), "message_hash": in_msg.get("hash"),
                     "opcode": in_msg.get("opcode")})
    forwarding = 0
    for msg in tx.get("out_msgs") or []:
        forwarding += num(msg.get("fwd_fee")) + num(msg.get("ihr_fee"))
        value = num(msg.get("value"))
        if not value or not msg.get("destination"):
            continue
        rows.append({"record": "transfer", **base, "direction": "out", "kind": "transfer", "asset": "native",
                     "symbol": NATIVE, "amount_base_units": str(value), "amount": ton(value),
                     "counterparty": raw_address(msg.get("destination")), "message_hash": msg.get("hash"),
                     "opcode": msg.get("opcode")})
    desc = tx.get("description") or {}
    rows.append({"record": "fee", **base, "payer": wallet, "fee_nanoton": str(cost), "fee": ton(cost),
                 "fee_symbol": NATIVE, "fee_basis": basis,
                 "fee_detail": {"total_fees": str(num(tx.get("total_fees"))),
                                "out_forwarding_fees": str(forwarding),
                                "gas_fees": (desc.get("compute_ph") or {}).get("gas_fees"),
                                "storage_fees": (desc.get("storage_ph") or {}).get("storage_fees_collected"),
                                "total_fwd_fees": (desc.get("action") or {}).get("total_fwd_fees"),
                                "total_action_fees": (desc.get("action") or {}).get("total_action_fees"),
                                "msgs_created": (desc.get("action") or {}).get("msgs_created")}})
    return rows


def jetton_row(url, item, wallet, kind, how):
    master = raw_address(item["jetton_master"])
    symbol, decimals = jetton_meta(url, item["jetton_master"])
    amount = num(item["amount"])
    base = {"chain": CHAIN, "tx_hash": item["transaction_hash"], "lt": item["transaction_lt"],
            "timestamp_utc": iso(item.get("transaction_now")), "mc_seqno": None,
            "success": not item.get("transaction_aborted"), "discovered_by": how, "source": SOURCE}
    if kind == "burn":
        return [{"record": "transfer", **base, "direction": "out", "kind": "burn", "asset": master, "symbol": symbol,
                 "amount_base_units": str(amount), "amount": scaled(amount, decimals), "counterparty": None,
                 "jetton_wallet": raw_address(item.get("jetton_wallet")), "query_id": item.get("query_id")}]
    rows = []
    src, dst = raw_address(item.get("source")), raw_address(item.get("destination"))
    for direction, me, other in (("out", src, dst), ("in", dst, src)):
        if me == wallet:
            rows.append({"record": "transfer", **base, "direction": direction, "kind": "transfer", "asset": master,
                         "symbol": symbol, "amount_base_units": str(amount), "amount": scaled(amount, decimals),
                         "counterparty": other, "jetton_wallet": raw_address(item.get("source_wallet"))
                         if direction == "out" else None, "query_id": item.get("query_id"),
                         "forward_ton_amount": item.get("forward_ton_amount")})
    return rows


# ---------- reports ----------

def report(url, wallet, start_ts, end_ts, extra_jettons, workers):
    end_utime = end_ts - 1 if end_ts else None
    seqno_before = mc_seqno(url, start_ts - 1)
    seqno_end = mc_seqno(url, end_utime) if end_ts else mc_seqno(url)
    print(f"# ton window {iso(start_ts)} .. {iso(end_ts) if end_ts else 'now'}: state read at masterchain blocks "
          f"{seqno_before} and {seqno_end}", file=sys.stderr)
    with ThreadPoolExecutor(workers) as pool:
        txs, transfers, burns, holdings = pool.map(lambda job: job(), [
            lambda: paged(url, "transactions", "transactions", account=wallet, start_utime=start_ts,
                          end_utime=end_utime, sort="asc"),
            lambda: paged(url, "jetton/transfers", "jetton_transfers", owner_address=wallet, start_utime=start_ts,
                          end_utime=end_utime, sort="asc"),
            lambda: paged(url, "jetton/burns", "jetton_burns", address=wallet, start_utime=start_ts,
                          end_utime=end_utime, sort="asc"),
            lambda: paged(url, "jetton/wallets", "jetton_wallets", owner_address=wallet)])
    txs = [tx for tx in txs if raw_address(tx.get("account")) == wallet]
    txs.sort(key=lambda tx: int(tx["lt"]))

    # TON: walk the transactions in order. A balance the indexer did not keep follows from the one next to it and
    # the receipt; where both of a transaction's balances are known, its cost comes from them.
    rows, explained = [], defaultdict(int)
    first = running = None
    breaks, from_receipt = [], 0
    for tx in txs:
        value_in, value_out, receipt_cost = tx_amounts(tx)
        known_before = state_balance(tx.get("account_state_before"))
        known_after = state_balance(tx.get("account_state_after"))
        if running is not None and known_before is not None and known_before != running:
            breaks.append((tx["lt"], tx["hash"], running, known_before))
        before = known_before if known_before is not None else running
        after = known_after
        if before is None and after is not None:
            before = after - value_in + value_out + receipt_cost
        if after is None and before is not None:
            after = before + value_in - value_out - receipt_cost
        exact = known_before is not None and known_after is not None
        cost = before + value_in - value_out - after if exact else receipt_cost
        from_receipt += not exact
        if first is None and before is not None:
            first = before
        running = after
        rows += [(int(tx["lt"]), row) for row in parse_tx(tx, wallet, cost, "balance" if exact else "receipt")]
    last = running
    for item in transfers:
        if not item.get("transaction_aborted"):
            rows += [(int(item["transaction_lt"]), row) for row in jetton_row(url, item, wallet, "transfer", "jetton_transfer")]
    for item in burns:
        if not item.get("transaction_aborted"):
            rows += [(int(item["transaction_lt"]), row) for row in jetton_row(url, item, wallet, "burn", "jetton_burn")]
    for _, row in rows:
        if row["record"] == "transfer":
            amount = int(row["amount_base_units"])
            explained[row["asset"]] += amount if row["direction"] == "in" else -amount
        elif row["record"] == "fee":
            explained["native"] -= int(row["fee_nanoton"])

    # Jettons: the ones the wallet moved or holds, USDT, and --jettons, with the wallet's jetton wallet for each.
    jettons = {raw_address(h["jetton"]): h["address"] for h in holdings}
    moved = {row["asset"] for _, row in rows if row["record"] == "transfer" and row["asset"] != "native"}
    for master in moved | {raw_address(USDT)} | set(extra_jettons):
        if master not in jettons:
            found = v3(url, "jetton/wallets", owner_address=wallet, jetton_address=master, limit=1).get("jetton_wallets") or []
            jettons[master] = found[0]["address"] if found else None

    with ThreadPoolExecutor(workers) as pool:
        def check(master):
            jw = jettons[master]
            if not jw:
                return None
            before, after = jetton_balance(url, jw, seqno_before), jetton_balance(url, jw, seqno_end)
            locks = []
            if lock_status(url, jw, seqno_end) is not None:
                # Before the jetton wallet existed, nothing could lock it: read that as unlocked, not as a change.
                locks = value_changes(lambda s: lock_status(url, jw, s) or 0, seqno_before, seqno_end)[0]
            return before, after, locks
        checks = dict(zip(jettons, pool.map(check, jettons)))

    for master, result in checks.items():
        if not result:
            continue
        before, after, locks = result
        symbol, decimals = jetton_meta(url, master)
        gap = (after or 0) - (before or 0) - explained[master]
        if gap:
            rows.append((10 ** 30, {"record": "unexplained", "chain": CHAIN, "asset": master, "symbol": symbol,
                                    "jetton_wallet": raw_address(jettons[master]), "amount_base_units": str(gap),
                                    "amount": scaled(gap, decimals), "mc_seqno_start": seqno_before,
                                    "mc_seqno_end": seqno_end, "source": SOURCE,
                                    "note": "jetton balance change no transfer or burn accounts for (a mint, or an "
                                            "operation the indexer did not decode)"}))
        for seqno, old, new in locks:
            rows.append((10 ** 30 - 1, {"record": "admin", "chain": CHAIN, "tx_hash": None, "mc_seqno": seqno,
                                        "timestamp_utc": iso(mc_time(url, seqno)), "asset": master, "symbol": symbol,
                                        "jetton_wallet": raw_address(jettons[master]),
                                        "action": "unfrozen" if new == 0 else "frozen", "subject": wallet,
                                        "lock_status": LOCK_STATUS.get(new, new),
                                        "previous_lock_status": LOCK_STATUS.get(old, old),
                                        "candidates": candidates(url, jettons[master], seqno),
                                        "discovered_by": "state_change", "source": SOURCE}))
    rows.sort(key=lambda r: r[0])
    for _, row in rows:
        print(json.dumps(row), flush=True)

    balance_now = num(http("GET", f"{url}/api/v2/getAddressBalance", params={"address": wallet}).get("result"))
    print(json.dumps({"record": "status", "chain": CHAIN, "mc_seqno": seqno_end, "asset": "native", "symbol": NATIVE,
                      "holder": wallet, "balance_end": None if last is None else str(last),
                      "balance_now": str(balance_now), "source": SOURCE}), flush=True)
    for master, jw in sorted(jettons.items()):
        symbol, decimals = jetton_meta(url, master)
        supply, mintable, admin = jetton_data(url, master, seqno_end)
        bal = jetton_balance(url, jw, seqno_end) if jw else None
        status = lock_status(url, jw, seqno_end) if jw else None
        print(json.dumps({"record": "status", "chain": CHAIN, "mc_seqno": seqno_end, "asset": master, "symbol": symbol,
                          "decimals": decimals, "holder": wallet, "jetton_wallet": raw_address(jw),
                          "balance_base_units": None if bal is None else str(bal),
                          "holder_frozen": None if status is None else status != 0,
                          "lock_status": LOCK_STATUS.get(status, status), "admin": admin, "mintable": mintable,
                          "total_supply": None if supply is None else str(supply), "source": SOURCE}), flush=True)

    # Reconciliation.
    print(f"# {len(txs)} account transactions, {len(transfers)} jetton transfers, {len(burns)} jetton burns",
          file=sys.stderr)
    if from_receipt:
        print(f"# {from_receipt} transactions had a balance the indexer did not keep (several transactions of the "
              "account in one block); their fee is from the receipt (fee_basis receipt)", file=sys.stderr)
    change = 0 if first is None or last is None else last - first
    ton_ok = change == explained["native"] and not breaks
    print(f"# TON: balance change {change}, explained {explained['native']}, {len(breaks)} breaks -> "
          f"{'OK' if ton_ok else 'MISMATCH'}", file=sys.stderr)
    for lt, h, prev, before in breaks[:5]:
        print(f"# break: transaction {h} (lt {lt}): balance before {before}, previous transaction left {prev}",
              file=sys.stderr)
    if not end_ts and last is not None and balance_now != last:
        print(f"# warning: TON balance now {balance_now}, last balance in the window {last}: a transaction after the "
              "last one listed changed it", file=sys.stderr)
    for master, result in sorted(checks.items()):
        name = jetton_meta(url, master)[0] or master
        if not result:
            print(f"# {name}: the wallet has no jetton wallet", file=sys.stderr)
            continue
        before, after, locks = result
        actual = (after or 0) - (before or 0)
        status = "OK" if actual == explained[master] else f"MISMATCH by {actual - explained[master]} (unexplained row)"
        print(f"# {name} ({master}): balance change {actual}, explained {explained[master]} -> {status}; "
              f"lock status changes {len(locks)}", file=sys.stderr)


def supply_report(url, masters, start_ts, end_ts, max_changes, workers):
    seqno_before = mc_seqno(url, start_ts - 1)
    seqno_end = mc_seqno(url, end_ts - 1) if end_ts else mc_seqno(url)
    print(f"# ton window {iso(start_ts)} .. {iso(end_ts) if end_ts else 'now'}: masterchain blocks "
          f"{seqno_before}..{seqno_end}", file=sys.stderr)
    for master in masters:
        symbol, decimals = jetton_meta(url, master)
        name = symbol or master
        supply = lambda s, m=master: jetton_data(url, m, s)[0]
        admin = lambda s, m=master: jetton_data(url, m, s)[2]
        changes, complete = value_changes(supply, seqno_before, seqno_end, limit=max_changes)
        admins, _ = value_changes(admin, seqno_before, seqno_end)
        with ThreadPoolExecutor(workers) as pool:
            cands = list(pool.map(lambda c: candidates(url, master, c[0]), changes + admins))
        total = Counter()
        for (seqno, before, after), cand in zip(changes, cands):
            if before is None or after is None:
                print(f"# warning: {name} supply unreadable around masterchain block {seqno}; change skipped",
                      file=sys.stderr)
                continue
            delta = after - before
            kind = "mint" if delta > 0 else "burn"
            total[kind] += abs(delta)
            print(json.dumps({"record": "supply", "chain": CHAIN, "mc_seqno": seqno,
                              "timestamp_utc": iso(mc_time(url, seqno)), "kind": kind, "asset": raw_address(master),
                              "symbol": symbol, "amount_base_units": str(abs(delta)),
                              "amount": scaled(abs(delta), decimals), "supply_after": str(after), "candidates": cand,
                              "discovered_by": "state_change", "source": SOURCE}), flush=True)
        for (seqno, before, after), cand in zip(admins, cands[len(changes):]):
            print(json.dumps({"record": "admin", "chain": CHAIN, "tx_hash": None, "mc_seqno": seqno,
                              "timestamp_utc": iso(mc_time(url, seqno)), "asset": raw_address(master),
                              "symbol": symbol, "action": "admin_changed" if after else "admin_dropped",
                              "subject": after, "previous": before, "candidates": cand,
                              "discovered_by": "state_change", "source": SOURCE}), flush=True)
        supply_end, mintable, admin_end = jetton_data(url, master, seqno_end)
        print(json.dumps({"record": "status", "chain": CHAIN, "mc_seqno": seqno_end, "asset": raw_address(master),
                          "symbol": symbol, "decimals": decimals,
                          "total_supply": None if supply_end is None else str(supply_end), "mintable": mintable,
                          "admin": admin_end, "source": SOURCE}), flush=True)
        state = "complete" if complete else f"INCOMPLETE: stopped at --max-changes {max_changes}"
        print(f"# {name}: supply {supply(seqno_before)} -> {supply_end}, minted {scaled(total['mint'], decimals)}, "
              f"burnt {scaled(total['burn'], decimals)} in {len(changes)} blocks ({state}); admin {admin(seqno_before)} "
              f"-> {admin_end}, {len(admins)} changes", file=sys.stderr)


def addresses(parser, option, value):
    """The addresses in a comma-separated option, as raw workchain:HEX. Anything else stops the run."""
    out = []
    for a in (value or "").split(","):
        if a.strip():
            raw = raw_address(a)
            if raw is None:
                parser.error(f"{option}: {a.strip()!r} is not a TON address (raw 0:<64 hex> or user-friendly EQ.../UQ...)")
            out.append(raw)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--supply-jettons", default="", help="jetton masters whose supply and admin changes to report, comma-separated")
    parser.add_argument("--jettons", default="",
                        help="jetton masters to check for the wallet as well as USDT and the ones it moved or holds, comma-separated")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to now")
    parser.add_argument("--max-changes", type=int, default=200, help="supply changes to find per jetton (supply report)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    wallets = addresses(parser, "--address", args.address)
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    masters = addresses(parser, "--supply-jettons", args.supply_jettons)
    extra = addresses(parser, "--jettons", args.jettons)
    if not wallets and not masters:
        parser.error("give --address, --supply-jettons, or both")

    url = ton_url()
    start_ts = to_unix(args.start)
    end_ts = to_unix(args.end) if args.end else None
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: ton", file=sys.stderr)
    if wallets:
        report(url, wallets[0], start_ts, end_ts, extra, args.workers)
    if masters:
        supply_report(url, masters, start_ts, end_ts, args.max_changes, args.workers)


if __name__ == "__main__":
    main()
