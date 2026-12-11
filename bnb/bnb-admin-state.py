#!/usr/bin/env python3
"""
Token admin state on BNB Smart Chain over a time window, read from contract state rather than from events.

Events miss admin actions that a contract does not log, or logs in a form the reports do not know:
an owner set by setOwnerAddress(address), a freeze through a custom function. Contract state does
not. For each token given, this reads at the block before the window and at its last block:
  owner      owner(), getOwner() (BEP-20), and any --owner-getters
  proxy      the EIP-1967 admin and implementation slots
  paused     paused()
  holders    for each --holders address: isBlacklisted (USDC style), isBlackListed (USDT style),
             isFrozen (Paxos style), frozen (USD1 and FDUSD style), and any --holder-getters
Where a value differs between the two ends, it halves the range of blocks until it finds each block
where the value changed, then traces that block for the calls into the token, with their method IDs,
full input, and, where the signature is known, the function name. Calls whose input names the holder
(or, for an owner or proxy slot, the new address) come first.

Rows (JSON Lines on stdout):
  admin_state         one per value the token exposes: the value at both ends and the number of changes
  admin_state_change  one per change: the block, the value before and after, what kind of change it is,
                      and the calls into the token in that block that could have made it (candidates)
Stderr prints a line per value and a line per change.

A value that changes and changes back between two reads of the search is not seen; --samples adds
evenly spaced reads to narrow that. Only values the contract exposes through a view function or the
EIP-1967 slots are covered. Function names come from web3_sha3 on the endpoint.

The window is a time range (--start, --end) or a block range (--start-block, --end-block). A block range
covers exactly the blocks a Quicknode Stream delivers, so compare-bnb.py can check each change against the
stream's calls into the token.

Usage
  export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
  python bnb-admin-state.py --tokens 0x...,0x... [--holders 0x...,0x...] [--start ISO] [--end ISO]
      [--owner-getters "ownerAddress()"] [--holder-getters "isBlocked(address)"]
      [--signatures "setOwnerAddress(address)"] [--samples N]
  or with --start-block N --end-block M in place of --start and --end
Signature lists are separated by semicolons, since signatures contain commas.
"""
import argparse
import functools
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

ENV = "QN_BSC_URL"
SOURCE = "Quicknode BNB Smart Chain RPC"
CHAINS = {56: "bsc", 97: "bsc-testnet"}
DEFAULT_START = "2026-01-01T00:00:00Z"
ZERO = "0x" + "0" * 40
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


OWNER = "0x8da5cb5b"   # owner()
PAUSED = "0x5c975abb"  # paused()
SYMBOL = "0x95d89b41"  # symbol()
HOLDER_FLAGS = [("isBlacklisted(address)", "0xfe575a87"),  # USDC style
                ("isBlackListed(address)", "0xe47d6060"),  # USDT style
                ("isFrozen(address)", "0xe5839836")]       # Paxos style
EIP1967_ADMIN = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
EIP1967_IMPLEMENTATION = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
# Calls that move tokens but cannot change admin state, left out of the candidates.
ROUTINE = {"0xa9059cbb", "0x23b872dd", "0x095ea7b3"}  # transfer, transferFrom, approve
ROUTINE_SIGNATURES = ["increaseAllowance(address,uint256)", "decreaseAllowance(address,uint256)",
                      "permit(address,address,uint256,uint256,uint8,bytes32,bytes32)",
                      "transferWithAuthorization(address,address,uint256,uint256,uint256,bytes32,uint8,bytes32,bytes32)",
                      "receiveWithAuthorization(address,address,uint256,uint256,uint256,bytes32,uint8,bytes32,bytes32)"]
