#!/usr/bin/env python3
"""
Cosmos Hub wallet report over Quicknode RPC (CometBFT JSON-RPC and Cosmos REST), without a full-chain scan.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the latest block):
  - every transaction in which coins left or reached the wallet, or the wallet signed a message, from tx_search
    on the coin_spent.spender, coin_received.receiver, and message.sender events, and every transaction that
    granted the wallet authz permissions (EventGrant.grantee)
  - every block in which coins reached or left the wallet outside a transaction, from block_search on the same
    coin events: unbonding completing at the end of the unbonding period, governance deposits refunded or burnt
  JSON Lines rows:
    transfer     one row per coin movement in or out of the wallet (one per denom), from the coin_spent and
                 coin_received events, with the counterparty and the message that moved it. kind is transfer,
                 delegate, undelegate, redelegate, reward, commission, ibc_transfer, ibc_receive, ibc_refund,
                 gov_deposit, unbonding_completed, or the message type
    fee          one row per transaction the wallet paid for or moved coins in: the fee, its payer (fee grants
                 let someone else pay), and the gas wanted and used. Where the chain names neither in the tx event
                 (the Cosmos Hub's feemarket module), the fee is the payer's coin_spent outside any message, and
                 fee_detail splits it into the base fee and the tip
    admin        one row per authz grant or revoke, fee grant or revoke, or withdraw address change involving
                 the wallet; these hand control of the wallet's coins or rewards to another address
    unexplained  a block where the wallet's balance of a denom changed that no row accounts for, found only when
                 a denom does not reconcile, by binary-searching the balance over the window
    status       at the window's last block: balances, delegations, unbonding delegations, unclaimed rewards,
                 withdraw address, and authz and fee grants by and to the wallet

Supply report (--supply-denoms): each denom's total supply at the block before the window and at its last block.
The Cosmos Hub mints ATOM every block in its x/mint module, in block events rather than transactions, so mints
are not itemized over RPC; burns of ATOM happen only through governance deposits and slashing.

The Cosmos Hub has no issuer freeze or blacklist: x/bank blocks sends only to module accounts, and its tokens have
no admin. What can take control of a wallet's coins is an authz grant, a fee grant, or a withdraw address, so
those are the admin rows.

Reconciliation. Stderr prints, per denom, the wallet's balance change over the window (balances read at past
heights with the x-cosmos-block-height header) against the rows found. Where a denom does not match, the script
finds each block where that balance changed and writes an unexplained row for each one no row accounts for.

The window is a time range (--start, --end) or a height range (--start-height, --end-height).

Usage
  export QN_COSMOS_URL=https://<name>.cosmos-mainnet.quiknode.pro/<token>/
  python cosmos-report.py --address cosmos1... [--start ISO] [--end ISO]
  python cosmos-report.py --supply-denoms uatom,ibc/... [--start ISO] [--end ISO]
  Every address given must be a bech32 cosmos1 address; anything else stops the run before any request.

Needs an archive endpoint (Quicknode serves the Cosmos Hub from height 5200791) with transaction indexing.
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
SOURCE = "Quicknode Cosmos RPC"
CHAIN = "cosmoshub"
FIRST_HEIGHT = 5200791  # first block of cosmoshub-4, where the endpoint's archive starts
DECIMALS = {"uatom": 6}
SYMBOLS = {"uatom": "ATOM"}
MODULES = {  # module accounts, to label counterparties
    "cosmos1jv65s3grqf6v6jl3dp4t6c9t9rk99cd88lyufl": "distribution",
    "cosmos1fl48vsnmsdzcv85q5d2q4z5ajdha8yu34mf0eh": "bonded_tokens_pool",
    "cosmos1tygms3xhhs3yv487phx3dw4a95jn7t7lpm470r": "not_bonded_tokens_pool",
    "cosmos17xpfvakm2amg962yls6f84z3kell8c5lserqta": "fee_collector",
    "cosmos10d07y265gmmuvt4z0w9aw880jnsr700j6zn9kn": "gov",
    "cosmos13pxn9n3qw79e03844rdadagmg0nshmwf7qvuye": "feemarket_fee_collector",
}
KINDS = {"MsgSend": "transfer", "MsgMultiSend": "transfer", "MsgDelegate": "delegate",
         "MsgUndelegate": "undelegate", "MsgBeginRedelegate": "redelegate",
         "MsgCancelUnbondingDelegation": "unbonding_cancelled", "MsgWithdrawDelegatorReward": "reward",
         "MsgWithdrawValidatorCommission": "commission", "MsgTransfer": "ibc_transfer",
         "MsgRecvPacket": "ibc_receive", "MsgAcknowledgement": "ibc_refund", "MsgTimeout": "ibc_refund",
         "MsgDeposit": "gov_deposit", "MsgSubmitProposal": "gov_deposit", "MsgExec": "authz_exec",
         "MsgFundCommunityPool": "community_pool"}
ADMIN_EVENTS = {"cosmos.authz.v1beta1.EventGrant": "authz_granted", "cosmos.authz.v1beta1.EventRevoke": "authz_revoked",
                "set_feegrant": "feegrant_set", "revoke_feegrant": "feegrant_revoked",
                "set_withdraw_address": "withdraw_address_set"}
COIN = re.compile(r"(\d+)([a-zA-Z][a-zA-Z0-9/:._-]*)")
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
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


def cosmos_url():
    url = os.environ.get("QN_COSMOS_URL", "").strip().removeprefix("curl ").strip().strip("'\"").rstrip("/")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_COSMOS_URL to your Quicknode Cosmos endpoint URL (starting with https://).")
    return url


def http(method, url, retries=6, **kwargs):
    for attempt in range(retries):
        resp = safely(SESSION.request, method, url, timeout=120, **kwargs)
        if resp.status_code != 429 and resp.status_code < 500:
            raise_for_status(resp)
            return resp.json()
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise_for_status(resp)


def rpc(url, method, **params):
    out = http("POST", url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in out:
        raise RpcError(f"{method}: {out['error']}")
    return out["result"]


def rest(url, path, height=None, **params):
    """A Cosmos REST query, at a past height where given."""
    headers = {"x-cosmos-block-height": str(height)} if height is not None else {}
    return http("GET", f"{url}{path}", headers=headers, params=params)


def bech32_polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def is_address(text, hrp="cosmos"):
    if text != text.lower() or not text.startswith(hrp + "1"):
        return False
    data = text[len(hrp) + 1:]
    if len(data) < 6 or any(c not in BECH32 for c in data):
        return False
    values = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + [BECH32.index(c) for c in data]
    return bech32_polymod(values) == 1


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def block_time(text):
    """A CometBFT timestamp (nanosecond precision) as unix seconds."""
    return to_unix(text[:19] + "Z")


def scaled(amount, denom):
    decimals = DECIMALS.get(denom)
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def coins(text):
    """[(amount, denom)] from a coin string such as 1000uatom,5ibc/27394FB..."""
    return [(int(a), d) for a, d in COIN.findall(text or "")]


def attributes(event):
    """An event's attributes as a dict; keys and values are base64 on older CometBFT versions."""
    out = {}
    for attr in event.get("attributes") or []:
        key, value = attr.get("key") or "", attr.get("value") or ""
        if not re.fullmatch(r"[a-z_.]+", key):
            try:
                key = base64.b64decode(key).decode()
                value = base64.b64decode(value).decode() if value else ""
            except (ValueError, UnicodeDecodeError):
                pass
        out.setdefault(key, value.strip('"'))  # typed events quote their string values
    return out


