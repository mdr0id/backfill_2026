#!/usr/bin/env python3
"""
TRON wallet and token report over Quicknode RPC, without a full-chain scan.

TRON nodes keep no per-account transaction list, so the wallet report finds activity the way the BNB Smart Chain
report does, with two TRON node features in place of the nonce:

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the latest
solidified block):
  - every TRC-20 transfer to or from the wallet, from eth_getLogs topic filters on the endpoint's JSON-RPC
  - every block where the wallet's TRX balance changed, by binary-searching /wallet/getaccountbalance (the
    balance at a past block). Every block with one of the wallet's TRC-20 transfers is added, since the
    wallet may have paid its fee there
  - in each of those blocks, every TRX balance change of the wallet, from /wallet/getblockbalance, which lists
    each transaction's balance operations, fees included, so internal TRX transfers from contracts count
  - admin events about the wallet: USDT-style AddedBlackList, RemovedBlackList, and DestroyedBlackFunds,
    USDC-style Blacklisted and UnBlacklisted, and ownership moving to or from it; pauses of the tokens checked;
    and account permission updates the wallet sent, which change who controls the account
  - the wallet's USDT and --watch-tokens blacklist flag and each token's paused flag, searched over the window
    where the endpoint serves eth_call at past blocks, so a blacklisting with no known event still shows
  JSON Lines rows:
    transfer  one row per TRX movement (net of the fee, one per transaction, kind transfer, contract_call,
              stake, unstake, unstake_withdraw, or reward_withdraw by contract type) and one per TRC-20 transfer
              (kind transfer, mint, or burn), with the counterparty
    fee       one row per transaction the wallet sent: the TRX burnt for energy and bandwidth, with the
              receipt's energy and bandwidth usage
    admin     one row per admin event or permission update, and per flag change found from state with no
              known event in its block (discovered_by state_change)
    status    at the window's last block (or the latest, where past reads are not served): per token checked,
              the wallet's balance, whether it is blacklisted, whether the token is paused, and its owner();
              and the wallet's TRX balance, stake, votes, unclaimed rewards, and permissions

Token supply report (--supply-tokens), for each TRC-20 contract:
  - every mint and burn: Transfer from or to the zero address, and USDT Issue, Redeem, and DestroyedBlackFunds,
    which change the supply with no Transfer event
  - every admin event of the contract
  JSON Lines rows: supply, admin, and status (totalSupply, owner(), paused at the window's last block)

The balance search finds a block only where the TRX balance at the two ends of a searched range differs. Two
movements that cancel out exactly inside one range are not seen; --samples adds evenly spaced reads to narrow
the ranges. The reconciliation on stderr (balance change over the window against the rows found) shows whether
anything is missing.

TRC-10 tokens move without logs and often without a TRX fee, so this report does not list TRC-10 transfers; the
status row shows the wallet's TRC-10 balances now.

The window is a time range (--start, --end) or a block range (--start-block, --end-block). A block range covers
exactly the blocks a Quicknode Stream delivers for the same numbers.

Usage
  export QN_TRON_URL=https://<name>.tron-mainnet.quiknode.pro/<token>/
  python tron-report.py --address T... [--start ISO] [--end ISO] [--watch-tokens T...,T...] [--samples N]
  python tron-report.py --supply-tokens T...,T... [--start ISO] [--end ISO]
  either run with --start-block N --end-block M in place of --start and --end
  Every address given must be a base58check TRON address (T...); anything else stops the run before any request.

Needs an endpoint with full history: /wallet/getaccountbalance and /wallet/getblockbalance read past blocks.
"""
import argparse
import functools
import hashlib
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
SOURCE = "Quicknode TRON HTTP API"
CHAIN = "tron"
NATIVE = "TRX"
USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"  # Tether USD (TRC-20) on mainnet, checked for every wallet
ZERO_HEX = "0x" + "0" * 40
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ISSUE = "0xcb8241adb0c3fdb35b70c24ce35c5eb0c17af7431c99f827d44a445ca624176a"       # USDT Issue(uint amount): minted to the owner
REDEEM = "0x702d5967f45f6513a38ffc42d6ba9bf230bd40e8f53b16363c7eb4fd2deb9a44"      # USDT Redeem(uint amount): burnt from the owner
DESTROYED = "0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6"   # USDT DestroyedBlackFunds(address _blackListedUser, uint _balance); TRON USDT indexes the user
OWNERSHIP = "0x8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0"   # OwnershipTransferred(address previousOwner, address newOwner)
PAUSED = "0x62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258"      # OpenZeppelin Paused(address account)
UNPAUSED = "0x5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa"    # OpenZeppelin Unpaused(address account)
PAUSE = "0x6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625"       # Pause() (USDC, USDT style)
UNPAUSE = "0x7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33"     # Unpause()
BLACKLISTED = "0xffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855"        # USDC-style Blacklisted(address indexed _account)
UNBLACKLISTED = "0x117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e"      # USDC-style UnBlacklisted(address indexed _account)
ADDED_BLACKLIST = "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc"    # USDT-style AddedBlackList(address _user), indexed on some deployments
REMOVED_BLACKLIST = "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c"  # USDT-style RemovedBlackList(address _user), indexed on some deployments
ADMIN_EVENTS = {OWNERSHIP: ("OwnershipTransferred", "ownership_transferred"),
                PAUSED: ("Paused", "paused"), UNPAUSED: ("Unpaused", "unpaused"),
                PAUSE: ("Pause", "paused"), UNPAUSE: ("Unpause", "unpaused"),
                BLACKLISTED: ("Blacklisted", "blacklisted"), UNBLACKLISTED: ("UnBlacklisted", "unblacklisted"),
                ADDED_BLACKLIST: ("AddedBlackList", "blacklisted"),
                REMOVED_BLACKLIST: ("RemovedBlackList", "unblacklisted"),
                DESTROYED: ("DestroyedBlackFunds", "blacklisted_funds_destroyed")}