EXTRA_OWNER_GETTERS = ["getOwner()"]
EXTRA_HOLDER_GETTERS = ["frozen(address)"]  # USD1 and FDUSD style
# Names for the method IDs of candidate calls.
KNOWN_SIGNATURES = [
    "transferOwnership(address)", "acceptOwnership()", "renounceOwnership()", "claimOwnership()",
    "setOwner(address)", "setOwnerAddress(address)", "changeOwner(address)", "updateOwner(address)",
    "pause()", "unpause()",
    "blacklist(address)", "unBlacklist(address)", "addBlackList(address)", "removeBlackList(address)",
    "destroyBlackFunds(address)", "freeze(address)", "unfreeze(address)", "freezeAddress(address)",
    "unfreezeAddress(address)", "wipeFrozenAddress(address)", "drain(address)",
    "reallocate(address,address,uint256)",
    "mint(address,uint256)", "mint(uint256)", "burn(uint256)", "burn(address,uint256)", "burnFrom(address,uint256)",
    "issue(uint256)", "redeem(uint256)", "configureMinter(address,uint256)", "removeMinter(address)",
    "updateBlacklister(address)", "updatePauser(address)", "updateMasterMinter(address)",
    "upgradeTo(address)", "upgradeToAndCall(address,bytes)", "changeAdmin(address)",
]


# ---------- helpers ----------

def endpoint():
    url = os.environ.get(ENV, "").strip().strip("'\"")
    if not url.startswith(("http://", "https://")):
        sys.exit(f"Set {ENV} to your Quicknode BNB Smart Chain endpoint URL (starting with https://).")
    return url


def rpc(url, method, *params, retries=6):
    for attempt in range(retries):
        resp = safely(SESSION.post, url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)},
                            timeout=120)
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
            continue
        raise_for_status(resp)
        body = resp.json()
        if "error" in body:
            raise RuntimeError(f"{method}: {body['error']}")
        return body["result"]
    raise RuntimeError(f"{method}: no answer after {retries} attempts")


def num(value):
    return int(value, 16)


def addr(value):
    return "0x" + value.lower().removeprefix("0x").rjust(40, "0")


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def split(value, sep):
    return [v.strip() for v in value.split(sep) if v.strip()] if value else []


def decode_string(raw):
    """An ABI string, or a bytes32 padded with zeros, as returned by symbol()."""
    if not raw:
        return None
    data = bytes.fromhex(raw[2:])
    try:
        if len(data) >= 64 and int.from_bytes(data[:32], "big") == 32:
            return data[64:64 + int.from_bytes(data[32:64], "big")].decode("utf-8", "replace")
        return data[:32].rstrip(b"\0").decode("utf-8", "replace")
    except ValueError:
        return None


# ---------- chain reads ----------

@functools.lru_cache(maxsize=None)
def header(url, n):
    return rpc(url, "eth_getBlockByNumber", hex(n), False)


def head(url):
    """The latest finalized block and "finalized", or the latest block and "latest" where the endpoint has no finalized tag."""
    try:
        blk = rpc(url, "eth_getBlockByNumber", "finalized", False)
        if blk:
            return num(blk["number"]), "finalized"
    except (RuntimeError, requests.HTTPError):
        pass
    return num(rpc(url, "eth_blockNumber")), "latest"