# ---------- chain reads ----------

@functools.lru_cache(maxsize=None)
def header(url, height):
    """(block hash, unix time) of a block."""
    out = rpc(url, "header", height=str(height))
    return None, block_time(out["header"]["time"])


@functools.lru_cache(maxsize=None)
def block_hash(url, height):
    return rpc(url, "block", height=str(height))["block_id"]["hash"]


def latest_height(url):
    return int(rpc(url, "status")["sync_info"]["latest_block_height"])


def height_at(url, unix_ts, top):
    """First block at or after unix_ts (binary search on block times)."""
    lo, hi = FIRST_HEIGHT, top
    while lo < hi:
        mid = (lo + hi) // 2
        if header(url, mid)[1] < unix_ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def search(url, method, query, key):
    """Every result of a tx_search or block_search query, in ascending height order."""
    found, page = [], 1
    while True:
        out = rpc(url, method, query=query, page=str(page), per_page="100", order_by="asc")
        found += out.get(key) or []
        if len(found) >= int(out.get("total_count", 0)) or not out.get(key):
            return found
        page += 1


@functools.lru_cache(maxsize=None)
def balances(url, wallet, height):
    """{denom: amount} of the wallet at a height."""
    out = rest(url, f"/cosmos/bank/v1beta1/balances/{wallet}", height, **{"pagination.limit": "1000"})
    return {b["denom"]: int(b["amount"]) for b in out.get("balances", [])}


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

