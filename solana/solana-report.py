#!/usr/bin/env python3
"""
Solana wallet and token report over Quicknode RPC, without a full-chain scan.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the latest
finalized slot):
  - every transaction naming the wallet, from getSignaturesForAddress on the wallet
  - every transaction naming one of the wallet's token accounts, from getSignaturesForAddress on each.
    A transfer into an existing token account names the token account, not its owner, so the wallet's own
    signature list misses it. The token accounts are the ones the wallet holds now (Token and Token-2022
    programs) and every one its transactions show it owning, which covers accounts closed in the window
  - each transaction in full (getTransaction, jsonParsed), which carries every account's lamport and token
    balance before and after it
  JSON Lines rows:
    transfer  one row per SOL or token movement in or out of the wallet. SOL movements come from System
              program transfers and account creations, stake and vote withdrawals, and token account
              closures (the closed account's lamports go to its destination); token movements from the
              Token and Token-2022 transfer, mint, and burn instructions, top-level and inner. kind is
              transfer, mint, or burn. Where an instruction the script does not parse moved SOL or tokens
              (a program debiting an account it owns, a Token-2022 transfer fee, syncNative after a wrap),
              the rest of the balance change is a row with via balance_delta, so the rows of a transaction
              always add up to its balance changes. A SOL balance_delta row names as counterparty the one
              other account whose balance moved by the opposite amount, or splits into one row per account
              where several moved the opposite way and add up to it; otherwise the counterparty is null
    fee       one row per transaction the wallet paid for or moved something in: the fee, its base and
              priority parts, the burnt half of the base fee, and who paid it (the first account key)
    admin     one row per freeze or thaw of one of the wallet's token accounts, per authority change on one
              of them or naming the wallet as old or new authority, and per Token-2022 pause or resume of a
              mint the wallet holds
    status    one row per token account the wallet holds now: balance, whether it is frozen, and the mint's
              supply, decimals, mint and freeze authorities, and Token-2022 extensions; one for SOL. Solana
              RPC serves account state only at the latest slot, so status rows are as of the slot they name,
              not the window's end

Supply report (--supply-mints), for each mint:
  - every transaction naming one of the mint's authorities in the window: the mint authority, the freeze
    authority, and the Token-2022 permanent delegate and pause authority. Each must sign the actions it
    controls, so these lists hold every mint, freeze, thaw, authority change, pause, and delegate burn, and
    they are short. An address holding several roles is read once and labeled with each. Where an authority
    changed in the window, the previous and later authority's lists are read too
  - every transaction naming the mint in the window, for burns by holders. transferChecked names the mint,
    so a busy mint's list is mostly transfers: USDC has millions a day
  Each list stops at --max-txs. A list that stops says INCOMPLETE on stderr with the slot and time it reached
  back to; the window before that is not covered by that list. Use Streams for those mints
  JSON Lines rows:
    supply    one row per mintTo or burn, with the token account and its owner
    admin     one row per mint or freeze authority change, freeze, thaw, and Token-2022 pause or resume
    status    the mint's supply, decimals, authorities, and extensions now

Reconciliation. Solana RPC cannot read a balance at a past slot, but every transaction records each account's
balance before and after it. So for the wallet and each token account, in the order of that account's own
signature list, each transaction's balance before must equal the previous one's balance after. A break means
the signature list left out a transaction; stderr counts them per asset. Stderr also prints, per asset, the
change from the first balance in the window to the last against the rows found, and where the window runs to
the latest slot, the last balance against the balance now.

Transactions are requested at every version the script knows (MAX_TX_VERSION). Where the node says a transaction
needs a newer version, the script asks again with that version; a transaction it still cannot read is skipped,
counted on stderr, and shows up in the reconciliation as a break.

The window is a time range (--start, --end) or a slot range (--start-slot, --end-slot). A slot range covers
exactly the slots a Quicknode Stream delivers for the same numbers.

Usage
  export QN_SOLANA_URL=https://<name>.solana-mainnet.quiknode.pro/<token>/
  python solana-report.py --address <base58> [--start ISO] [--end ISO] [--token-accounts <base58>,...]
  python solana-report.py --supply-mints <base58>,<base58> [--start ISO] [--end ISO] [--max-txs N]
  either run with --start-slot N --end-slot M in place of --start and --end
  Every address given must be a base58 Solana address (32 bytes); anything else stops the run before any request.

getSignaturesForAddress pages back from the newest transaction, so a window far in the past still pages through
everything after it. Busy wallets and old windows take more requests.
"""
import argparse
import functools
import json
import os
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import requests