PAUSE_EVENTS = [PAUSED, UNPAUSED, PAUSE, UNPAUSE]
# View functions, as selectors.
BALANCE_OF, TOTAL_SUPPLY, DECIMALS, SYMBOL = "0x70a08231", "0x18160ddd", "0x313ce567", "0x95d89b41"
OWNER, PAUSED_FLAG, IS_BLACKLISTED = "0x8da5cb5b", "0x5c975abb", "0xe47d6060"  # owner(), paused(), isBlackListed(address)
# TRX movements by contract type; anything else keeps its type, lowercased.
KINDS = {"TransferContract": "transfer", "TriggerSmartContract": "contract_call",
         "FreezeBalanceContract": "stake", "FreezeBalanceV2Contract": "stake",
         "UnfreezeBalanceContract": "unstake", "UnfreezeBalanceV2Contract": "unstake",
         "WithdrawExpireUnfreezeContract": "unstake_withdraw", "WithdrawBalanceContract": "reward_withdraw",
         "CancelAllUnfreezeV2Contract": "unstake_cancel"}
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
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

class RpcError(Exception):
    pass


def tron_url():
    url = os.environ.get("QN_TRON_URL", "").strip().removeprefix("curl ").strip().strip("'\"").rstrip("/")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_TRON_URL to your Quicknode TRON endpoint URL (starting with https://).")
    return url.removesuffix("/jsonrpc")


def post(url, body, retries=6):
    for attempt in range(retries):
        resp = safely(SESSION.post, url, json=body, timeout=120)
        if resp.status_code != 429 and resp.status_code < 500:
            raise_for_status(resp)
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise_for_status(resp)


def api(url, path, body):
    """A TRON HTTP API call. The node answers errors with HTTP 200 and an Error field."""
    out = post(f"{url}/{path}", body)
    if isinstance(out, dict) and "Error" in out:
        raise RpcError(f"{path}: {out['Error']}")
    return out


def rpc(url, method, *params):
    out = post(f"{url}/jsonrpc", {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)})
    if "error" in out:
        raise RpcError(f"{method}: {out['error'].get('code')} {out['error'].get('message')}")
    return out["result"]


def b58decode(text):
    num = 0
    for char in text:
        num = num * 58 + B58.index(char)
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    return b"\0" * (len(text) - len(text.lstrip("1"))) + raw


def b58encode(raw):
    num, out = int.from_bytes(raw, "big"), ""
    while num:
        num, rem = divmod(num, 58)
        out = B58[rem] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def checksum(payload):
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]


def address_bytes(addr):
    """The 21 bytes (0x41 and 20) of a base58check TRON address, or None where it is not one."""
    try:
        raw = b58decode(addr)
    except ValueError:
        return None
    if len(raw) != 25 or raw[0] != 0x41 or checksum(raw[:21]) != raw[21:]:
        return None
    return raw[:21]