def kind_of(action, direction, counterparty):
    name = (action or "").rsplit(".", 1)[-1]
    if direction == "in" and MODULES.get(counterparty) == "distribution":
        return "reward"
    return KINDS.get(name, name.lower() or "transfer")


def fee_info(parsed):
    """(payer, fee coin string, detail) of a transaction, from its events.

    Most Cosmos SDK chains name both in the tx event. Chains with the feemarket module, such as the Cosmos Hub, do
    not: there the fee is the payer's coin_spent outside any message (no msg_index), and the fee_pay and tip_pay
    events split it into the base fee and the tip.
    """
    named = {}
    for etype, attrs in parsed:
        if etype == "tx":
            for key in ("fee", "fee_payer"):
                if attrs.get(key):
                    named.setdefault(key, attrs[key])
    signer = next((a["acc_seq"].rsplit("/", 1)[0] for t, a in parsed if t == "tx" and a.get("acc_seq")), None)
    payer, fee = named.get("fee_payer"), named.get("fee")
    if not payer or not fee:
        spent = [(a["spender"], a.get("amount") or "") for t, a in parsed
                 if t == "coin_spent" and "msg_index" not in a and a.get("spender") and a["spender"] not in MODULES]
        payer = payer or (spent[0][0] if spent else signer)
        fee = fee or ",".join(amount for who, amount in spent if who == payer)
    detail = {"signer": signer}
    for etype, attrs in parsed:
        if etype == "fee_pay":
            detail["base_fee"] = attrs.get("fee")
        elif etype == "tip_pay":
            detail["tip"], detail["tip_payee"] = attrs.get("tip"), attrs.get("tip_payee")
    return payer, fee, detail