DEFAULT_START = "2026-01-01T00:00:00Z"
SOURCE = "Quicknode Solana RPC"
CHAIN = "solana"
NATIVE = "SOL"
MAX_TX_VERSION = 1  # highest transaction version requested first; a newer one the node names is retried
LAMPORTS_PER_SIGNATURE = 5000  # base fee per signature; half is burnt, priority fees go to the leader
TOKEN_PROGRAMS = ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",   # Token
                  "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")   # Token-2022
TOKEN_PROGRAM_NAMES = ("spl-token", "spl-token-2022")
# Instructions that move lamports: program -> type -> (from field, to field). The amount is info["lamports"].
LAMPORT_MOVES = {
    "system": {"transfer": ("source", "destination"), "transferWithSeed": ("source", "destination"),
               "createAccount": ("source", "newAccount"), "createAccountWithSeed": ("source", "newAccount"),
               "withdrawNonceAccount": ("nonceAccount", "destination")},
    "stake": {"withdraw": ("stakeAccount", "destination")},
    "vote": {"withdraw": ("voteAccount", "destination")},
}
# Token instructions that move tokens: type -> (from field, to field, kind). None is the mint side.
TOKEN_MOVES = {"transfer": ("source", "destination", "transfer"),
               "transferChecked": ("source", "destination", "transfer"),
               "transferCheckedWithFee": ("source", "destination", "transfer"),
               "mintTo": (None, "account", "mint"), "mintToChecked": (None, "account", "mint"),
               "burn": ("account", None, "burn"), "burnChecked": ("account", None, "burn")}
FREEZE_ACTIONS = {"freezeAccount": "frozen", "thawAccount": "unfrozen"}
PAUSE_ACTIONS = {"pause": "paused", "resume": "unpaused"}  # Token-2022 Pausable extension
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