def block_at(url, unix_ts, top):
    """First block at or after unix_ts, searching blocks [0, top]."""
    lo, hi = 0, top
    while lo < hi:
        mid = (lo + hi) // 2
        if num(header(url, mid)["timestamp"]) < unix_ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def window(url, start_iso, end_iso, start_block=None, end_block=None):
    """The chain name, the block before the window, and the window's last block.

    --start-block and --end-block, where given, take the place of --start and --end.
    """
    chain_id = num(rpc(url, "eth_chainId"))
    if chain_id not in CHAINS:
        sys.exit(f"The endpoint is chain {chain_id}, not BNB Smart Chain mainnet (56) or testnet (97).")
    chain = CHAINS[chain_id]
    top, tag = head(url)
    top_ts = num(header(url, top)["timestamp"])
    if start_block is not None:
        start_b = start_block
    else:
        if to_unix(start_iso) > top_ts:
            sys.exit(f"--start is after the {tag} block {top}.")
        start_b = block_at(url, to_unix(start_iso), top)
    if end_block is not None:
        end_b = min(end_block, top)
        if end_block > top:
            print(f"# warning: --end-block is past the {tag} block {top}, so the window stops there", file=sys.stderr)
    elif end_iso and to_unix(end_iso) <= top_ts:
        end_b = block_at(url, to_unix(end_iso), top) - 1
    else:
        end_b = top
        if end_iso:
            print(f"# warning: --end is past the {tag} block {top}, so the window stops there", file=sys.stderr)
    if tag == "latest":
        print("# warning: the endpoint has no finalized block tag, so the window's last blocks may still be reorganized",
              file=sys.stderr)
    if end_b < start_b:
        sys.exit("The window holds no blocks.")
    return chain, start_b - 1, end_b


@functools.lru_cache(maxsize=None)
def call(url, to, data, block):
    """eth_call result at a block, or None where it reverts or returns nothing (the function is missing)."""
    try:
        out = rpc(url, "eth_call", {"to": to, "data": data}, hex(block))
    except RuntimeError:
        return None
    return out if out and out != "0x" else None


def read_address(url, to, data, block):
    raw = call(url, to, data, block)
    return None if raw is None else "0x" + raw[2:66][-40:].lower()


def read_bool(url, to, data, block):
    raw = call(url, to, data, block)
    return None if raw is None else int(raw[2:66], 16) != 0


@functools.lru_cache(maxsize=None)
def read_slot(url, to, slot, block):
    """The address held in a storage slot at a block."""
    try:
        return "0x" + rpc(url, "eth_getStorageAt", to, slot, hex(block))[-40:].lower()
    except RuntimeError:
        return None


def has_code(url, to, block):
    """Whether the address held contract code at a block, or None where the endpoint cannot say."""
    try:
        return rpc(url, "eth_getCode", to, hex(block)) not in ("0x", "")
    except RuntimeError:
        return None


def selector_fn(url):
    """A function from signature to method ID using web3_sha3, or None where the endpoint lacks it."""
    try:
        if rpc(url, "web3_sha3", "0x" + b"owner()".hex())[:10] != OWNER:
            return None
    except (RuntimeError, requests.HTTPError):
        return None

    @functools.lru_cache(maxsize=None)
    def selector(signature):
        return rpc(url, "web3_sha3", "0x" + signature.encode().hex())[:10]
    return selector