def event_rows(events, wallet, base, fee=None):
    """Transfer and admin rows for the wallet from a list of events (one transaction's, or one block's).

    fee, a (payer, coin string) pair, marks the fee deduction's coin_spent, which becomes the fee row instead.
    """
    parsed = [(e["type"], attributes(e)) for e in events]
    actions = {a.get("msg_index"): a.get("action") for t, a in parsed if t == "message" and a.get("action")}
    received = [(a.get("msg_index"), a["receiver"], c) for t, a in parsed if t == "coin_received" and "receiver" in a
                for c in coins(a.get("amount"))]
    spent = [(a.get("msg_index"), a["spender"], c) for t, a in parsed if t == "coin_spent" and "spender" in a
             for c in coins(a.get("amount"))]
    fee_left = coins(fee[1]) if fee and fee[0] == wallet else []
    rows = []
    for direction, mine, others in (("out", spent, received), ("in", received, spent)):
        for msg_index, who, coin in mine:
            if who != wallet:
                continue
            if direction == "out" and msg_index is None and coin in fee_left:
                fee_left.remove(coin)  # the fee deduction: reported as the fee row
                continue
            other = next((o for i, o, c in others if i == msg_index and c == coin and o != wallet), None)
            amount, denom = coin
            action = actions.get(msg_index) or actions.get(None)
            rows.append({"record": "transfer", **base, "direction": direction,
                         "kind": kind_of(action, direction, other) if base.get("tx_hash") else "unbonding_completed"
                         if MODULES.get(other) == "not_bonded_tokens_pool" else kind_of(action, direction, other),
                         "asset": denom, "symbol": SYMBOLS.get(denom), "amount_base_units": str(amount),
                         "amount": scaled(amount, denom), "counterparty": other,
                         "counterparty_module": MODULES.get(other), "msg_index": msg_index, "action": action})
    for etype, attrs in parsed:
        action = ADMIN_EVENTS.get(etype)
        if not action or wallet not in attrs.values():
            continue
        subject = attrs.get("withdraw_address") or attrs.get("grantee")
        rows.append({"record": "admin", **base, "action": action, "subject": subject,
                     "granter": attrs.get("granter") or attrs.get("delegator"), "grantee": attrs.get("grantee"),
                     "msg_type_url": attrs.get("msg_type_url"), "previous": None, "event": etype})
    return rows


def parse_tx(url, item, wallet, how):
    result = item["tx_result"]
    height = int(item["height"])
    events = result.get("events") or []
    payer, fee_text, fee_extra = fee_info([(e["type"], attributes(e)) for e in events])
    base = {"chain": CHAIN, "tx_hash": item["hash"], "height": height, "block_hash": block_hash(url, height),
            "timestamp_utc": iso(header(url, height)[1]), "success": result.get("code", 0) == 0,
            "fee_payer": payer, "discovered_by": how, "source": SOURCE}
    rows = event_rows(events, wallet, base, (payer, fee_text))
    paid = payer == wallet
    if rows or paid:
        uatom = sum(a for a, d in coins(fee_text) if d == "uatom")
        rows.append({"record": "fee", **base, "payer": payer,
                     "fee_base_units": str(uatom), "fee": scaled(uatom, "uatom"), "fee_symbol": "ATOM",
                     "fee_coins": fee_text,
                     "fee_detail": {"gas_wanted": result.get("gas_wanted"), "gas_used": result.get("gas_used"),
                                    "code": result.get("code", 0), "codespace": result.get("codespace"),
                                    **fee_extra}})
    return rows


# ---------- reports ----------

def window(url, start_iso, end_iso, start_height, end_height):
    top = latest_height(url)
    start_h = start_height if start_height is not None else height_at(url, to_unix(start_iso), top)
    if end_height is not None:
        end_h = end_height
    else:
        end_h = height_at(url, to_unix(end_iso), top) - 1 if end_iso else top
    if start_h > end_h:
        sys.exit(f"No blocks between height {start_h} and height {end_h}.")
    start_h = max(start_h, FIRST_HEIGHT + 1)
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: cosmoshub, heights {start_h}..{end_h}, "
          f"first block hash {block_hash(url, start_h)}, last block hash {block_hash(url, end_h)}", file=sys.stderr)
    return start_h, end_h