def solana_url():
    url = os.environ.get("QN_SOLANA_URL", "").strip().removeprefix("curl ").strip().strip("'\"")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_SOLANA_URL to your Quicknode Solana endpoint URL (starting with https://).")
    return url


def rpc(url, method, *params, retries=6):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
    for attempt in range(retries):
        resp = safely(SESSION.post, url, json=body, timeout=120)
        if resp.status_code != 429 and resp.status_code < 500:
            raise_for_status(resp)
            out = resp.json()
            if "error" in out:
                raise RpcError(f"{method}: {out['error'].get('code')} {out['error'].get('message')}")
            return out["result"]
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise_for_status(resp)


def b58decode(text):
    num = 0
    for char in text:
        num = num * 58 + B58.index(char)
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    return b"\0" * (len(text) - len(text.lstrip("1"))) + raw


def is_address(text):
    try:
        return len(b58decode(text)) == 32
    except ValueError:
        return False


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat() if unix_ts is not None else None


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def sol(lamports):
    return scaled(lamports, 9)


# ---------- window ----------

def make_window(start_iso, end_iso, start_slot, end_slot):
    """The run's window: a slot range where either slot is given, otherwise a time range."""
    if start_slot is not None or end_slot is not None:
        return {"start_slot": start_slot, "end_slot": end_slot, "start_ts": None, "end_ts": None}
    return {"start_slot": None, "end_slot": None, "start_ts": to_unix(start_iso),
            "end_ts": to_unix(end_iso) if end_iso else None}


def in_window(sig, window):
    slot, when = sig["slot"], sig.get("blockTime")
    if window["start_slot"] is not None and slot < window["start_slot"]:
        return False
    if window["end_slot"] is not None and slot > window["end_slot"]:
        return False
    if window["start_ts"] is not None and (when is None or when < window["start_ts"]):
        return False
    if window["end_ts"] is not None and when is not None and when >= window["end_ts"]:
        return False
    return True


def before_window(sig, window):
    if window["start_slot"] is not None:
        return sig["slot"] < window["start_slot"]
    when = sig.get("blockTime")
    return window["start_ts"] is not None and when is not None and when < window["start_ts"]


def open_ended(window):
    return window["end_slot"] is None and window["end_ts"] is None


# ---------- chain reads ----------

def signatures(url, address, window, limit=None):
    """Signatures of the transactions naming the address in the window, oldest first.

    Pages back from the newest. Returns (signatures, complete): with a limit, paging stops after that many
    in the window and complete says whether the window's start was reached.
    """
    found, before = [], None
    while True:
        opts = {"limit": 1000, "commitment": "finalized"}
        if before:
            opts["before"] = before
        page = rpc(url, "getSignaturesForAddress", address, opts)
        for sig in page:
            if before_window(sig, window):
                return found[::-1], True
            if in_window(sig, window):
                found.append(sig)
                if limit is not None and len(found) >= limit:
                    return found[::-1], False
        if len(page) < 1000:
            return found[::-1], True
        before = page[-1]["signature"]


@functools.lru_cache(maxsize=None)
def transaction(url, signature):
    """The transaction in full, or None where the node cannot return it (warned on stderr).

    Asks for MAX_TX_VERSION; where the node says the transaction needs a newer version, asks again with that one.
    """
    version = MAX_TX_VERSION
    while True:
        try:
            return rpc(url, "getTransaction", signature,
                       {"encoding": "jsonParsed", "maxSupportedTransactionVersion": version, "commitment": "finalized"})
        except RpcError as e:
            newer = re.search(r'"maxSupportedTransactionVersion":\s*(\d+)', str(e))
            if newer and int(newer.group(1)) > version:
                version = int(newer.group(1))
                continue
            print(f"# warning: {e} ({signature})", file=sys.stderr)
            return None


@functools.lru_cache(maxsize=None)
def account_info(url, address):
    """(context slot, jsonParsed account) at the latest finalized slot; the account is None where it does not exist."""
    out = rpc(url, "getAccountInfo", address, {"encoding": "jsonParsed", "commitment": "finalized"})
    return out["context"]["slot"], out["value"]


def parsed_info(account):
    data = (account or {}).get("data")
    return data.get("parsed", {}).get("info", {}) if isinstance(data, dict) else {}


def owned_token_accounts(url, wallet):
    """{token account: mint} for every token account the wallet holds now, under Token and Token-2022."""
    accounts = {}
    for program in TOKEN_PROGRAMS:
        out = rpc(url, "getTokenAccountsByOwner", wallet, {"programId": program},
                  {"encoding": "jsonParsed", "commitment": "finalized"})
        for item in out["value"]:
            accounts[item["pubkey"]] = item["account"]["data"]["parsed"]["info"]["mint"]
    return accounts


@functools.lru_cache(maxsize=None)
def mint_status(url, mint):
    """A mint's supply, decimals, authorities, and Token-2022 extensions now."""
    slot, account = account_info(url, mint)
    info = parsed_info(account)
    extensions = {}
    for ext in info.get("extensions") or []:
        extensions[ext.get("extension")] = ext.get("state")
    return {"status_slot": slot, "decimals": info.get("decimals"), "supply": info.get("supply"),
            "mint_authority": info.get("mintAuthority"), "freeze_authority": info.get("freezeAuthority"),
            "program": (account or {}).get("owner"), "extensions": extensions or None}


def authorities(status):
    """(address, role) for each authority a mint has now. Each signs, and so is named in, the actions it controls."""
    ext = status.get("extensions") or {}
    found = [(status.get("mint_authority"), "mint_authority"),
             (status.get("freeze_authority"), "freeze_authority"),
             ((ext.get("permanentDelegate") or {}).get("delegate"), "permanent_delegate"),
             ((ext.get("pausableConfig") or {}).get("authority"), "pause_authority")]
    return [(address, role) for address, role in found if address]


# ---------- transaction parsing ----------

def account_keys(tx):
    return [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]


def instructions(tx):
    """(position, instruction) for every top-level and inner instruction, in execution order.

    position is "i" for the i-th top-level instruction and "i.j" for the j-th instruction it invoked.
    """
    inner = {block["index"]: block["instructions"] for block in (tx["meta"].get("innerInstructions") or [])}
    for i, ins in enumerate(tx["transaction"]["message"]["instructions"]):
        yield str(i), ins
        for j, sub in enumerate(inner.get(i, [])):
            yield f"{i}.{j}", sub


def position_key(position):
    return tuple(int(part) for part in position.split(".")) if position else ()


def parsed(ins):
    """(program, type, info) of a parsed instruction, or Nones for one the node did not parse."""
    body = ins.get("parsed")
    if not isinstance(body, dict):
        return None, None, None
    return ins.get("program"), body.get("type"), body.get("info") or {}


def balances(tx):
    """Lamports before and after, and {token account: (mint, owner, decimals, before, after)}, for one transaction."""
    meta, keys = tx["meta"], account_keys(tx)
    lamports = {k: (meta["preBalances"][i], meta["postBalances"][i]) for i, k in enumerate(keys)}
    tokens = {}
    for side, field in ((0, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(field) or []:
            acct = keys[b["accountIndex"]]
            mint, owner, decimals, before, after = tokens.get(acct, (b["mint"], b.get("owner"), None, 0, 0))
            amount = int(b["uiTokenAmount"]["amount"])
            tokens[acct] = (b["mint"], b.get("owner") or owner, b["uiTokenAmount"]["decimals"],
                            amount if side == 0 else before, amount if side == 1 else after)
    return lamports, tokens


def token_amount(info):
    return int(info["amount"]) if "amount" in info else int(info["tokenAmount"]["amount"])


def balance_counterparties(lamports, wallet, rest, payer, fee):
    """(counterparty, lamports) pairs for a SOL change of the wallet that no parsed instruction explains.

    The counterparty is the one other account whose balance moved by the opposite amount. Failing that, where the
    other accounts that moved the opposite way add up to it, one pair per account. Otherwise one pair with None.
    The fee payer's balance change counts without the fee.
    """
    moves = {k: after - before + (fee if k == payer else 0)
             for k, (before, after) in lamports.items() if k != wallet}
    exact = [k for k, change in moves.items() if change == -rest]
    if len(exact) == 1:
        return [(exact[0], abs(rest))]
    opposite = {k: change for k, change in moves.items() if change and (change < 0) == (rest > 0)}
    if len(opposite) > 1 and sum(opposite.values()) == -rest:
        return [(k, abs(change)) for k, change in sorted(opposite.items())]
    return [(None, abs(rest))]


def tx_base(tx, signature, discovered_by):
    keys = tx["transaction"]["message"]["accountKeys"]
    return {"chain": CHAIN, "tx_hash": signature, "slot": tx["slot"], "timestamp_utc": iso(tx.get("blockTime")),
            "success": tx["meta"]["err"] is None, "tx_version": tx.get("version"),
            "fee_payer": account_keys(tx)[0],
            "signers": [k["pubkey"] for k in keys if isinstance(k, dict) and k.get("signer")],
            "discovered_by": discovered_by, "source": SOURCE}


def fee_row(tx, base):
    meta = tx["meta"]
    fee = meta["fee"]
    sigs = len(tx["transaction"]["signatures"])
    base_fee = min(fee, sigs * LAMPORTS_PER_SIGNATURE)
    return {"record": "fee", **base, "payer": base["fee_payer"], "fee_lamports": str(fee), "fee": sol(fee),
            "fee_symbol": NATIVE,
            "fee_detail": {"signatures": sigs, "base_fee_lamports": str(base_fee),
                           "priority_fee_lamports": str(fee - base_fee), "burnt_lamports": str(base_fee // 2),
                           "compute_units_consumed": meta.get("computeUnitsConsumed")}}


def parse_tx(tx, signature, wallet, wallet_accounts, discovered_by):
    """The wallet's transfer, fee, and admin rows for one transaction.

    wallet_accounts holds the wallet's token accounts; the transaction's own token balances add any it shows
    the wallet owning.
    """
    base = tx_base(tx, signature, discovered_by)
    lamports, tokens = balances(tx)
    mine = set(wallet_accounts) | {acct for acct, t in tokens.items() if t[1] == wallet}
    ok = tx["meta"]["err"] is None
    rows, admin = [], []
    sol_moved, token_moved = 0, defaultdict(int)

    def owner_of(acct):
        return tokens[acct][1] if acct in tokens else None

    for pos, ins in instructions(tx) if ok else ():
        program, kind, info = parsed(ins)
        if not program:
            continue
        # SOL movements
        fields = LAMPORT_MOVES.get(program, {}).get(kind)
        amount = None
        if fields:
            src, dst, amount = info.get(fields[0]), info.get(fields[1]), int(info.get("lamports", 0))
        elif program in TOKEN_PROGRAM_NAMES and kind == "closeAccount":
            src, dst = info.get("account"), info.get("destination")
            amount = lamports.get(src, (0, 0))[0]  # the closed account's lamports all go to the destination
        if amount:
            for direction, me, other in (("out", src, dst), ("in", dst, src)):
                if me == wallet:
                    rows.append({"record": "transfer", **base, "direction": direction, "kind": "transfer",
                                 "asset": "native", "symbol": NATIVE, "token_account": None,
                                 "amount_base_units": str(amount), "amount": sol(amount), "counterparty": other,
                                 "counterparty_token_account": None, "via": "instruction", "instruction": pos,
                                 "program": program, "instruction_type": kind})
                    sol_moved += amount if direction == "in" else -amount
        if program not in TOKEN_PROGRAM_NAMES:
            continue
        # Token movements
        move = TOKEN_MOVES.get(kind)
        if move:
            src = info.get(move[0]) if move[0] else None
            dst = info.get(move[1]) if move[1] else None
            amount = token_amount(info)
            mint = info.get("mint") or (tokens.get(src or dst) or (None,))[0]
            decimals = (tokens.get(src or dst) or (None, None, None))[2]
            for direction, me, other in (("out", src, dst), ("in", dst, src)):
                if me in mine and amount:
                    rows.append({"record": "transfer", **base, "direction": direction, "kind": move[2],
                                 "asset": mint, "symbol": None, "token_account": me,
                                 "amount_base_units": str(amount), "amount": scaled(amount, decimals),
                                 "counterparty": owner_of(other) or other if other else None,
                                 "counterparty_token_account": other, "via": "instruction", "instruction": pos,
                                 "program": program, "instruction_type": kind})
                    token_moved[me] += amount if direction == "in" else -amount
        # Admin actions
        if kind in FREEZE_ACTIONS and info.get("account") in mine:
            admin.append({"record": "admin", **base, "action": FREEZE_ACTIONS[kind], "asset": info.get("mint"),
                          "token_account": info.get("account"), "subject": wallet,
                          "authority": info.get("freezeAuthority") or info.get("multisigFreezeAuthority"),
                          "previous": None, "instruction": pos, "program": program, "instruction_type": kind})
        elif kind == "setAuthority":
            target = info.get("account") or info.get("mint")
            old = info.get("authority") or info.get("multisigAuthority")
            new = info.get("newAuthority")
            if target in mine or wallet in (old, new):
                admin.append({"record": "admin", **base, "action": "authority_changed",
                              "authority_type": info.get("authorityType"),
                              "asset": info.get("mint") or (tokens.get(target) or (None,))[0],
                              "token_account": info.get("account"), "subject": new, "previous": old,
                              "instruction": pos, "program": program, "instruction_type": kind})
        elif kind in PAUSE_ACTIONS:
            mint = info.get("mint")
            if mint and any(tokens[a][0] == mint for a in mine if a in tokens):
                admin.append({"record": "admin", **base, "action": PAUSE_ACTIONS[kind], "asset": mint,
                              "token_account": None, "subject": mint, "authority": info.get("authority"),
                              "previous": None, "instruction": pos, "program": program, "instruction_type": kind})

    # What the parsed instructions do not account for, so the rows add up to each balance change.
    paid = tx["meta"]["fee"] if base["fee_payer"] == wallet else 0
    if wallet in lamports:
        before, after = lamports[wallet]
        rest = after - before + paid - sol_moved
        if rest:
            for other, amount in balance_counterparties(lamports, wallet, rest, base["fee_payer"], tx["meta"]["fee"]):
                rows.append({"record": "transfer", **base, "direction": "in" if rest > 0 else "out",
                             "kind": "transfer", "asset": "native", "symbol": NATIVE, "token_account": None,
                             "amount_base_units": str(amount), "amount": sol(amount), "counterparty": other,
                             "counterparty_token_account": None, "via": "balance_delta", "instruction": None,
                             "program": None, "instruction_type": None})
    for acct in sorted(mine & set(tokens)):
        mint, _, decimals, before, after = tokens[acct]
        rest = after - before - token_moved[acct]
        if rest:
            rows.append({"record": "transfer", **base, "direction": "in" if rest > 0 else "out", "kind": "transfer",
                         "asset": mint, "symbol": None, "token_account": acct,
                         "amount_base_units": str(abs(rest)), "amount": scaled(abs(rest), decimals),
                         "counterparty": None, "counterparty_token_account": None, "via": "balance_delta",
                         "instruction": None, "program": None, "instruction_type": None})
    if rows or paid:
        rows.append(fee_row(tx, base))
    return rows + admin


def supply_rows(tx, signature, mint, decimals, discovered_by):
    """The mint's supply and admin rows for one transaction."""
    base = tx_base(tx, signature, discovered_by)
    _, tokens = balances(tx)
    rows = []
    for pos, ins in instructions(tx):
        program, kind, info = parsed(ins)
        if program not in TOKEN_PROGRAM_NAMES or info.get("mint") != mint:
            continue
        move = TOKEN_MOVES.get(kind)
        if move and move[2] in ("mint", "burn"):
            acct = info.get(move[1] or move[0])
            amount = token_amount(info)
            rows.append({"record": "supply", **base, "kind": move[2], "asset": mint, "symbol": None,
                         "amount_base_units": str(amount), "amount": scaled(amount, decimals),
                         "token_account": acct, "account": (tokens.get(acct) or (None, None))[1],
                         "authority": info.get("mintAuthority") or info.get("authority"),
                         "instruction": pos, "program": program, "instruction_type": kind})
            continue
        if kind == "setAuthority":
            row = {"action": "authority_changed", "authority_type": info.get("authorityType"),
                   "token_account": None, "subject": info.get("newAuthority"),
                   "previous": info.get("authority") or info.get("multisigAuthority")}
        elif kind in FREEZE_ACTIONS:
            acct = info.get("account")
            row = {"action": FREEZE_ACTIONS[kind], "token_account": acct,
                   "subject": (tokens.get(acct) or (None, None))[1] or acct,
                   "authority": info.get("freezeAuthority") or info.get("multisigFreezeAuthority"),
                   "previous": None}
        elif kind in PAUSE_ACTIONS:
            row = {"action": PAUSE_ACTIONS[kind], "token_account": None, "subject": mint,
                   "authority": info.get("authority"), "previous": None}
        else:
            continue
        rows.append({"record": "admin", **base, "asset": mint, **row, "instruction": pos,
                     "program": program, "instruction_type": kind})
    return rows


# ---------- reports ----------

def continuity(url, address, sigs, read):
    """(first balance, last balance, breaks) of one account over its own signature list.

    read(tx) returns the account's (before, after) in a transaction, or None where it is not in it.
    """
    first = last = None
    breaks = []
    for sig in sigs:
        tx = transaction(url, sig["signature"])
        pair = read(tx) if tx else None
        if pair is None:
            continue
        before, after = pair
        if first is None:
            first = before
        elif before != last:
            breaks.append((sig["slot"], sig["signature"], last, before))
        last = after
    return first, last, breaks


def report(url, wallet, window, extra_accounts, workers):
    with ThreadPoolExecutor(workers) as pool:
        wallet_sigs, _ = signatures(url, wallet, window)
        accounts = {**owned_token_accounts(url, wallet), **{a: None for a in extra_accounts}}
        list(pool.map(lambda s: transaction(url, s["signature"]), wallet_sigs))
        for sig in wallet_sigs:
            tx = transaction(url, sig["signature"])
            if tx:
                for acct, (mint, owner, *_rest) in balances(tx)[1].items():
                    if owner == wallet:
                        accounts.setdefault(acct, mint)
        account_sigs = dict(zip(accounts, pool.map(lambda a: signatures(url, a, window)[0], accounts)))
        extra = {s["signature"]: s for sigs in account_sigs.values() for s in sigs}
        list(pool.map(lambda s: transaction(url, s), extra))

    order = {s["signature"]: i for i, s in enumerate(wallet_sigs)}
    found = {s["signature"]: (s, "wallet_signature") for s in wallet_sigs}
    for sig, s in extra.items():
        found.setdefault(sig, (s, "token_account_signature"))
    missing = [sig for sig in found if transaction(url, sig) is None]
    ordered = sorted((s for s, _ in found.values() if s["signature"] not in missing),
                     key=lambda s: (s["slot"], order.get(s["signature"], len(order))))

    explained = defaultdict(int)
    for s in ordered:
        tx = transaction(url, s["signature"])
        for row in parse_tx(tx, s["signature"], wallet, accounts, found[s["signature"]][1]):
            print(json.dumps(row), flush=True)
            if row["record"] == "transfer":
                amount = int(row["amount_base_units"])
                explained[row["asset"]] += amount if row["direction"] == "in" else -amount
            elif row["record"] == "fee" and row["payer"] == wallet:
                explained["native"] -= int(row["fee_lamports"])
        for acct, (mint, owner, *_rest) in balances(tx)[1].items():
            if owner == wallet and accounts.get(acct) is None:
                accounts[acct] = mint

    # Status now: SOL, and every token account the wallet holds or held.
    slot, account = account_info(url, wallet)
    sol_now = (account or {}).get("lamports", 0)
    print(json.dumps({"record": "status", "chain": CHAIN, "status_slot": slot, "asset": "native", "symbol": NATIVE,
                      "holder": wallet, "balance_base_units": str(sol_now), "balance": sol(sol_now),
                      "source": SOURCE}), flush=True)
    now = {}
    for acct, mint in sorted(accounts.items(), key=lambda kv: (kv[1] or "", kv[0])):
        slot, account = account_info(url, acct)
        info = parsed_info(account)
        mint = mint or info.get("mint")
        accounts[acct] = mint
        amount = int(info["tokenAmount"]["amount"]) if info.get("tokenAmount") else 0
        now[acct] = amount
        status = mint_status(url, mint) if mint else {}
        print(json.dumps({"record": "status", "chain": CHAIN, "status_slot": slot, "asset": mint, "symbol": None,
                          **status, "holder": wallet, "token_account": acct, "closed": account is None,
                          "holder_frozen": info.get("state") == "frozen" if info else None,
                          "balance_base_units": str(amount), "balance": scaled(amount, status.get("decimals")),
                          "source": SOURCE}), flush=True)

    # Reconciliation: each account's balances chain from one transaction to the next.
    print(f"# {len(wallet_sigs)} transactions naming the wallet, {len(extra)} naming its {len(accounts)} token "
          f"accounts, {len(ordered)} in all", file=sys.stderr)
    if missing:
        print(f"# warning: {len(missing)} transactions could not be read and were left out: {', '.join(missing[:5])}",
              file=sys.stderr)
    checks = [("native", NATIVE, wallet, wallet_sigs, lambda tx: balances(tx)[0].get(wallet))]
    for acct, mint in sorted(accounts.items(), key=lambda kv: (kv[1] or "", kv[0])):
        read = (lambda a: lambda tx: (lambda t: t[3:5] if t else None)(balances(tx)[1].get(a)))(acct)
        checks.append((mint, mint, acct, account_sigs.get(acct, []), read))
    per_asset = defaultdict(lambda: [0, 0, 0, True])  # asset -> [change, breaks, current mismatches, any balance]
    for asset, name, acct, sigs, read in checks:
        first, last, breaks = continuity(url, acct, sigs, read)
        tally = per_asset[asset]
        if first is not None:
            tally[0] += last - first
        tally[1] += len(breaks)
        for slot, sig, prev, before in breaks[:5]:
            print(f"# break: {name} account {acct} at slot {slot} ({sig}): balance before {before}, previous "
                  f"transaction left {prev}", file=sys.stderr)
        if open_ended(window) and last is not None:
            current = sol_now if asset == "native" else now.get(acct, 0)
            if current != last:
                tally[2] += 1
                print(f"# warning: {name} account {acct}: last balance in the window {last}, balance now {current}: "
                      "a transaction after the last one listed changed it", file=sys.stderr)
    for asset, (change, breaks, stale, _) in sorted(per_asset.items(), key=lambda kv: kv[0] != "native"):
        name = NATIVE if asset == "native" else asset
        ok = change == explained[asset] and not breaks and not stale
        status = "OK" if ok else (f"MISMATCH by {change - explained[asset]}" if change != explained[asset]
                                  else f"MISMATCH: {breaks} balance breaks, {stale} accounts off the balance now")
        print(f"# {name}: balance change {change}, explained {explained[asset]}, {breaks} breaks -> {status}",
              file=sys.stderr)


def coverage(sigs, complete, max_txs):
    """How much of the window one signature list covers, for stderr."""
    if complete:
        return "complete"
    oldest = sigs[0]
    return (f"INCOMPLETE: stopped at --max-txs {max_txs}; covers slot {oldest['slot']} "
            f"({iso(oldest.get('blockTime'))}) to the window's end, nothing before it")


def supply_report(url, mints, window, max_txs, workers):
    for mint in mints:
        status = mint_status(url, mint)
        decimals = status["decimals"]
        # Authority lists first, so a transaction they find is credited to them; the mint's own list last.
        queue = authorities(status) + [(mint, "mint")]
        lists, found, rows = {}, {}, []  # lists: address -> (roles, signatures, complete)
        while queue:
            batch = {}  # address -> roles, for addresses not read yet; one read per address, whatever its roles
            for address, role in queue:
                if not address:
                    continue
                if address in lists:
                    if role not in lists[address][0]:
                        lists[address][0].append(role)
                elif role not in batch.setdefault(address, []):
                    batch[address].append(role)
            queue = []
            if not batch:
                break
            with ThreadPoolExecutor(workers) as pool:
                results = list(pool.map(lambda a: signatures(url, a, window, limit=max_txs), batch))
                new = {}
                for (address, roles), (sigs, complete) in zip(batch.items(), results):
                    lists[address] = (roles, sigs, complete)
                    for s in sigs:
                        if s["signature"] not in found and s["signature"] not in new:
                            new[s["signature"]] = f"{roles[0]}_signature"
                txs = list(pool.map(lambda sig: transaction(url, sig), new))
            for (sig, discovered_by), tx in zip(new.items(), txs):
                found[sig] = tx
                if not tx or tx["meta"]["err"] is not None:
                    continue
                for row in supply_rows(tx, sig, mint, decimals, discovered_by):
                    rows.append(row)
                    if row.get("action") == "authority_changed":
                        # The authority before or after a change signs the actions of its time, so read its list too.
                        queue += [(row["previous"], "previous_authority"), (row["subject"], "later_authority")]

        minted = burnt = 0
        counts = defaultdict(int)
        for row in sorted(rows, key=lambda r: (r["slot"], r["tx_hash"], position_key(r["instruction"]))):
            print(json.dumps(row), flush=True)
            if row["record"] == "supply":
                amount = int(row["amount_base_units"])
                minted += amount if row["kind"] == "mint" else 0
                burnt += amount if row["kind"] == "burn" else 0
                counts[row["kind"]] += 1
            else:
                counts[row["action"]] += 1
        print(json.dumps({"record": "status", "chain": CHAIN, "asset": mint, "symbol": None, **status,
                          "source": SOURCE}), flush=True)

        unread = sum(1 for tx in found.values() if tx is None)
        authority_complete = all(complete for roles, _, complete in lists.values() if roles != ["mint"])
        mint_complete = lists[mint][2]
        print(f"# {mint}: {len(found)} transactions from {len(lists)} signature lists", file=sys.stderr)
        for address, (roles, sigs, complete) in lists.items():
            label = ", ".join(role.replace("_", " ") for role in roles)
            print(f"#   {label} {address}: {len(sigs)} transactions ({coverage(sigs, complete, max_txs)})",
                  file=sys.stderr)
        print(f"# {mint}: mints, freezes, thaws, authority changes, pauses, and delegate burns: "
              + ("complete" if authority_complete else "INCOMPLETE: an authority's list stopped at --max-txs"),
              file=sys.stderr)
        print(f"# {mint}: burns by holders: "
              + ("complete" if mint_complete else "INCOMPLETE: only those in the mint list's covered range; "
                 "use Streams for this mint"), file=sys.stderr)
        print(f"# {mint}: minted {scaled(minted, decimals)}, burnt {scaled(burnt, decimals)}; "
              + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no supply or admin actions"),
              file=sys.stderr)
        if unread:
            print(f"# warning: {mint}: {unread} transactions could not be read and were left out, so the mint and "
                  "burn totals may be short", file=sys.stderr)
        if authority_complete and mint_complete and not unread and open_ended(window) and status["supply"] is not None:
            start = int(status["supply"]) - minted + burnt
            print(f"# {mint}: supply now {status['supply']}, so supply at the window's start was {start} "
                  "(Solana RPC cannot read it directly to check)", file=sys.stderr)
        print(f"# status at slot {status['status_slot']}: mint authority {status['mint_authority']}, freeze "
              f"authority {status['freeze_authority']}, extensions {json.dumps(status['extensions'])}", file=sys.stderr)


def addresses(parser, option, value):
    """The addresses in a comma-separated option. Anything that is not a base58 Solana address stops the run."""
    out = [a.strip() for a in (value or "").split(",") if a.strip()]
    for a in out:
        if not is_address(a):
            parser.error(f"{option}: {a!r} is not a Solana address (base58, 32 bytes)")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--supply-mints", default="", help="mints whose mints, burns, and admin actions to report, comma-separated")
    parser.add_argument("--token-accounts", default="",
                        help="extra token accounts of the wallet to search, comma-separated (one closed by someone "
                             "else's close authority, which the wallet's own transactions do not show)")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest finalized slot")
    parser.add_argument("--start-slot", type=int, help="first slot of the window, in place of --start")
    parser.add_argument("--end-slot", type=int, help="last slot of the window, in place of --end")
    parser.add_argument("--max-txs", type=int, default=2000,
                        help="transactions to read per signature list in the supply report")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    wallets = addresses(parser, "--address", args.address)
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    mints = addresses(parser, "--supply-mints", args.supply_mints)
    extra = addresses(parser, "--token-accounts", args.token_accounts)
    if not wallets and not mints:
        parser.error("give --address, --supply-mints, or both")
    if args.max_txs < 1:
        parser.error("--max-txs must be at least 1")

    url = solana_url()
    window = make_window(args.start, args.end, args.start_slot, args.end_slot)
    head = rpc(url, "getSlot", {"commitment": "finalized"})
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: solana, latest finalized slot {head}, "
          f"window {json.dumps(window)}", file=sys.stderr)
    if wallets:
        report(url, wallets[0], window, extra, args.workers)
    if mints:
        supply_report(url, mints, window, args.max_txs, args.workers)


if __name__ == "__main__":
    main()
