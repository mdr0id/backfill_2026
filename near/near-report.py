#!/usr/bin/env python3
"""
NEAR wallet report over Quicknode RPC, without a full-chain scan.

NEAR RPC has no index from an account to its transactions, so the report finds the blocks that touched the wallet by
binary-searching its state over the window: its account (balance, locked, storage, code), its access keys with
their nonces, and its balance of each token given. Every transaction the wallet signs raises a key's nonce, which
never goes back down, and a plain wallet's balance only falls through transactions it signs, so for a wallet with no
contract deployed the search finds every block where any of that changed. EXPERIMENTAL_changes then names the cause
of each change: the transaction or receipt.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the latest block).
JSON Lines rows:
    transfer     one row per NEAR balance change in the wallet, split by cause: kind is transfer, function_call,
                 gas_prepaid (deducted when the wallet signs), gas_refund (unused gas returned by the system), refund,
                 stake, create_account, delete_account, or the cause type; and one row per change in each token
                 given with --tokens, with kind the token method that moved it (ft_transfer, ft_transfer_call,
                 ft_resolve_transfer, mint, burn, ...)
    fee          one row per transaction the wallet signed: tokens_burnt summed over the transaction's outcome and
                 every receipt outcome, the NEAR the signer paid for gas
    admin        one row per access key added to or deleted from the wallet; a full-access key is control of the
                 account, so full_access_key_added and full_access_key_deleted are NEAR's owner changes
    unexplained  a block where the wallet's token balance changed by more than the receipts found account for
    status       at the window's last block: balance, locked balance, storage, code hash, access keys, and token
                 balances

Supply report (--supply-tokens): each token's total supply at the block before the window and at its last block.
"near" gives native NEAR's total supply from the block header.

Reconciliation. Stderr prints, per asset, the wallet's balance change over the window against the rows found. Fee
rows are not counted there: the gas_prepaid and gas_refund rows are the balance movements, and the fee is what the
two leave burnt.

The window is a time range (--start, --end) or a height range (--start-height, --end-height). Errors never include
the endpoint URL, which holds its token.

Usage
  export QN_NEAR_URL=https://<name>.near-mainnet.quiknode.pro/<token>/
  python near-report.py --address alice.near [--tokens usdt.tether-token.near,...] [--start ISO] [--end ISO]
  python near-report.py --supply-tokens near,usdt.tether-token.near [--start ISO] [--end ISO]
  Every account given must be a valid NEAR account ID; anything else stops the run before any request.

Needs an archive endpoint (Quicknode serves NEAR mainnet from genesis, height 9820210).
"""
import argparse
import base64
import functools
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import requests

DEFAULT_START = "2026-01-01T00:00:00Z"
SOURCE = "Quicknode NEAR RPC"
CHAIN = "near"
FIRST_HEIGHT = 9820210  # genesis of NEAR mainnet, where the endpoint's archive starts
NEAR_DECIMALS = 24
NO_CODE = "11111111111111111111111111111111"  # code_hash of an account with no contract
ACCOUNT_ID = re.compile(r"^(?=.{2,64}$)(([a-z\d]+[-_])*[a-z\d]+\.)*([a-z\d]+[-_])*[a-z\d]+$")
KINDS = {"Transfer": "transfer", "FunctionCall": "function_call", "Stake": "stake", "AddKey": "add_key",
         "DeleteKey": "delete_key", "CreateAccount": "create_account", "DeleteAccount": "delete_account",
         "DeployContract": "deploy_contract", "Delegate": "delegate_action"}
SESSION = requests.Session()


# ---------- helpers ----------

class RpcError(Exception):
    def __init__(self, method, cause, detail):
        super().__init__(f"{method}: {cause}: {detail}")
        self.cause = cause


class EndpointError(Exception):
    """An HTTP or connection failure, described without the endpoint URL, which holds the token."""