def report(url, wallet, start_h, end_h, workers):
    heights = f"tx.height>={start_h} AND tx.height<={end_h}"
    queries = [f"coin_spent.spender='{wallet}' AND {heights}", f"coin_received.receiver='{wallet}' AND {heights}",
               f"message.sender='{wallet}' AND {heights}",
               f"cosmos.authz.v1beta1.EventGrant.grantee='\"{wallet}\"' AND {heights}"]
    block_heights = f"block.height>={start_h} AND block.height<={end_h}"
    block_queries = [f"coin_received.receiver='{wallet}' AND {block_heights}",
                     f"coin_spent.spender='{wallet}' AND {block_heights}"]

    def safe(method, query, key):
        try:
            return search(url, method, query, key)
        except (RpcError, requests.HTTPError) as e:
            print(f"# warning: {method} {query!r} failed: {e}", file=sys.stderr)
            return None

    with ThreadPoolExecutor(workers) as pool:
        tx_lists = list(pool.map(lambda q: safe("tx_search", q, "txs"), queries))
        block_lists = list(pool.map(lambda q: safe("block_search", q, "blocks"), block_queries))
        found = {}
        for items in tx_lists:
            for item in items or []:
                found.setdefault(item["hash"], item)
        block_found = sorted({int(b["block"]["header"]["height"]) for items in block_lists for b in items or []})
        block_results = dict(zip(block_found, pool.map(lambda h: rpc(url, "block_results", height=str(h)), block_found)))

    rows = []
    for item in sorted(found.values(), key=lambda i: (int(i["height"]), i.get("index", 0))):
        rows += [((int(item["height"]), item.get("index", 0)), row) for row in parse_tx(url, item, wallet, "tx_search")]
    for h in block_found:
        res = block_results[h]
        events = (res.get("finalize_block_events") or []) + (res.get("begin_block_events") or []) + \
                 (res.get("end_block_events") or [])
        base = {"chain": CHAIN, "tx_hash": None, "height": h, "block_hash": block_hash(url, h),
                "timestamp_utc": iso(header(url, h)[1]), "success": True, "fee_payer": None,
                "discovered_by": "block_search", "source": SOURCE}
        rows += [((h, 10 ** 9), row) for row in event_rows(events, wallet, base)]

    explained = defaultdict(int)
    covered = defaultdict(set)
    for _, row in rows:
        if row["record"] == "transfer":
            amount = int(row["amount_base_units"])
            explained[row["asset"]] += amount if row["direction"] == "in" else -amount
            covered[row["asset"]].add(row["height"])
        elif row["record"] == "fee" and row["payer"] == wallet:
            for amount, denom in coins(row["fee_coins"]):
                explained[denom] -= amount
                covered[denom].add(row["height"])

    # Reconcile each denom; where one does not match, find the blocks the rows miss.
    before, after = balances(url, wallet, start_h - 1), balances(url, wallet, end_h)
    denoms = sorted(set(before) | set(after) | set(explained))
    results = {}
    for denom in denoms:
        actual = after.get(denom, 0) - before.get(denom, 0)
        results[denom] = actual
        if actual == explained[denom]:
            continue
        for h, b, a in value_changes(lambda x: balances(url, wallet, x).get(denom, 0), start_h - 1, end_h):
            if h in covered[denom]:
                continue
            gap = a - b
            rows.append(((h, 10 ** 9 + 1), {"record": "unexplained", "chain": CHAIN, "height": h,
                                            "block_hash": block_hash(url, h), "timestamp_utc": iso(header(url, h)[1]),
                                            "asset": denom, "symbol": SYMBOLS.get(denom),
                                            "amount_base_units": str(gap), "amount": scaled(gap, denom),
                                            "source": SOURCE,
                                            "note": "balance change in this block that no transaction or block event "
                                                    "found accounts for"}))
    rows.sort(key=lambda r: r[0])
    for _, row in rows:
        print(json.dumps(row), flush=True)

    # Status at the window's last block.
    def read(path, **params):
        try:
            return rest(url, path, end_h, **params)
        except requests.HTTPError as e:
            return {"error": str(e)}
    print(json.dumps({
        "record": "status", "chain": CHAIN, "height": end_h, "block_hash": block_hash(url, end_h), "holder": wallet,
        "balances": {d: str(a) for d, a in sorted(after.items())},
        "delegations": read(f"/cosmos/staking/v1beta1/delegations/{wallet}").get("delegation_responses"),
        "unbonding": read(f"/cosmos/staking/v1beta1/delegators/{wallet}/unbonding_delegations").get("unbonding_responses"),
        "rewards": read(f"/cosmos/distribution/v1beta1/delegators/{wallet}/rewards").get("total"),
        "withdraw_address": read(f"/cosmos/distribution/v1beta1/delegators/{wallet}/withdraw_address").get("withdraw_address"),
        "authz_granted_by": read(f"/cosmos/authz/v1beta1/grants/granter/{wallet}").get("grants"),
        "authz_granted_to": read(f"/cosmos/authz/v1beta1/grants/grantee/{wallet}").get("grants"),
        "feegrants_to": read(f"/cosmos/feegrant/v1beta1/allowances/{wallet}").get("allowances"),
        "feegrants_by": read(f"/cosmos/feegrant/v1beta1/issued/{wallet}").get("allowances"),
        "source": SOURCE}), flush=True)

    sent = sum(1 for _, row in rows if row["record"] == "fee" and row["payer"] == wallet)
    print(f"# heights {start_h}..{end_h}: {len(found)} transactions ({sent} paid for by the wallet), "
          f"{len(block_found)} blocks with coin events outside transactions", file=sys.stderr)
    for denom in denoms:
        status = "OK" if results[denom] == explained[denom] else f"MISMATCH by {results[denom] - explained[denom]}"
        print(f"# {SYMBOLS.get(denom, denom)}: balance change {results[denom]}, explained {explained[denom]} -> {status}",
              file=sys.stderr)
    unexplained = sum(1 for _, row in rows if row["record"] == "unexplained")
    if unexplained:
        print(f"# warning: {unexplained} blocks have balance changes nothing found explains (unexplained rows)",
              file=sys.stderr)
    counts = Counter(row["action"] for _, row in rows if row["record"] == "admin")
    if counts:
        print("# admin: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())), file=sys.stderr)


def supply_report(url, denoms, start_h, end_h):
    for denom in denoms:
        def supply(h):
            out = rest(url, "/cosmos/bank/v1beta1/supply/by_denom", h, denom=denom)
            return int(out["amount"]["amount"])
        s0, s1 = supply(start_h - 1), supply(end_h)
        print(json.dumps({"record": "status", "chain": CHAIN, "height": end_h, "asset": denom,
                          "symbol": SYMBOLS.get(denom), "total_supply": str(s1),
                          "total_supply_before_window": str(s0), "change_base_units": str(s1 - s0),
                          "change": scaled(s1 - s0, denom), "source": SOURCE}), flush=True)
        print(f"# supply {SYMBOLS.get(denom, denom)}: {s0} at height {start_h - 1} -> {s1} at height {end_h}, change "
              f"{s1 - s0}; not itemized: x/mint mints ATOM every block in block events, and IBC vouchers mint and "
              "burn per transfer", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--supply-denoms", default="", help="denoms whose total supply to report, comma-separated")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest block")
    parser.add_argument("--start-height", type=int, help="first height of the window, in place of --start")
    parser.add_argument("--end-height", type=int, help="last height of the window, in place of --end")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    wallets = [a.strip() for a in (args.address or "").split(",") if a.strip()]
    for a in wallets:
        if not is_address(a):
            parser.error(f"--address: {a!r} is not a Cosmos Hub address (bech32, starting with cosmos1)")
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    denoms = [d.strip() for d in args.supply_denoms.split(",") if d.strip()]
    if not wallets and not denoms:
        parser.error("give --address, --supply-denoms, or both")

    url = cosmos_url()
    start_h, end_h = window(url, args.start, args.end, args.start_height, args.end_height)
    if wallets:
        report(url, wallets[0], start_h, end_h, args.workers)
    if denoms:
        supply_report(url, denoms, start_h, end_h)


if __name__ == "__main__":
    main()