def to_evm(addr):
    """A TRON address as the 0x-prefixed 20-byte hex the JSON-RPC uses."""
    return "0x" + address_bytes(addr)[1:].hex()


def from_evm(hex_addr):
    payload = b"\x41" + bytes.fromhex(hex_addr[-40:])
    return b58encode(payload + checksum(payload))


def topic(addr):
    return "0x" + to_evm(addr)[2:].rjust(64, "0")


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def trx(sun):
    return scaled(sun, 6)


def num(value):
    return int(value, 16) if value and value != "0x" else 0


def log_words(data):
    return [int(data[2 + 64 * i:66 + 64 * i], 16) for i in range((len(data) - 2) // 64)]


def decode_string(data):
    """An ABI string return value, or a bytes32 one."""
    raw = bytes.fromhex(data[2:]) if data and len(data) > 2 else b""
    if len(raw) >= 64 and int.from_bytes(raw[:32], "big") == 32:
        raw = raw[64:64 + int.from_bytes(raw[32:64], "big")]
    return raw.rstrip(b"\0").decode("utf-8", "replace") or None


# ---------- chain reads ----------

@functools.lru_cache(maxsize=None)
def header(url, n):
    """(block id, unix time) of block n."""
    blk = api(url, "wallet/getblock", {"id_or_num": str(n), "detail": False})
    return blk["blockID"], blk["block_header"]["raw_data"]["timestamp"] // 1000


def head_block(url):
    blk = api(url, "walletsolidity/getnowblock", {})
    return blk["block_header"]["raw_data"]["number"]


def block_at(url, unix_ts, top):
    """First block with a timestamp at or after unix_ts (binary search on block timestamps)."""
    lo, hi = 1, top
    while lo < hi:
        mid = (lo + hi) // 2
        if header(url, mid)[1] < unix_ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


@functools.lru_cache(maxsize=None)
def trx_balance(url, wallet, n):
    """The wallet's TRX balance in sun at the end of block n (0 before the account existed)."""
    try:
        out = api(url, "wallet/getaccountbalance", {"account_identifier": {"address": wallet},
                                                    "block_identifier": {"hash": header(url, n)[0], "number": n},
                                                    "visible": True})
    except RpcError as e:
        if "not exist" in str(e).lower():
            return 0
        raise
    return int(out.get("balance", 0))


@functools.lru_cache(maxsize=None)
def block_balance(url, n):
    """Every TRX balance operation in block n, by transaction."""
    out = api(url, "wallet/getblockbalance", {"hash": header(url, n)[0], "number": n, "visible": True})
    return out.get("transaction_balance_trace") or []


@functools.lru_cache(maxsize=None)
def tx_body(url, txid):
    return api(url, "wallet/gettransactionbyid", {"value": txid, "visible": True})


@functools.lru_cache(maxsize=None)
def tx_info(url, txid):
    return api(url, "wallet/gettransactioninfobyid", {"value": txid})


def contract_of(url, txid):
    """(contract type, owner address, parameter value) of a transaction's contract."""
    raw = tx_body(url, txid).get("raw_data", {})
    contract = (raw.get("contract") or [{}])[0]
    value = contract.get("parameter", {}).get("value", {})
    return contract.get("type"), value.get("owner_address"), value


def get_logs(url, lo, hi, **criteria):
    """Logs matching criteria in blocks [lo, hi], halving the range when the endpoint refuses it."""
    try:
        return rpc(url, "eth_getLogs", {"fromBlock": hex(lo), "toBlock": hex(hi), **criteria})
    except (RpcError, requests.HTTPError):
        if lo == hi:
            raise
        mid = (lo + hi) // 2
        return get_logs(url, lo, mid, **criteria) + get_logs(url, mid + 1, hi, **criteria)


def logs_matching(pool, url, filters, start_b, end_b, chunk):
    """Every log matching any of the filters in blocks [start_b, end_b], once each."""
    jobs = [(lo, min(lo + chunk - 1, end_b), f) for lo in range(start_b, end_b + 1, chunk) for f in filters]
    logs = {}
    for page in pool.map(lambda job: get_logs(url, job[0], job[1], **job[2]), jobs):
        for log in page:
            if not log.get("removed"):
                logs[(log["transactionHash"], num(log["logIndex"]))] = log
    return sorted(logs.values(), key=lambda log: (num(log["blockNumber"]), num(log["logIndex"])))


def call(url, token, data, block):
    """A view call at a block number, or at "latest"; None where it reverts or returns nothing."""
    try:
        out = rpc(url, "eth_call", {"to": to_evm(token), "data": data}, block if block == "latest" else hex(block))
    except (RpcError, requests.HTTPError):
        return None
    return out if out and out != "0x" else None


def call_uint(url, token, data, block):
    out = call(url, token, data, block)
    return num(out[:66]) if out and len(out) >= 66 else None


@functools.lru_cache(maxsize=None)
def past_calls(url, block):
    """Whether the endpoint serves eth_call at a past block, not only at the latest."""
    return call_uint(url, USDT, TOTAL_SUPPLY, block) is not None


@functools.lru_cache(maxsize=None)
def token_info(url, token):
    return decode_string(call(url, token, SYMBOL, "latest")), call_uint(url, token, DECIMALS, "latest")


def balance_of(url, token, wallet, block):
    return call_uint(url, token, BALANCE_OF + to_evm(wallet)[2:].rjust(64, "0"), block)


def blacklisted(url, token, wallet, block):
    value = call_uint(url, token, IS_BLACKLISTED + to_evm(wallet)[2:].rjust(64, "0"), block)
    return None if value is None else bool(value)


def paused(url, token, block):
    value = call_uint(url, token, PAUSED_FLAG, block)
    return None if value is None else bool(value)


def owner_of(url, token, block):
    value = call_uint(url, token, OWNER, block)
    return None if value is None else from_evm(format(value, "040x"))


def value_changes(read, lo, hi, samples=0):
    """(block, before, after) for each block b in (lo, hi] where read(b) differs from read(b - 1), in order.

    Found by halving each range whose ends differ, starting from lo, hi, and `samples` evenly spaced blocks
    between them, so a value that changes and changes back inside one range is not seen.
    """
    points = sorted({lo, hi, *(lo + (hi - lo) * i // (samples + 1) for i in range(1, samples + 1))})
    values = [read(p) for p in points]
    found, stack = [], list(zip(points, values, points[1:], values[1:]))[::-1]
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

def log_base(url, log, how):
    n = num(log["blockNumber"])
    return {"chain": CHAIN, "tx_hash": log["transactionHash"].removeprefix("0x"), "block_number": n,
            "block_hash": header(url, n)[0], "timestamp_utc": iso(header(url, n)[1]),
            "log_index": num(log["logIndex"]), "discovered_by": how, "source": SOURCE}


def admin_event(log):
    """(event, action, subject, previous) for an admin log, or Nones."""
    t = log["topics"]
    if not t or t[0] not in ADMIN_EVENTS:
        return None, None, None, None
    event, action = ADMIN_EVENTS[t[0]]
    addresses = [from_evm(x) for x in t[1:]] + [from_evm(format(w, "064x")) for w in log_words(log["data"])]
    if action in ("paused", "unpaused"):
        return event, action, None, None
    if action == "ownership_transferred":
        return event, action, addresses[1] if len(addresses) > 1 else None, addresses[0] if addresses else None
    return event, action, addresses[0] if addresses else None, None


def admin_row(url, log, how):
    event, action, subject, previous = admin_event(log)
    token = from_evm(log["address"])
    return {"record": "admin", **log_base(url, log, how), "contract": token, "symbol": token_info(url, token)[0],
            "event": event, "action": action, "subject": subject, "previous": previous,
            "tx_from": contract_of(url, log["transactionHash"].removeprefix("0x"))[1]}


def token_moves(log):
    """(event, from, to, amount) for a TRC-20 movement log; USDT Issue and Redeem name no holder."""
    t, words = log["topics"], log_words(log["data"])
    if t[0] == TRANSFER and len(t) == 3 and words:
        return "Transfer", from_evm(t[1]), from_evm(t[2]), words[0]
    if t[0] in (ISSUE, REDEEM) and len(t) == 1 and words:
        zero = from_evm(ZERO_HEX)
        return ("Issue", zero, None, words[0]) if t[0] == ISSUE else ("Redeem", None, zero, words[0])
    if t[0] == DESTROYED:
        # TRON USDT indexes the blacklisted holder, so the data holds only the amount; Ethereum USDT puts both in the data.
        if len(t) == 2 and words:
            return "DestroyedBlackFunds", from_evm(t[1]), from_evm(ZERO_HEX), words[0]
        if len(t) == 1 and len(words) >= 2:
            return "DestroyedBlackFunds", from_evm(format(words[0], "064x")), from_evm(ZERO_HEX), words[1]
    return None, None, None, None


def move_kind(frm, to):
    zero = from_evm(ZERO_HEX)
    return "burn" if to == zero else "mint" if frm == zero else "transfer"


def fee_row(url, txid, base):
    info = tx_info(url, txid)
    receipt = info.get("receipt", {})
    fee = int(info.get("fee", 0))
    return {"record": "fee", **base, "payer": contract_of(url, txid)[1], "fee_sun": str(fee), "fee": trx(fee),
            "fee_symbol": NATIVE,
            "fee_detail": {"energy_fee_sun": receipt.get("energy_fee", 0), "net_fee_sun": receipt.get("net_fee", 0),
                           "energy_usage_total": receipt.get("energy_usage_total", 0),
                           "energy_usage": receipt.get("energy_usage", 0),
                           "origin_energy_usage": receipt.get("origin_energy_usage", 0),
                           "net_usage": receipt.get("net_usage", 0), "burnt_sun": str(fee),
                           "result": receipt.get("result")}}


def tx_base(url, txid, n, how):
    kind, owner, _ = contract_of(url, txid)
    ret = (tx_body(url, txid).get("ret") or [{}])[0].get("contractRet")
    return {"chain": CHAIN, "tx_hash": txid, "block_number": n, "block_hash": header(url, n)[0],
            "timestamp_utc": iso(header(url, n)[1]), "success": ret in (None, "SUCCESS"), "sender": owner,
            "contract_type": kind, "discovered_by": how, "source": SOURCE}


# ---------- reports ----------

def window(url, start_iso, end_iso, start_block, end_block):
    head = head_block(url)
    start_b = start_block if start_block is not None else block_at(url, to_unix(start_iso), head)
    if end_block is not None:
        end_b = end_block
    else:
        end_b = block_at(url, to_unix(end_iso), head) - 1 if end_iso else head
    if start_b > end_b:
        sys.exit(f"No blocks between block {start_b} and block {end_b}.")
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: tron, blocks {start_b}..{end_b}, "
          f"first block hash {header(url, start_b)[0]}, last block hash {header(url, end_b)[0]}", file=sys.stderr)
    if end_b > head:
        print(f"# warning: the window runs past the solidified block {head}", file=sys.stderr)
    return start_b, end_b, head


def report(url, wallet, start_b, end_b, head, watch, samples, workers, chunk):
    w = topic(wallet)
    # Token balances and flags at past blocks need eth_call at a block number; some endpoints answer only "latest".
    historical = past_calls(url, start_b - 1)
    state_block = end_b if historical else "latest"
    with ThreadPoolExecutor(workers) as pool:
        token_logs = logs_matching(pool, url, [{"topics": [TRANSFER, w]}, {"topics": [TRANSFER, None, w]}],
                                   start_b, end_b, chunk)
        tokens = sorted({from_evm(log["address"]) for log in token_logs} | {USDT} | set(watch))
        evm_tokens = [to_evm(t) for t in tokens]
        admin_logs = logs_matching(pool, url, [
            {"topics": [[BLACKLISTED, UNBLACKLISTED], w]},                                   # USDC style, holder indexed
            {"topics": [OWNERSHIP, w]}, {"topics": [OWNERSHIP, None, w]},                     # ownership from or to the wallet
            {"address": evm_tokens, "topics": [[ADDED_BLACKLIST, REMOVED_BLACKLIST, DESTROYED]]},  # USDT style, holder in data or a topic
            {"address": evm_tokens, "topics": [PAUSE_EVENTS]},
        ], start_b, end_b, chunk)
        admin_logs = [log for log in admin_logs if admin_event(log)[1] in ("paused", "unpaused")
                      or wallet in admin_event(log)[2:]]
        destroyed = [log for log in admin_logs if log["topics"][0] == DESTROYED]

        # Blocks where the TRX balance changed, plus every block with one of the wallet's token transfers.
        changed = value_changes(lambda b: trx_balance(url, wallet, b), start_b - 1, end_b, samples)
        blocks = sorted({b for b, _, _ in changed} | {num(log["blockNumber"]) for log in token_logs + destroyed})
        traces = dict(zip(blocks, pool.map(lambda b: block_balance(url, b), blocks)))
        txids = {log["transactionHash"].removeprefix("0x") for log in token_logs + admin_logs}
        txids |= {t["transaction_identifier"] for b in blocks for t in traces[b]
                  if any(op.get("address") == wallet for op in t.get("operation", []))}
        list(pool.map(lambda t: (tx_body(url, t), tx_info(url, t)), txids))

        # Blacklist and pause flags from state, where the endpoint reads past blocks.
        checks = []
        if historical:
            for token in tokens:
                if blacklisted(url, token, wallet, end_b) is not None:
                    checks.append((token, "isBlackListed(address)", "holder",
                                   functools.partial(blacklisted, url, token, wallet)))
                if paused(url, token, end_b) is not None:
                    checks.append((token, "paused()", "paused", functools.partial(paused, url, token)))
        state = list(pool.map(lambda c: value_changes(c[3], start_b - 1, end_b), checks))

    rows = []  # (block, order, row)
    explained = defaultdict(int)
    fee_paid = set()
    for b in blocks:
        for t in traces[b]:
            ops = [op for op in t.get("operation", []) if op.get("address") == wallet]
            if not ops:
                continue
            txid = t["transaction_identifier"]
            base = tx_base(url, txid, b, "balance_change")
            kind, owner, value = contract_of(url, txid)
            net = sum(int(op["amount"]) for op in ops)
            fee = int(tx_info(url, txid).get("fee", 0)) if owner == wallet else 0
            moved = net + fee
            if owner == wallet:
                rows.append((b, txid, fee_row(url, txid, base)))
                fee_paid.add(txid)
                explained[NATIVE] -= fee
            if moved:
                others = sorted({op["address"] for op in t.get("operation", [])
                                 if op.get("address") != wallet and (int(op["amount"]) > 0) == (moved < 0)})
                rows.append((b, txid, {"record": "transfer", **base, "direction": "in" if moved > 0 else "out",
                                       "kind": KINDS.get(kind, (kind or "unknown").lower()), "asset": "native",
                                       "standard": "native", "symbol": NATIVE, "amount_base_units": str(abs(moved)),
                                       "amount": trx(abs(moved)),
                                       "counterparty": others[0] if len(others) == 1 else (others or None),
                                       "event": None, "log_index": None}))
                explained[NATIVE] += moved
            if kind == "AccountPermissionUpdateContract" and owner == wallet:
                rows.append((b, txid, {"record": "admin", **base, "contract": None, "symbol": None,
                                       "event": None, "action": "permissions_updated", "subject": wallet,
                                       "previous": None, "owner_permission": value.get("owner"),
                                       "active_permissions": value.get("actives"), "tx_from": owner}))

    for log in token_logs + destroyed:
        event, frm, to, amount = token_moves(log)
        if event is None:
            continue
        token = from_evm(log["address"])
        symbol, decimals = token_info(url, token)
        base = log_base(url, log, "token_log")
        for direction, me, other in (("out", frm, to), ("in", to, frm)):
            if me == wallet:
                rows.append((base["block_number"], base["tx_hash"], {
                    "record": "transfer", **base, "direction": direction, "kind": move_kind(frm, to),
                    "asset": token, "standard": "trc20", "symbol": symbol, "amount_base_units": str(amount),
                    "amount": scaled(amount, decimals), "counterparty": other, "event": event}))
                explained[token] += amount if direction == "in" else -amount
        txid = base["tx_hash"]
        if txid not in fee_paid and contract_of(url, txid)[1] == wallet:
            rows.append((base["block_number"], txid, fee_row(url, txid, tx_base(url, txid, base["block_number"], "token_log"))))
            fee_paid.add(txid)
    logged = set()
    for log in admin_logs:
        row = admin_row(url, log, "log")
        rows.append((row["block_number"], row["tx_hash"], row))
        logged.add((row["block_number"], row["contract"], row["action"]))
    for (token, view, kind, _), changes in zip(checks, state):
        for b, before, after in changes:
            if before is None and not after:
                continue
            action = ("blacklisted" if after else "unblacklisted") if kind == "holder" else ("paused" if after else "unpaused")
            if (b, token, action) in logged:
                continue
            rows.append((b, "", {"record": "admin", "chain": CHAIN, "tx_hash": None, "block_number": b,
                                 "block_hash": header(url, b)[0], "timestamp_utc": iso(header(url, b)[1]),
                                 "contract": token, "symbol": token_info(url, token)[0], "event": None,
                                 "action": action, "subject": wallet if kind == "holder" else None, "previous": None,
                                 "view": view, "before": before, "after": after, "discovered_by": "state_change",
                                 "source": SOURCE}))
    rows.sort(key=lambda r: (r[0], r[1]))
    for _, _, row in rows:
        print(json.dumps(row), flush=True)

    # Status at the window's end (or now, where past reads are not served).
    account = api(url, "wallet/getaccount", {"address": wallet, "visible": True})
    end_trx = trx_balance(url, wallet, end_b)
    print(json.dumps({"record": "status", "chain": CHAIN, "block_number": end_b, "asset": "native", "symbol": NATIVE,
                      "holder": wallet, "balance_base_units": str(end_trx), "balance": trx(end_trx),
                      "now": {"balance": account.get("balance", 0), "frozen_v2": account.get("frozenV2"),
                              "unfrozen_v2": account.get("unfrozenV2"), "votes": account.get("votes"),
                              "unclaimed_reward": account.get("allowance", 0),
                              "owner_permission": account.get("owner_permission"),
                              "active_permission": account.get("active_permission"),
                              "trc10_balances": account.get("assetV2")},
                      "source": SOURCE}), flush=True)
    for token in tokens:
        symbol, decimals = token_info(url, token)
        bal = balance_of(url, token, wallet, state_block)
        print(json.dumps({"record": "status", "chain": CHAIN, "block_number": end_b if historical else None,
                          "status_block": state_block, "asset": token, "symbol": symbol, "decimals": decimals,
                          "holder": wallet, "balance_base_units": None if bal is None else str(bal),
                          "holder_blacklisted": blacklisted(url, token, wallet, state_block),
                          "paused": paused(url, token, state_block), "owner": owner_of(url, token, state_block),
                          "source": SOURCE}), flush=True)

    # Reconciliation.
    sent = sum(1 for _, _, row in rows if row["record"] == "fee")
    print(f"# tron blocks {start_b}..{end_b}: {len(changed)} blocks with a TRX balance change, {len(token_logs)} "
          f"token logs, {len(blocks)} blocks read with getblockbalance, {sent} transactions sent", file=sys.stderr)
    actual = end_trx - trx_balance(url, wallet, start_b - 1)
    status = "OK" if actual == explained[NATIVE] else f"MISMATCH by {actual - explained[NATIVE]}"
    print(f"# TRX: balance change {actual}, explained {explained[NATIVE]} -> {status}", file=sys.stderr)
    for token in tokens:
        name = token_info(url, token)[0] or token
        if not historical:
            print(f"# {name}: not reconciled: the endpoint serves eth_call only at the latest block", file=sys.stderr)
            continue
        after, before = balance_of(url, token, wallet, end_b), balance_of(url, token, wallet, start_b - 1)
        actual = None if None in (after, before) else after - before
        status = ("balance unreadable" if actual is None else "OK" if actual == explained[token]
                  else f"MISMATCH by {actual - explained[token]}")
        print(f"# {name} ({token}): balance change {actual}, explained {explained[token]} -> {status}", file=sys.stderr)
    for (token, view, kind, read), changes in zip(checks, state):
        print(f"# state {token_info(url, token)[0] or token} {view}: {read(start_b - 1)} -> {read(end_b)}, "
              f"{len(changes)} changes", file=sys.stderr)
    if not historical:
        print("# warning: the endpoint serves eth_call only at the latest block, so blacklist and pause flags were "
              "not searched over the window and token status rows are as of now", file=sys.stderr)
    counts = Counter(row["action"] for _, _, row in rows if row["record"] == "admin")
    if counts:
        print("# admin: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())), file=sys.stderr)


def supply_report(url, tokens, start_b, end_b, head, workers, chunk):
    historical = past_calls(url, start_b - 1)
    state_block = end_b if historical else "latest"
    zero = "0x" + "0" * 64
    for token in tokens:
        symbol, decimals = token_info(url, token)
        with ThreadPoolExecutor(workers) as pool:
            logs = logs_matching(pool, url, [
                {"address": to_evm(token), "topics": [TRANSFER, zero]},           # minted
                {"address": to_evm(token), "topics": [TRANSFER, None, zero]},     # burnt
                {"address": to_evm(token), "topics": [[ISSUE, REDEEM, DESTROYED]]},
                {"address": to_evm(token), "topics": [[t for t in ADMIN_EVENTS if t != DESTROYED]]},
            ], start_b, end_b, chunk)
        totals = Counter()
        supply_counts, admin_counts = Counter(), Counter()
        for log in logs:
            event, frm, to, amount = token_moves(log)
            if event:
                kind = move_kind(frm, to)
                totals[kind] += amount
                supply_counts[event] += 1
                print(json.dumps({"record": "supply", **log_base(url, log, "token_log"), "kind": kind, "asset": token,
                                  "standard": "trc20", "symbol": symbol, "amount_base_units": str(amount),
                                  "amount": scaled(amount, decimals),
                                  "account": to if kind == "mint" else frm, "event": event}), flush=True)
            if log["topics"][0] in ADMIN_EVENTS:
                row = admin_row(url, log, "log")
                admin_counts[row["event"]] += 1
                print(json.dumps(row), flush=True)
        supply_end = call_uint(url, token, TOTAL_SUPPLY, state_block)
        print(json.dumps({"record": "status", "chain": CHAIN, "status_block": state_block, "asset": token,
                          "symbol": symbol, "decimals": decimals, "total_supply": None if supply_end is None else str(supply_end),
                          "paused": paused(url, token, state_block), "owner": owner_of(url, token, state_block),
                          "source": SOURCE}), flush=True)
        net = totals["mint"] - totals["burn"]
        name = symbol or token
        print(f"# supply {name}: minted {scaled(totals['mint'], decimals)}, burnt {scaled(totals['burn'], decimals)}; "
              + (", ".join(f"{e} {c}" for e, c in sorted(supply_counts.items())) or "no mints or burns"),
              file=sys.stderr)
        print(f"# supply {name} admin: "
              + (", ".join(f"{e} {c}" for e, c in sorted(admin_counts.items())) or "no admin events"), file=sys.stderr)
        if historical:
            before = call_uint(url, token, TOTAL_SUPPLY, start_b - 1)
            actual = None if None in (supply_end, before) else supply_end - before
            status = ("totalSupply unreadable" if actual is None else "OK" if actual == net
                      else f"MISMATCH by {actual - net}")
            print(f"# supply {name} ({token}): totalSupply change {actual}, minted minus burnt {net} -> {status}",
                  file=sys.stderr)
        else:
            print(f"# supply {name}: not reconciled: the endpoint serves eth_call only at the latest block",
                  file=sys.stderr)


def addresses(parser, option, value):
    """The addresses in a comma-separated option. Anything that is not a base58check TRON address stops the run."""
    out = [a.strip() for a in (value or "").split(",") if a.strip()]
    for a in out:
        if address_bytes(a) is None:
            parser.error(f"{option}: {a!r} is not a TRON address (base58check, starting with T)")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--supply-tokens", default="", help="TRC-20 contracts whose mints, burns, and admin events to report, comma-separated")
    parser.add_argument("--watch-tokens", default="",
                        help="TRC-20 contracts whose blacklist and pause flags to check for the wallet as well as USDT "
                             "and the tokens it moved, comma-separated")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest solidified block")
    parser.add_argument("--start-block", type=int, help="first block of the window, in place of --start")
    parser.add_argument("--end-block", type=int, help="last block of the window, in place of --end")
    parser.add_argument("--samples", type=int, default=0,
                        help="extra evenly spaced balance reads, to catch TRX movements that cancel out")
    parser.add_argument("--log-chunk", type=int, default=5000, help="blocks per eth_getLogs request")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    wallets = addresses(parser, "--address", args.address)
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    tokens = addresses(parser, "--supply-tokens", args.supply_tokens)
    watch = addresses(parser, "--watch-tokens", args.watch_tokens)
    if not wallets and not tokens:
        parser.error("give --address, --supply-tokens, or both")

    url = tron_url()
    start_b, end_b, head = window(url, args.start, args.end, args.start_block, args.end_block)
    if wallets:
        report(url, wallets[0], start_b, end_b, head, watch, args.samples, args.workers, args.log_chunk)
    if tokens:
        supply_report(url, tokens, start_b, end_b, head, args.workers, args.log_chunk)


if __name__ == "__main__":
    main()