def search(read, lo, hi, samples):
    """(block, before, after) for each block b in (lo, hi] where read(b) differs from read(b - 1), in order.

    Found by halving each range whose ends differ, starting from lo, hi, and `samples` evenly spaced
    blocks between them. A value that changes and changes back inside one range is not seen.
    """
    points = sorted({lo, hi, *(lo + (hi - lo) * i // (samples + 1) for i in range(1, samples + 1))})
    values = [read(p) for p in points]
    found = []
    stack = list(zip(points, values, points[1:], values[1:]))[::-1]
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


def candidates(url, token, block, names, routine, subject):
    """Calls into the token in the block that were not reverted, other than routine token calls.

    Calls whose input contains `subject` (an address as 40 hex digits, or None) are marked and come first.
    Returns (calls, routine calls left out, how they were found). Without the debug API it falls back
    to the block's transactions sent directly to the token.
    """
    found = []
    try:
        traces = rpc(url, "debug_traceBlockByNumber", hex(block), {"tracer": "callTracer"})
        how = "trace"
    except (RuntimeError, requests.HTTPError):
        traces, how = None, "top_level_only"
    if traces is not None:
        hashes = None
        for i, item in enumerate(traces):
            tx_hash = item.get("txHash")
            if tx_hash is None:
                hashes = hashes or rpc(url, "eth_getBlockByNumber", hex(block), False)["transactions"]
                tx_hash = hashes[i]
            stack = [(item.get("result") or {}, 0)]
            while stack:
                frame, depth = stack.pop()
                if frame.get("error"):
                    continue  # reverted: the frame and its subcalls changed nothing
                if (frame.get("to") or "").lower() == token and frame.get("type") in ("CALL", "CALLCODE"):
                    found.append((tx_hash, depth, (frame.get("from") or "").lower(), (frame.get("input") or "0x").lower()))
                stack += [(child, depth + 1) for child in reversed(frame.get("calls") or [])]
    else:
        for tx in rpc(url, "eth_getBlockByNumber", hex(block), True)["transactions"]:
            if (tx.get("to") or "").lower() == token:
                found.append((tx["hash"], 0, tx["from"].lower(), (tx["input"] or "0x").lower()))
    kept = [{"tx_hash": h, "depth": d, "from": f, "method_id": data[:10], "method": names.get(data[:10]),
             "names_subject": bool(subject) and subject in data[10:], "input": data}
            for h, d, f, data in found if data[:10] not in routine]
    kept.sort(key=lambda c: not c["names_subject"])  # stable: block order within each group
    return kept, len(found) - len(kept), how


# ---------- report ----------

def values_to_follow(url, token, holders, owner_getters, holder_getters):
    """(field, holder, read) for each value of the token to follow."""
    out = [(sig, None, functools.partial(read_address, url, token, sel)) for sig, sel in owner_getters]
    out += [("eip1967_admin", None, functools.partial(read_slot, url, token, EIP1967_ADMIN)),
            ("eip1967_implementation", None, functools.partial(read_slot, url, token, EIP1967_IMPLEMENTATION)),
            ("paused()", None, functools.partial(read_bool, url, token, PAUSED))]
    for holder in holders:
        word = holder[2:].rjust(64, "0")
        out += [(sig, holder, functools.partial(read_bool, url, token, sel + word)) for sig, sel in holder_getters]
    return out


def subject_of(holder, after):
    """The address a change is about, as 40 hex digits: the holder for a flag, else a new address value."""
    target = holder or (after if isinstance(after, str) else None)
    return None if not target or target == ZERO else target[2:]


def change_kind(url, token, block, before, after):
    """value_changed, or why one side has no value: the contract was created or destroyed, or the getter
    appeared or disappeared (as a proxy upgrade can do)."""
    if before is not None and after is not None:
        return "value_changed"
    if before is None:
        return "contract_created" if has_code(url, token, block - 1) is False else "getter_added"
    return "contract_destroyed" if has_code(url, token, block) is False else "getter_removed"


def follow(url, chain, token, symbol, value, before_b, end_b, samples, names, routine):
    """The admin_state row and admin_state_change rows for one value, or None where the token lacks it."""
    field, holder, read = value
    v0, v1 = read(before_b), read(end_b)
    if v0 is None and v1 is None:
        return None  # the token has no such function
    if field.startswith("eip1967") and v0 == ZERO and v1 == ZERO:
        return None  # not an EIP-1967 proxy
    changes = []
    for block, before, after in search(read, before_b, end_b, samples):
        calls, routine_count, how = candidates(url, token, block, names, routine, subject_of(holder, after))
        hdr = header(url, block)
        changes.append({"record": "admin_state_change", "chain": chain, "token": token, "symbol": symbol,
                        "field": field, "holder": holder, "block_number": block, "block_hash": hdr["hash"],
                        "timestamp_utc": iso(num(hdr["timestamp"])), "before": before, "after": after,
                        "kind": change_kind(url, token, block, before, after),
                        "candidates": calls, "routine_calls": routine_count, "candidates_from": how,
                        "source": SOURCE})
    summary = {"record": "admin_state", "chain": chain, "token": token, "symbol": symbol, "field": field,
               "holder": holder, "block_start": before_b, "block_end": end_b, "value_start": v0, "value_end": v1,
               "changes": len(changes), "source": SOURCE}
    return summary, changes


def run(url, tokens, holders, start_iso, end_iso, owner_sigs, holder_sigs, extra_sigs, samples, workers,
        start_block=None, end_block=None):
    chain, before_b, end_b = window(url, start_iso, end_iso, start_block, end_block)
    print(f"# {chain} blocks {before_b + 1}..{end_b}: values read at blocks {before_b} and {end_b}", file=sys.stderr)

    selector = selector_fn(url)
    if selector is None:
        if owner_sigs or holder_sigs:
            sys.exit("--owner-getters and --holder-getters need web3_sha3 on the endpoint.")
        print("# warning: the endpoint has no web3_sha3, so getOwner() and frozen() are not read and calls are not named",
              file=sys.stderr)
    owner_getters = [("owner()", OWNER)]
    holder_getters = list(HOLDER_FLAGS)
    names = {sel: sig for sig, sel in owner_getters + holder_getters}
    routine = set(ROUTINE)
    if selector:
        owner_getters += [(s, selector(s)) for s in EXTRA_OWNER_GETTERS + owner_sigs]
        holder_getters += [(s, selector(s)) for s in EXTRA_HOLDER_GETTERS + holder_sigs]
        names.update({selector(s): s for s in KNOWN_SIGNATURES + extra_sigs})
        routine |= {selector(s) for s in ROUTINE_SIGNATURES}
    # A getter passed again on the command line is read once.
    owner_getters, holder_getters = list(dict(owner_getters).items()), list(dict(holder_getters).items())

    symbols = {t: decode_string(call(url, t, SYMBOL, end_b)) for t in tokens}
    work = [(t, v) for t in tokens for v in values_to_follow(url, t, holders, owner_getters, holder_getters)]
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(lambda w: follow(url, chain, w[0], symbols[w[0]], w[1], before_b, end_b,
                                                  samples, names, routine), work))

    for (token, (field, holder, _)), result in zip(work, results):
        label = f"{symbols[token] or token} {field}" + (f" {holder}" if holder else "")
        if result is None:
            print(f"# {label}: not present", file=sys.stderr)
            continue
        summary, changes = result
        print(json.dumps(summary), flush=True)
        for row in changes:
            print(json.dumps(row), flush=True)
        print(f"# {label}: {summary['value_start']} -> {summary['value_end']}, {summary['changes']} changes",
              file=sys.stderr)
        for row in changes:
            first = row["candidates"][0] if row["candidates"] else None
            call_name = (first["method"] or first["method_id"]) if first else "no candidate call"
            print(f"#   block {row['block_number']} {row['kind']}: {row['before']} -> {row['after']}, {call_name}"
                  + (" (names the subject)" if first and first["names_subject"] else ""), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tokens", required=True, help="token contracts, comma-separated")
    parser.add_argument("--holders", default="", help="addresses whose blacklist and freeze flags to follow, comma-separated")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest finalized block")
    parser.add_argument("--start-block", type=int, help="first block of the window, in place of --start")
    parser.add_argument("--end-block", type=int, help="last block of the window, in place of --end")
    parser.add_argument("--owner-getters", default="", help='extra owner functions with no arguments, semicolon-separated')
    parser.add_argument("--holder-getters", default="", help='extra flag functions taking one address, semicolon-separated')
    parser.add_argument("--signatures", default="", help="extra function signatures to name calls with, semicolon-separated")
    parser.add_argument("--samples", type=int, default=0, help="evenly spaced extra reads per value")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    run(endpoint(), [addr(t) for t in split(args.tokens, ",")], [addr(h) for h in split(args.holders, ",")],
        args.start, args.end, split(args.owner_getters, ";"), split(args.holder_getters, ";"),
        split(args.signatures, ";"), args.samples, args.workers, args.start_block, args.end_block)


if __name__ == "__main__":
    main()