def near_url():
    url = os.environ.get("QN_NEAR_URL", "").strip().removeprefix("curl ").strip().strip("'\"").rstrip("/")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_NEAR_URL to your Quicknode NEAR endpoint URL (starting with https://).")
    return url


def http(url, payload, retries=6):
    for attempt in range(retries):
        try:
            resp = SESSION.post(url, json=payload, timeout=120)
        except requests.RequestException as e:
            raise EndpointError(f"{type(e).__name__} reaching the endpoint") from None  # its message holds the URL
        if resp.status_code != 429 and resp.status_code < 500:
            if resp.status_code >= 400:
                raise EndpointError(f"HTTP {resp.status_code} from the endpoint")
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise EndpointError(f"HTTP {resp.status_code} from the endpoint after {retries} tries")


def rpc(url, method, params):
    out = http(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in out:
        err = out["error"]
        raise RpcError(method, (err.get("cause") or {}).get("name") or err.get("name"), json.dumps(err)[:300])
    result = out["result"]
    if isinstance(result, dict) and isinstance(result.get("error"), str):  # older query errors come in the result
        raise RpcError(method, "QUERY_ERROR", result["error"][:300])
    return result


def to_ns(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp()) * 10 ** 9


def iso(ns):
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).isoformat()


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def missing_account(e):
    return e.cause == "UNKNOWN_ACCOUNT" or "does not exist" in str(e)


def key_scope(permission):
    """An access key's permission without the FunctionCall allowance, which falls each time the key pays for gas."""
    if isinstance(permission, dict) and "FunctionCall" in permission:
        return {"FunctionCall": {k: v for k, v in permission["FunctionCall"].items() if k != "allowance"}}
    return permission


def decoded_args(text):
    """A FunctionCall's base64 args as a dict, or {} where they are not JSON."""
    try:
        out = json.loads(base64.b64decode(text or ""))
        return out if isinstance(out, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def actions_of(actions):
    """[(kind, deposit, method, args)] from a transaction's or receipt's actions."""
    out = []
    for action in actions or []:
        if isinstance(action, str):  # actions without fields, such as "CreateAccount"
            out.append((KINDS.get(action, action.lower()), 0, None, {}))
            continue
        name, body = next(iter(action.items()))
        body = body if isinstance(body, dict) else {}
        out.append((KINDS.get(name, name.lower()), int(body.get("deposit") or 0), body.get("method_name"),
                    decoded_args(body.get("args"))))
    return out


# ---------- chain reads ----------

@functools.lru_cache(maxsize=None)
def block_header(url, height):
    """The header of the block at height, or None where no block was produced at that height."""
    try:
        return rpc(url, "block", {"block_id": height})["header"]
    except RpcError as e:
        if e.cause == "UNKNOWN_BLOCK":
            return None
        raise


def produced_at_or_after(url, height, top):
    while height < top and block_header(url, height) is None:
        height += 1
    return height


def at(url, height):
    """The last produced height at or before height; state at height is the state there."""
    while block_header(url, height) is None:
        height -= 1
    return height


def latest_height(url):
    return rpc(url, "block", {"finality": "final"})["header"]["height"]


def height_at(url, ns, top):
    """First produced block at or after ns (binary search on block times, stepping over heights with no block)."""
    lo, hi = FIRST_HEIGHT, top
    while lo < hi:
        mid = (lo + hi) // 2
        h = produced_at_or_after(url, mid, top)
        if block_header(url, h)["timestamp"] < ns:
            lo = h + 1
        else:
            hi = mid
    return produced_at_or_after(url, lo, top)


def block_hash(url, height):
    return block_header(url, at(url, height))["hash"]


def block_time(url, height):
    return iso(block_header(url, at(url, height))["timestamp"])


@functools.lru_cache(maxsize=None)
def account(url, wallet, height):
    """(amount, locked, storage_usage, code_hash) of the wallet at a height, or None where it did not exist."""
    try:
        r = rpc(url, "query", {"request_type": "view_account", "block_id": height, "account_id": wallet})
    except RpcError as e:
        if missing_account(e):
            return None
        raise
    return int(r["amount"]), int(r["locked"]), r["storage_usage"], r["code_hash"]


@functools.lru_cache(maxsize=None)
def access_keys(url, wallet, height):
    """((public_key, permission JSON without allowance, nonce), ...) of the wallet's access keys at a height."""
    try:
        r = rpc(url, "query", {"request_type": "view_access_key_list", "block_id": height, "account_id": wallet})
    except RpcError as e:
        if missing_account(e):
            return ()
        raise
    return tuple(sorted((k["public_key"], json.dumps(key_scope(k["access_key"]["permission"]), sort_keys=True),
                         k["access_key"]["nonce"]) for k in r["keys"]))


@functools.lru_cache(maxsize=None)
def view(url, contract, method, args_json, height):
    """The decoded JSON result of a contract view method at a height."""
    r = rpc(url, "query", {"request_type": "call_function", "block_id": height, "account_id": contract,
                           "method_name": method, "args_base64": base64.b64encode(args_json.encode()).decode()})
    return json.loads(bytes(r["result"]).decode())


def ft_balance(url, token, wallet, height):
    """The wallet's balance of a token at a height, or None where the token could not answer (not yet deployed)."""
    try:
        return int(view(url, token, "ft_balance_of", json.dumps({"account_id": wallet}), height))
    except RpcError:
        return None


@functools.lru_cache(maxsize=None)
def ft_metadata(url, token):
    """(symbol, decimals) of a token, from its ft_metadata."""
    try:
        meta = view(url, token, "ft_metadata", "{}", at(url, latest_height(url)))
        return meta.get("symbol"), meta.get("decimals")
    except RpcError:
        return None, None


def changes(url, kind, account_ids, height, **extra):
    return rpc(url, "EXPERIMENTAL_changes", {"changes_type": kind, "account_ids": account_ids, "block_id": height,
                                             **extra})["changes"]


@functools.lru_cache(maxsize=None)
def receipt(url, receipt_id):
    """The receipt (predecessor, receiver, actions), or None where the endpoint cannot return it."""
    try:
        return rpc(url, "EXPERIMENTAL_receipt", {"receipt_id": receipt_id})
    except (RpcError, EndpointError) as e:
        print(f"# warning: EXPERIMENTAL_receipt {receipt_id} failed: {e}", file=sys.stderr)
        return None


@functools.lru_cache(maxsize=None)
def tx_status(url, tx_hash, signer):
    """The transaction with its outcome and every receipt outcome, or None where the endpoint cannot return it."""
    try:
        return rpc(url, "EXPERIMENTAL_tx_status", {"tx_hash": tx_hash, "sender_account_id": signer,
                                                   "wait_until": "EXECUTED"})
    except (RpcError, EndpointError) as e:
        print(f"# warning: EXPERIMENTAL_tx_status {tx_hash} failed: {e}", file=sys.stderr)
        return None


def value_changes(read, lo, hi):
    """(height, before, after) for each height in (lo, hi] where read differs from the height before, in order.

    Found by halving each range whose ends differ, so a value that changes and changes back is not seen.
    """
    found, stack = [], [(lo, read(lo), hi, read(hi))]
    while stack:
        a, va, b, vb = stack.pop()
        if va == vb:
            continue
        if b - a == 1:
            found.append((b, va, vb))
            continue
        m = (a + b) // 2
        vm = read(m)
        stack += [(m, vm, b, vb), (a, va, m, vm)]  # the earlier half is searched first
    return found


# ---------- rows ----------

def native_rows(url, wallet, base, change, delta, fees):
    """Transfer rows for one change in the wallet's NEAR balance, and a fee row the first time a transaction is seen."""
    cause = change["cause"]
    ctype = cause["type"]
    direction = "in" if delta > 0 else "out"
    row = {"record": "transfer", **base, "tx_hash": cause.get("tx_hash"), "receipt_id": cause.get("receipt_hash"),
           "success": None, "direction": direction, "asset": "near", "symbol": "NEAR", "counterparty": None,
           "cause": ctype, "method": None, "discovered_by": "balance_search", "source": SOURCE}

    def moved(amount, **fields):
        return {**row, "amount_base_units": str(amount), "amount": scaled(amount, NEAR_DECIMALS), **fields}

    if ctype == "transaction_processing":
        tx = tx_status(url, cause["tx_hash"], wallet)
        if tx is None:
            return [moved(abs(delta), kind="transaction")]
        transaction = tx["transaction"]
        acts = actions_of(transaction["actions"])
        success = "Failure" not in tx["status"]
        deposit = sum(d for _, d, _, _ in acts)
        rows = []
        if deposit:
            kind, _, method, _ = next(a for a in acts if a[1])
            rows.append(moved(deposit, kind=kind, method=method, counterparty=transaction["receiver_id"],
                              success=success))
        if -delta - deposit:
            rows.append(moved(-delta - deposit, kind="gas_prepaid", success=success))
        if cause["tx_hash"] not in fees:
            outcomes = [tx["transaction_outcome"]] + tx["receipts_outcome"]
            burnt = sum(int(o["outcome"]["tokens_burnt"]) for o in outcomes)
            fees.add(cause["tx_hash"])
            rows.append({"record": "fee", **base, "tx_hash": cause["tx_hash"], "success": success, "payer": wallet,
                         "fee_base_units": str(burnt), "fee": scaled(burnt, NEAR_DECIMALS), "fee_symbol": "NEAR",
                         "fee_detail": {"gas_burnt": sum(o["outcome"]["gas_burnt"] for o in outcomes),
                                        "outcomes": len(outcomes), "receiver_id": transaction["receiver_id"],
                                        "actions": [k for k, _, _, _ in acts]},
                         "discovered_by": "balance_search", "source": SOURCE})
        return rows
    if cause.get("receipt_hash"):
        rc = receipt(url, cause["receipt_hash"])
        if rc is None:
            return [moved(abs(delta), kind=ctype)]
        pred = rc["predecessor_id"]
        acts = actions_of((rc["receipt"].get("Action") or {}).get("actions"))
        if ctype == "action_receipt_gas_reward":
            kind, method = "gas_reward", None
        elif pred == "system":
            kind, method = ("gas_refund" if direction == "in" and acts and acts[0][0] == "transfer" else "refund"), None
        else:
            kind, _, method, _ = next((a for a in acts if a[1]), acts[0] if acts else (ctype, 0, None, {}))
        return [moved(abs(delta), kind=kind, method=method, counterparty=pred)]
    return [moved(abs(delta), kind=ctype)]  # validator rewards, migrations and other causes without a receipt


def token_rows(url, wallet, token, base, delta, workers):
    """Transfer rows for one block's change in the wallet's balance of a token, from the receipts that touched it."""
    symbol, decimals = ft_metadata(url, token)
    hashes = sorted({c["cause"]["receipt_hash"] for c in changes(url, "data_changes", [token], base["height"],
                                                                 key_prefix_base64="")
                     if c["cause"].get("receipt_hash")})
    with ThreadPoolExecutor(workers) as pool:
        receipts = [r for r in pool.map(lambda h: receipt(url, h), hashes) if r]
    matched = []
    for rc in receipts:
        for kind, _, method, args in actions_of((rc["receipt"].get("Action") or {}).get("actions")):
            if kind != "function_call" or (method or "").startswith("storage_"):
                continue  # storage registrations move NEAR deposits, not the token
            if rc["predecessor_id"] == wallet or json.dumps(wallet) in json.dumps(args):
                matched.append((rc, method, args))
    rows = []
    for rc, method, args in matched:
        pred = rc["predecessor_id"]
        if len(matched) == 1:
            amount, direction = abs(delta), "in" if delta > 0 else "out"
        else:
            amount = int(args["amount"]) if str(args.get("amount", "")).isdigit() else None
            direction = "out" if pred == wallet and args.get("receiver_id") != wallet else "in"
        other = args.get("receiver_id") if direction == "out" or pred == token else pred
        rows.append({"record": "transfer", **base, "tx_hash": None, "receipt_id": rc["receipt_id"], "success": None,
                     "direction": direction, "kind": method, "asset": token, "symbol": symbol,
                     "amount_base_units": None if amount is None else str(amount),
                     "amount": None if amount is None else scaled(amount, decimals), "counterparty": other,
                     "cause": "receipt_processing", "method": method, "discovered_by": "balance_search",
                     "source": SOURCE})
    return rows


# ---------- reports ----------

def window(url, start_iso, end_iso, start_height, end_height):
    top = latest_height(url)
    start_h = start_height if start_height is not None else height_at(url, to_ns(start_iso), top)
    if end_height is not None:
        end_h = end_height
    else:
        end_h = height_at(url, to_ns(end_iso), top) - 1 if end_iso else top
    if start_h > end_h:
        sys.exit(f"No blocks between height {start_h} and height {end_h}.")
    start_h = max(start_h, FIRST_HEIGHT + 1)
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: near mainnet, heights {start_h}..{end_h}, "
          f"first block {block_time(url, start_h)} hash {block_hash(url, start_h)}, "
          f"last block {block_time(url, end_h)} hash {block_hash(url, end_h)}", file=sys.stderr)
    return start_h, end_h


def report(url, wallet, tokens, start_h, end_h, workers):
    def state(h):
        h = at(url, h)
        return account(url, wallet, h), access_keys(url, wallet, h), tuple(ft_balance(url, t, wallet, h) for t in tokens)

    found = value_changes(state, start_h - 1, end_h)
    rows, fees = [], set()
    explained = defaultdict(int)
    for h, prev, cur in found:
        base = {"chain": CHAIN, "height": h, "block_hash": block_hash(url, h), "timestamp_utc": block_time(url, h)}

        if prev[0] != cur[0]:
            amount = prev[0][0] if prev[0] else 0
            for change in changes(url, "account_changes", [wallet], h):
                new = int(change["change"]["amount"]) if change["type"] == "account_update" else 0
                delta, amount = new - amount, new
                if delta:
                    explained["near"] += delta
                    rows += native_rows(url, wallet, base, change, delta, fees)
            if amount != (cur[0][0] if cur[0] else 0):
                print(f"# warning: height {h}: account changes end at {amount} yoctoNEAR, view_account shows "
                      f"{cur[0][0] if cur[0] else 0}", file=sys.stderr)

        before = {(k, p) for k, p, _ in prev[1]}
        after = {(k, p) for k, p, _ in cur[1]}
        if before != after:
            causes = {c["change"]["public_key"]: c["cause"] for c in changes(url, "all_access_key_changes", [wallet], h)}
            for (key, perm), verb in [(k, "added") for k in sorted(after - before)] + \
                                     [(k, "deleted") for k in sorted(before - after)]:
                scope = "full_access" if json.loads(perm) == "FullAccess" else "function_call"
                cause = causes.get(key, {})
                rows.append({"record": "admin", **base, "tx_hash": cause.get("tx_hash"),
                             "receipt_id": cause.get("receipt_hash"), "action": f"{scope}_key_{verb}",
                             "subject": key, "permission": json.loads(perm), "previous": None,
                             "event": cause.get("type"), "source": SOURCE})

        for i, token in enumerate(tokens):
            delta = (cur[2][i] or 0) - (prev[2][i] or 0)
            if not delta:
                continue
            found_rows = token_rows(url, wallet, token, base, delta, workers)
            signed = sum(int(r["amount_base_units"] or 0) * (1 if r["direction"] == "in" else -1) for r in found_rows)
            explained[token] += signed
            rows += found_rows
            if signed != delta:
                symbol, decimals = ft_metadata(url, token)
                rows.append({"record": "unexplained", **base, "asset": token, "symbol": symbol,
                             "amount_base_units": str(delta - signed), "amount": scaled(delta - signed, decimals),
                             "source": SOURCE, "note": "token balance change in this block that no receipt found "
                                                       "accounts for"})
    for row in rows:
        print(json.dumps(row), flush=True)

    first, last = state(start_h - 1), state(end_h)
    balances = {t: last[2][i] for i, t in enumerate(tokens)}
    print(json.dumps({
        "record": "status", "chain": CHAIN, "height": end_h, "block_hash": block_hash(url, end_h), "holder": wallet,
        "balance": str(last[0][0]) if last[0] else None, "locked": str(last[0][1]) if last[0] else None,
        "storage_usage": last[0][2] if last[0] else None, "code_hash": last[0][3] if last[0] else None,
        "access_keys": [{"public_key": k, "permission": json.loads(p), "nonce": n} for k, p, n in last[1]],
        "token_balances": {t: None if b is None else str(b) for t, b in balances.items()},
        "source": SOURCE}), flush=True)

    signed_txs = sum(1 for row in rows if row["record"] == "fee")
    print(f"# heights {start_h}..{end_h}: {len(found)} blocks changed the wallet, {signed_txs} transactions signed by "
          f"the wallet", file=sys.stderr)
    actual = {"near": (last[0][0] if last[0] else 0) - (first[0][0] if first[0] else 0)}
    for i, token in enumerate(tokens):
        actual[token] = (last[2][i] or 0) - (first[2][i] or 0)
    for asset, change in actual.items():
        name = "NEAR" if asset == "near" else ft_metadata(url, asset)[0] or asset
        status = "OK" if change == explained[asset] else f"MISMATCH by {change - explained[asset]}"
        print(f"# {name}: balance change {change}, explained {explained[asset]} -> {status}", file=sys.stderr)
    if last[0] and last[0][3] != NO_CODE:
        print("# warning: the wallet has a contract deployed, so its balance can fall without a signed transaction "
              "and a change that reverses between two reads can be missed", file=sys.stderr)
    unexplained = sum(1 for row in rows if row["record"] == "unexplained")
    if unexplained:
        print(f"# warning: {unexplained} blocks have token balance changes nothing found explains (unexplained rows)",
              file=sys.stderr)
    counts = Counter(row["action"] for row in rows if row["record"] == "admin")
    if counts:
        print("# admin: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())), file=sys.stderr)


def supply_report(url, tokens, start_h, end_h):
    for token in tokens:
        if token == "near":
            symbol, decimals = "NEAR", NEAR_DECIMALS

            def supply(h):
                return int(block_header(url, at(url, h))["total_supply"])
        else:
            symbol, decimals = ft_metadata(url, token)

            def supply(h):
                return int(view(url, token, "ft_total_supply", "{}", at(url, h)))
        s0, s1 = supply(start_h - 1), supply(end_h)
        print(json.dumps({"record": "status", "chain": CHAIN, "height": end_h, "asset": token, "symbol": symbol,
                          "total_supply": str(s1), "total_supply_before_window": str(s0),
                          "change_base_units": str(s1 - s0), "change": scaled(s1 - s0, decimals),
                          "source": SOURCE}), flush=True)
        print(f"# supply {symbol or token}: {s0} at height {at(url, start_h - 1)} -> {s1} at height {at(url, end_h)}, "
              f"change {s1 - s0}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--tokens", default="", help="token contracts whose balance to follow, comma-separated")
    parser.add_argument("--supply-tokens", default="", help="token contracts (or near) whose total supply to report")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest block")
    parser.add_argument("--start-height", type=int, help="first height of the window, in place of --start")
    parser.add_argument("--end-height", type=int, help="last height of the window, in place of --end")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    wallets = [a.strip() for a in (args.address or "").split(",") if a.strip()]
    tokens = [t.strip() for t in args.tokens.split(",") if t.strip()]
    supply = [t.strip() for t in args.supply_tokens.split(",") if t.strip()]
    for a in wallets + tokens + [t for t in supply if t != "near"]:
        if not ACCOUNT_ID.match(a):
            parser.error(f"{a!r} is not a NEAR account ID")
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    if tokens and not wallets:
        parser.error("--tokens needs --address")
    if not wallets and not supply:
        parser.error("give --address, --supply-tokens, or both")

    url = near_url()
    start_h, end_h = window(url, args.start, args.end, args.start_height, args.end_height)
    if wallets:
        report(url, wallets[0], tokens, start_h, end_h, args.workers)
    if supply:
        supply_report(url, supply, start_h, end_h)


if __name__ == "__main__":
    main()
