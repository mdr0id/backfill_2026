#!/usr/bin/env python3
"""
EVM wallet and token report over Quicknode RPC, without a full-chain scan.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the
latest finalized block):
  - every transaction the wallet sent, by binary-searching its nonce at past blocks
  - every ERC-20, ERC-721, and ERC-1155 transfer to or from the wallet, from eth_getLogs topic
    filters, including mints (from the zero address), burns (to the zero address), wrapped-native
    Deposit/Withdrawal events (WETH, WAVAX), and USDT DestroyedBlackFunds events, which empty a
    blacklisted wallet with no Transfer event
  - every other block that changed the wallet's native balance, by binary-searching historical
    balances between the wallet's sent transactions
  - for a contract or EIP-7702 wallet, every transaction in which the wallet's code emitted an event
  - admin events about the wallet: blacklisted or frozen by a token issuer, and ownership of a
    contract moving to or from it; and pauses of the tokens it moved
  JSON Lines rows:
    transfer     one row per asset movement in or out of the wallet, with its counterparty;
                 kind is transfer, mint, burn, sent_to_zero, withdrawal (beacon chain), or fee_charge and
                 fee_refund (a Celo fee paid in a token, taken before the transaction and refunded after).
                 balance_verified is true where the asset's balance change over the window equals
                 the rows found, and symbol_flags lists signs that the token imitates another
                 (non_ascii, imitates_USDC, ...), as address-poisoning tokens do
    fee          one row per transaction hash: the total fee, its parts, and who paid it. fee_token and
                 fee_token_amount say what was paid in what: the native coin, or on Celo the token a fee
                 currency charges, with the exact amount its fee_charge less fee_refund rows moved. On Kaia,
                 fee_payer, fee_payer_ratio, fee_payer_wei, and sender_fee_wei say how a fee payer and
                 the sender split it, and payer is the fee payer where it paid all of it
    unexplained  a block whose native balance change the rows above do not account for
    admin        one row per admin event: the action, the address it applies to, and who sent it
    status       one row per token moved: whether it is paused, and whether the issuer has
                 blacklisted or frozen the wallet, at the window's last block

Token supply report (--supply-tokens), for each token contract given:
  - every mint and burn of the token in the window, whoever it involved, including the USDT Issue,
    Redeem, and DestroyedBlackFunds events, which change the supply with no Transfer event
  - every admin event of the token contract: ownership and proxy admin changes, implementation
    upgrades, pauses, blacklists, and freezes
  JSON Lines rows:
    supply       one row per mint, burn, or sent_to_zero, with the account minted to or burnt from
    admin        as above
    status       whether the token is paused, and its owner(), at the window's last block

Admin events are the ones these contracts use: OpenZeppelin Ownable and Pausable, EIP-1967 proxies,
USDC (Blacklisted, Pause), USDT (AddedBlackList, Pause), and Paxos tokens such as USDP and PYUSD
(AddressFrozen, FreezeAddress, FrozenAddressWiped), and Tether's newer contracts such as Avalanche USDt
(BlockPlaced, BlockReleased). None of them moves tokens. A contract that logs
OwnershipTransferred without indexing it (USDC's own Ownable) is only caught by the supply report.

Some tokens (USDT, WETH) keep tokens sent to the zero address as that address's balance, so there a
Transfer to it moves tokens without burning them. Those rows come out as kind sent_to_zero, judged by
the zero address's balance (see sent_to_zero_blocks()), and are left out of the mint and burn totals.

Every row carries its block hash. Token rows also carry the log index and native-value rows the
trace address, so each row points at one exact place on chain. Amounts in base units (wei, token
units) are strings, since they often exceed 2^53.

Stderr starts with the run's chain, block range, and block hashes. The wallet report then prints a
reconciliation per asset (the wallet's balance change over the window against the transfers and
fees found), the nonce change against the sent transactions found, and mint and burn totals per
token. The supply report prints each token's mint and burn totals against its totalSupply change.

ETH that contracts send the wallet (swaps, refunds, unwraps) moves in internal calls that emit no
log. The script traces the wallet's contract calls with debug_traceTransaction (callTracer), then
reconciles the native balance block by block and traces a whole block with
debug_traceBlockByNumber when its transactions do not explain the change. Without the debug API
those blocks come out as unexplained rows.

The balance search assumes the wallet's native balance only rises between its own transactions,
which holds for a plain EOA. A contract or EIP-7702 wallet can move value in calls others make, so
for those the script also traces every transaction in which the wallet's code emitted an event,
and the native reconciliation shows whether anything is still missing. Rebasing tokens (stETH,
aTokens) change balances without Transfer events and show as reconciliation mismatches, as do USDT
Issue and Redeem in the wallet report, which only move the USDT owner's own balance. On Celo the
native coin is also an ERC-20 (the CELO token contract, NATIVE_TOKEN): its Transfer events move the
native balance itself, so they come out as native rows with via log and count toward the native
reconciliation; native value sent in a call logs no such event.

On Kaia a transaction can name a fee payer, which pays all of its fee or the share its fee ratio sets,
the sender paying the rest. The eth namespace returns Kaia's own transaction types as legacy
transactions without their fee payer, so the script also reads each block it examines with
kaia_getBlockByNumber. A wallet that pays others' fees loses KAIA in blocks where it sent nothing; the
balance search finds those blocks, as it does for a contract wallet, and the transactions it paid for
come out as fee rows with discovered_by fee_payer. As there, a rise and an equal fall between two reads
of the search hide each other, and the native reconciliation shows it.

How much of a fee is burnt depends on each chain's rules, so the burnt part is only computed on
Ethereum, where the base fee (EIP-1559) and the blob fee (EIP-4844) are burnt. Elsewhere it is null.

Usage
  export QN_EVM_URL=https://<name>.quiknode.pro/<token>/
  python evm-report.py --address 0x... [--start ISO] [--end ISO]
  python evm-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO]

Needs an archive endpoint, since balances and nonces are read at past blocks, and the debug API
for internal value transfers.
"""
import argparse
import functools
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import requests

DEFAULT_START = "2026-01-01T00:00:00Z"
SOURCE = "Quicknode EVM RPC"
ZERO = "0x" + "0" * 40
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TRANSFER_SINGLE = "0xc3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62"
TRANSFER_BATCH = "0x4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb"
DEPOSIT = "0xe1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c"     # WETH9 Deposit(address indexed dst, uint wad)
WITHDRAWAL = "0x7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65"  # WETH9 Withdrawal(address indexed src, uint wad)
ISSUE = "0xcb8241adb0c3fdb35b70c24ce35c5eb0c17af7431c99f827d44a445ca624176a"       # USDT Issue(uint amount): minted to the owner
REDEEM = "0x702d5967f45f6513a38ffc42d6ba9bf230bd40e8f53b16363c7eb4fd2deb9a44"      # USDT Redeem(uint amount): burnt from the owner
DESTROYED = "0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6"   # USDT DestroyedBlackFunds(address _blackListedUser, uint _balance)
EVENTS = {TRANSFER: "Transfer", TRANSFER_SINGLE: "TransferSingle", TRANSFER_BATCH: "TransferBatch",
          DEPOSIT: "Deposit", WITHDRAWAL: "Withdrawal", ISSUE: "Issue", REDEEM: "Redeem",
          DESTROYED: "DestroyedBlackFunds"}

# Admin events: (event name, action). The address they apply to is their first address argument,
# indexed or not; ownership and admin changes carry the previous address first and the new one second.
OWNERSHIP = "0x8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0"          # OwnershipTransferred(address previousOwner, address newOwner)
ADMIN_CHANGED = "0x7e644d79422f17c01e4894b5f4f588d331ebfa28653d42ae832dc59e38c9798f"      # EIP-1967 AdminChanged(address previousAdmin, address newAdmin)
UPGRADED = "0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b"           # EIP-1967 Upgraded(address indexed implementation)
PAUSED = "0x62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258"             # OpenZeppelin Paused(address account)
UNPAUSED = "0x5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa"           # OpenZeppelin Unpaused(address account)
PAUSE = "0x6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625"              # Pause() (USDC, USDT, Paxos)
UNPAUSE = "0x7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33"            # Unpause()
BLACKLISTED = "0xffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855"        # USDC Blacklisted(address indexed _account)
UNBLACKLISTED = "0x117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e"      # USDC UnBlacklisted(address indexed _account)
ADDED_BLACKLIST = "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc"    # USDT AddedBlackList(address _user), not indexed
REMOVED_BLACKLIST = "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c"  # USDT RemovedBlackList(address _user), not indexed
FROZEN = "0x90811a8edd3b3c17eeaefffc17f639cc69145d41a359c9843994dc2538203690"             # Paxos V1 AddressFrozen(address indexed addr)
UNFROZEN = "0xc3776b472ebf54114339eec9e4dc924e7ce307a97f5c1ee72b6d474e6e5e8b7c"           # Paxos V1 AddressUnfrozen(address indexed addr)
FREEZE = "0x1aa660498c83ea285bc55e4cfc00afcaa7120798db87b74f3c0d7c6e001bc392"             # Paxos V2 FreezeAddress(address indexed addr)
UNFREEZE = "0x150465b020dfc06a59269da94ed66db9b65a516cf4fdd5f583b0f12752339bbe"           # Paxos V2 UnfreezeAddress(address indexed addr)
WIPED = "0xfc5960f1c5a5d2b60f031bf534af053b1bf7d9881989afaeb8b1d164db23aede"              # Paxos FrozenAddressWiped(address indexed addr); the burn is a Transfer to the zero address
BLOCK_PLACED = "0x406bbf2d8d145125adf1198d2cf8a67c66cc4bb0ab01c37dccd4f7c0aae1e7c7"    # Tether's newer contracts (Avalanche USDt) BlockPlaced(address _user)
BLOCK_RELEASED = "0x665918c9e02eb2fd85acca3969cb054fc84c138e60ec4af22ab6ef2fd4c93c27"  # BlockReleased(address _user)
ADMIN_EVENTS = {OWNERSHIP: ("OwnershipTransferred", "ownership_transferred"),
                ADMIN_CHANGED: ("AdminChanged", "proxy_admin_changed"),
                UPGRADED: ("Upgraded", "implementation_upgraded"),
                PAUSED: ("Paused", "paused"), UNPAUSED: ("Unpaused", "unpaused"),
                PAUSE: ("Pause", "paused"), UNPAUSE: ("Unpause", "unpaused"),
                BLACKLISTED: ("Blacklisted", "blacklisted"), UNBLACKLISTED: ("UnBlacklisted", "unblacklisted"),
                ADDED_BLACKLIST: ("AddedBlackList", "blacklisted"), REMOVED_BLACKLIST: ("RemovedBlackList", "unblacklisted"),
                FROZEN: ("AddressFrozen", "frozen"), UNFROZEN: ("AddressUnfrozen", "unfrozen"),
                FREEZE: ("FreezeAddress", "frozen"), UNFREEZE: ("UnfreezeAddress", "unfrozen"),
                WIPED: ("FrozenAddressWiped", "frozen_funds_wiped"),
                BLOCK_PLACED: ("BlockPlaced", "blacklisted"), BLOCK_RELEASED: ("BlockReleased", "unblacklisted")}
PAUSE_EVENTS = [PAUSED, UNPAUSED, PAUSE, UNPAUSE]
HOLDER_EVENTS = [BLACKLISTED, UNBLACKLISTED, FROZEN, UNFROZEN, FREEZE, UNFREEZE, WIPED]  # holder indexed as topic 1
# View functions for the issuer's blacklist or freeze flag: isBlacklisted (USDC), isBlackListed (USDT), isFrozen (Paxos),
# isBlocked (Tether's newer contracts, such as Avalanche USDt)
HOLDER_FLAGS = ("0xfe575a87", "0xe47d6060", "0xe5839836", "0xfbac3951")
PAUSED_FLAG = "0x5c975abb"  # paused()

ETHEREUM = 1
CHAINS = {1: ("ethereum", "ETH"), 43114: ("avalanche", "AVAX"), 42220: ("celo", "CELO"), 8217: ("kaia", "KAIA")}
WRAPPED = {1: "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2", 43114: "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7",
           8217: "0x19aac5f612f524b754ca7e7c41cbfa2e981a4432"}
# A native coin that is also an ERC-20: its token contract's Transfer events move the native balance itself.
NATIVE_TOKEN = {42220: "0x471ece3750da237f93b8e339c536989b8978a438"}  # Celo
# Chains where a fee payer can pay all or part of another sender's fee.
FEE_DELEGATION = {8217}  # Kaia
# Symbols that address-poisoning tokens copy, and the one contract each belongs to.
KNOWN_TOKENS = {1: {"USDC": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "USDT": "0xdac17f958d2ee523a2206206994597c13d831ec7",
                    "WETH": "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2", "DAI": "0x6b175474e89094c44da98b954eedeac495271d0f",
                    "WBTC": "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599", "EURC": "0x1abaea1f7c830bd89acc67ec4af516284b1bc33c"},
                43114: {"USDC": "0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e", "USDT": "0x9702230a8ea53601f5cd2dc00fdbc13d4df4a8c7",
                        "WAVAX": "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7"},
                42220: {"CELO": "0x471ece3750da237f93b8e339c536989b8978a438", "USDC": "0xceba9300f2b948710d2653dd7b07f33a8b32118c",
                        "USDT": "0x48065fbbe25f71c9282ddf5e1cd6d6a887483d5e", "USDM": "0x765de816845861e75a25fca122bb6898b8b1282a"},
                8217: {"USDT": "0xd077a400968890eacc75cdc901f0356c943e4fdb", "WKLAY": "0x19aac5f612f524b754ca7e7c41cbfa2e981a4432",
                       "WKAIA": "0x19aac5f612f524b754ca7e7c41cbfa2e981a4432", "KLAY": "native"}}  # Kaia was Klaytn
WITHDRAWALS_LAST = 10 ** 9  # sort key: withdrawals are applied after a block's transactions
# Celo charges a fee paid in a fee currency (CIP-64) with a Transfer of the token to this address before the
# transaction runs, and refunds the unused part with a Transfer back after it.
FEE_CURRENCY_ACCOUNT = "0x000000000000000000000000000000000ce106a5"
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


def evm_url():
    url = os.environ.get("QN_EVM_URL", "").strip().removeprefix("curl ").strip().strip("'\"")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_EVM_URL to your Quicknode EVM endpoint URL (starting with https://).")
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


def num(value):
    return int(value, 16) if value and value != "0x" else 0


def addr(a):
    return a.lower()


def topic(a):
    return "0x" + addr(a)[2:].rjust(64, "0")


def topic_addr(t):
    return "0x" + t[-40:]


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def split(lo, hi, parts):
    """(lo, hi] cut into about `parts` consecutive ranges that share their ends."""
    step = max(1, -(-(hi - lo) // max(1, parts)))
    return [(a, min(a + step, hi)) for a in range(lo, hi, step)]


def decode_string(data):
    """An ABI string return value, or a bytes32 one (older tokens such as MKR)."""
    raw = bytes.fromhex(data[2:]) if data and len(data) > 2 else b""
    if len(raw) >= 64 and int.from_bytes(raw[:32], "big") == 32:
        raw = raw[64:64 + int.from_bytes(raw[32:64], "big")]
    return raw.rstrip(b"\0").decode("utf-8", "replace") or None


def unique(pages):
    """The logs in pages of eth_getLogs results, once each, without logs removed by a reorg."""
    logs = {}
    for page in pages:
        for log in page:
            if not log.get("removed"):
                logs[(log["transactionHash"], num(log["logIndex"]))] = log  # overlapping filters can return a log twice
    return list(logs.values())


def symbol_flags(symbol, asset, chain_id, native):
    """Signs that a token's symbol imitates another asset's: characters outside printable ASCII (zero-width
    and hair spaces, look-alike letters), or the symbol of a well-known token on a different contract.
    A token on the chain's KNOWN_TOKENS list is the genuine one and is never flagged (Celo's Tether is USD₮)."""
    if not symbol or asset in KNOWN_TOKENS.get(chain_id, {}).values():
        return []
    flags = ["non_ascii"] if any(not c.isascii() or not c.isprintable() for c in symbol) else []
    # Tether's sign reads as T, so a copied USD₮ compares as USDT.
    folded = re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFKC", symbol).upper().replace("₮", "T"))
    known = {native.upper(): "native", **KNOWN_TOKENS.get(chain_id, {})}  # a chain may list its native token's ERC-20 (Celo)
    if folded in known and known[folded] != asset:
        flags.append(f"imitates_{folded}")
    return flags


# ---------- chain reads ----------

@functools.lru_cache(maxsize=None)
def header(url, n):
    return rpc(url, "eth_getBlockByNumber", hex(n), False)


@functools.lru_cache(maxsize=None)
def transaction(url, tx_hash):
    return rpc(url, "eth_getTransactionByHash", tx_hash)


@functools.lru_cache(maxsize=None)
def fee_payers(url, n):
    """Kaia: {tx hash: (fee payer, its share of the fee in percent)} for the fee-delegated transactions in block n.

    The eth namespace returns Kaia's own transaction types as legacy transactions without their fee payer, so this
    reads the block through the kaia namespace. A transaction without a fee ratio leaves the fee payer all of the fee.
    """
    found = {}
    for tx in rpc(url, "kaia_getBlockByNumber", hex(n), True)["transactions"]:
        payer, ratio = addr(tx.get("feePayer") or ZERO), tx.get("feeRatio")
        if payer != ZERO:
            found[tx["hash"]] = (payer, 100 if ratio is None else int(ratio, 16) if isinstance(ratio, str) else int(ratio))
    return found


def head_block(url):
    """The latest finalized block and "finalized", or the latest block and "latest" where the chain has no finalized tag."""
    try:
        blk = rpc(url, "eth_getBlockByNumber", "finalized", False)
    except (RpcError, requests.HTTPError):
        blk = None
    if blk:
        return num(blk["number"]), "finalized"
    return num(rpc(url, "eth_blockNumber")), "latest"


def block_at(url, unix_ts):
    """First block with a timestamp at or after unix_ts (binary search on block timestamps)."""
    lo, hi = 0, num(rpc(url, "eth_blockNumber"))
    while lo < hi:
        mid = (lo + hi) // 2
        if num(header(url, mid)["timestamp"]) < unix_ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


@functools.lru_cache(maxsize=None)
def nonce(url, wallet, n):
    return num(rpc(url, "eth_getTransactionCount", wallet, hex(n)))


@functools.lru_cache(maxsize=None)
def balance(url, wallet, n):
    return num(rpc(url, "eth_getBalance", wallet, hex(n)))


def changes_in(read, lo, hi):
    """Blocks b in (lo, hi] where read(b) differs from read(b - 1), for a read that only rises over the range.

    Equal values at both ends mean no change in between, and any difference is narrowed down by halving.
    The nonce always qualifies; the native balance does between the wallet's own sends (see report()).
    """
    found, stack = [], [(lo, read(lo), hi, read(hi))]
    while stack:
        lo, vlo, hi, vhi = stack.pop()
        if vlo == vhi:
            continue
        if hi - lo == 1:
            found.append(hi)
            continue
        mid = (lo + hi) // 2
        vmid = read(mid)
        stack += [(lo, vlo, mid, vmid), (mid, vmid, hi, vhi)]
    return found


def get_logs(url, lo, hi, **criteria):
    """Logs matching criteria (topics, address) in blocks [lo, hi], halving the range when the endpoint refuses it."""
    try:
        return rpc(url, "eth_getLogs", {"fromBlock": hex(lo), "toBlock": hex(hi), **criteria})
    except (RpcError, requests.HTTPError):
        if lo == hi:
            raise
        mid = (lo + hi) // 2
        return get_logs(url, lo, mid, **criteria) + get_logs(url, mid + 1, hi, **criteria)


def chunks(start_b, end_b, chunk):
    return [(a, min(a + chunk - 1, end_b)) for a in range(start_b, end_b + 1, chunk)]


def logs_matching(pool, url, filters, start_b, end_b, chunk):
    """Every log matching any of the filters (eth_getLogs criteria) in blocks [start_b, end_b], once each."""
    jobs = [(lo, hi, f) for lo, hi in chunks(start_b, end_b, chunk) for f in filters]
    return unique(pool.map(lambda job: get_logs(url, job[0], job[1], **job[2]), jobs))


def token_logs(pool, url, wallet, start_b, end_b, chunk):
    """Every token log naming the wallet as sender or recipient in blocks [start_b, end_b].

    DestroyedBlackFunds names its holder in the log data, which eth_getLogs cannot filter on, so those
    logs come back for every holder and the caller keeps the wallet's own.
    """
    w = topic(wallet)
    return logs_matching(pool, url, [
        {"topics": [[TRANSFER, DEPOSIT, WITHDRAWAL], w]},                 # ERC-20/721 sent, wrap, unwrap
        {"topics": [TRANSFER, None, w]},                                  # ERC-20/721 received
        {"topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, w]},         # ERC-1155 sent
        {"topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, None, w]},   # ERC-1155 received
        {"topics": [DESTROYED]},                                          # USDT blacklisted funds destroyed
    ], start_b, end_b, chunk)


def wallet_event_logs(pool, url, wallet, start_b, end_b, chunk):
    """Every log the wallet's own code emitted in blocks [start_b, end_b] (contract and EIP-7702 wallets)."""
    return logs_matching(pool, url, [{"address": wallet}], start_b, end_b, chunk)


def wallet_admin_logs(pool, url, wallet, assets, start_b, end_b, chunk):
    """Admin logs about the wallet in blocks [start_b, end_b], wherever emitted, and pauses of the given tokens.

    USDT names the account it blacklists in the log data, which eth_getLogs cannot filter on, so those logs
    come back for every account and only the wallet's own are kept.
    """
    w = topic(wallet)
    logs = logs_matching(pool, url, [
        {"topics": [HOLDER_EVENTS, w]},                          # blacklisted, frozen, or wiped (USDC, Paxos)
        {"topics": [OWNERSHIP, w]},                              # the wallet handed over ownership
        {"topics": [OWNERSHIP, None, w]},                        # the wallet was made owner
        {"topics": [[ADDED_BLACKLIST, REMOVED_BLACKLIST, BLOCK_PLACED, BLOCK_RELEASED]]},  # USDT blacklisted or removed, Tether blocked or released
        *({"address": asset, "topics": [PAUSE_EVENTS]} for asset in assets),
    ], start_b, end_b, chunk)
    kept = []
    for log in logs:
        _, action, subject, previous = admin_event(log)
        if action in ("paused", "unpaused") or wallet in (subject, previous):
            kept.append(log)
    return kept


def supply_logs(pool, url, token, start_b, end_b, chunk, wrapped):
    """Every log of the token contract that mints or burns it in blocks [start_b, end_b]."""
    z = topic(ZERO)
    filters = [{"address": token, "topics": [TRANSFER, z]},                                       # ERC-20/721 minted
               {"address": token, "topics": [TRANSFER, None, z]},                                 # ERC-20/721 burnt
               {"address": token, "topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, z]},        # ERC-1155 minted
               {"address": token, "topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, None, z]},  # ERC-1155 burnt
               {"address": token, "topics": [[ISSUE, REDEEM, DESTROYED]]}]                        # USDT issue, redeem, destroyed funds
    if token in wrapped:
        filters.append({"address": token, "topics": [[DEPOSIT, WITHDRAWAL]]})                     # wrap and unwrap
    return logs_matching(pool, url, filters, start_b, end_b, chunk)


def trace_tx(url, tx_hash):
    try:
        return rpc(url, "debug_traceTransaction", tx_hash, {"tracer": "callTracer"})
    except (RpcError, requests.HTTPError):
        return None


def trace_block(url, n, hashes):
    """callTracer frames for each transaction in block n, keyed by hash; None without the debug API."""
    try:
        out = rpc(url, "debug_traceBlockByNumber", hex(n), {"tracer": "callTracer"})
    except (RpcError, requests.HTTPError):
        return None
    return {item.get("txHash") or h: item.get("result", item) for item, h in zip(out, hashes)}


def call_uint(url, asset, data, block):
    """A uint256 view call, or None where the contract reverts or returns nothing."""
    try:
        out = rpc(url, "eth_call", {"to": asset, "data": data}, block)
    except (RpcError, requests.HTTPError):
        return None
    return num(out[:66]) if out and len(out) >= 66 else None


@functools.lru_cache(maxsize=None)
def token_info(url, asset):
    """Symbol and decimals from the token contract; tokens without them stay unscaled."""
    try:
        symbol = decode_string(rpc(url, "eth_call", {"to": asset, "data": "0x95d89b41"}, "latest"))
    except (RpcError, requests.HTTPError):
        symbol = None
    return symbol, call_uint(url, asset, "0x313ce567", "latest")


def token_balance(url, asset, wallet, n, token_id=None):
    """balanceOf(wallet), or the ERC-1155 balanceOf(wallet, token_id), at block n."""
    data = "0x70a08231" + topic(wallet)[2:] if token_id is None else "0x00fdd58e" + topic(wallet)[2:] + format(token_id, "064x")
    return call_uint(url, asset, data, hex(n))


def token_supply(url, asset, n):
    return call_uint(url, asset, "0x18160ddd", hex(n))


@functools.lru_cache(maxsize=None)
def token_owner(url, asset, n):
    """owner() of the token contract at block n, or None where it has none."""
    value = call_uint(url, asset, "0x8da5cb5b", hex(n))
    return None if value is None else "0x" + format(value, "040x")


def token_paused(url, asset, n):
    """paused() of the token contract at block n, or None where it has none."""
    value = call_uint(url, asset, PAUSED_FLAG, hex(n))
    return None if value is None else bool(value)


def holder_frozen(url, asset, holder, n):
    """The issuer's blacklist or freeze flag for holder at block n, or None where the token has none of the known ones."""
    for selector in HOLDER_FLAGS:
        value = call_uint(url, asset, selector + topic(holder)[2:], hex(n))
        if value is not None:
            return bool(value)
    return None


def sent_to_zero_blocks(pool, url, asset, blocks, start_b, end_b):
    """The blocks among `blocks` where the token's Transfers to the zero address moved tokens there rather than burning them.

    Most tokens burn on a Transfer to the zero address or refuse one, but some (USDT, WETH) credit the
    zero address like any other holder, which leaves the supply unchanged. Where the zero address's
    balance is the same at both ends of the window, every such Transfer was a burn. Otherwise a block
    counts as sent where the zero address's balance rose by exactly what all the block's Transfers sent it.
    """
    if token_balance(url, asset, ZERO, end_b) == token_balance(url, asset, ZERO, start_b - 1):
        return set()

    def sent(n):
        logs = unique([get_logs(url, n, n, address=asset, topics=[TRANSFER, None, topic(ZERO)])])
        total = sum(amount for log in logs for frm, _, _, amount, standard in log_moves(log, set())[1]
                    if standard == "erc20" and frm != ZERO)
        before, after = token_balance(url, asset, ZERO, n - 1), token_balance(url, asset, ZERO, n)
        return None not in (before, after) and after - before == total

    blocks = sorted(blocks)
    return {n for n, is_sent in zip(blocks, pool.map(sent, blocks)) if is_sent}


# ---------- legs ----------

def call_legs(frame, wallet, path=()):
    """(direction, counterparty, value, via, trace_address) for native value moved to or from the wallet in a callTracer frame tree.

    trace_address lists the child call indexes from the transaction's top call down to the frame.
    A reverted frame moves nothing, and neither do the frames under it.
    """
    if frame.get("error"):
        return []
    legs = []
    value = num(frame.get("value"))
    if value and frame.get("type") in ("CALL", "CREATE", "CREATE2", "SELFDESTRUCT"):
        frm, to = addr(frame.get("from") or ""), addr(frame.get("to") or "")
        via = "internal_call" if path else "call"
        if to == wallet:
            legs.append(("in", frm, value, via, list(path)))
        if frm == wallet:
            legs.append(("out", to, value, via, list(path)))
    for i, child in enumerate(frame.get("calls") or []):
        legs += call_legs(child, wallet, path + (i,))
    return legs


def top_legs(tx, receipt, wallet):
    """The transaction's own value transfer, for plain transfers and when no trace is available."""
    value = num(tx["value"])
    if not value or num(receipt["status"]) != 1:
        return []
    frm, to = addr(tx["from"]), addr(tx.get("to") or receipt.get("contractAddress") or "")
    return [("in", frm, value, "call", [])] * (to == wallet) + [("out", to, value, "call", [])] * (frm == wallet)


def log_words(data):
    return [int(data[2 + 64 * i:66 + 64 * i], 16) for i in range((len(data) - 2) // 64)]


def log_moves(log, wrapped):
    """The event name and (from, to, token_id, amount, standard) for each movement a token log records.

    USDT Issue and Redeem move the contract owner's balance, which the log does not name, so that side
    of their movement is None; supply_report() reads it from the contract.
    """
    t, asset = log["topics"], addr(log["address"])
    if not t:
        return None, []
    words = log_words(log["data"])
    if t[0] == TRANSFER and len(t) == 3 and words:
        moves = [(topic_addr(t[1]), topic_addr(t[2]), None, words[0], "erc20")]
    elif t[0] == TRANSFER and len(t) == 4:
        moves = [(topic_addr(t[1]), topic_addr(t[2]), int(t[3], 16), 1, "erc721")]
    elif t[0] == TRANSFER_SINGLE and len(t) == 4 and len(words) >= 2:
        moves = [(topic_addr(t[2]), topic_addr(t[3]), words[0], words[1], "erc1155")]
    elif t[0] == TRANSFER_BATCH and len(t) == 4 and len(words) >= 2:
        ids_at, values_at = words[0] // 32, words[1] // 32
        ids = words[ids_at + 1:ids_at + 1 + words[ids_at]]
        values = words[values_at + 1:values_at + 1 + words[values_at]]
        moves = [(topic_addr(t[2]), topic_addr(t[3]), i, v, "erc1155") for i, v in zip(ids, values)]
    elif t[0] in (DEPOSIT, WITHDRAWAL) and len(t) == 2 and asset in wrapped and words:
        # Wrapping mints the token to the depositor and unwrapping burns it, with no Transfer event.
        holder = topic_addr(t[1])
        moves = [(ZERO, holder, None, words[0], "erc20") if t[0] == DEPOSIT else (holder, ZERO, None, words[0], "erc20")]
    elif t[0] in (ISSUE, REDEEM) and len(t) == 1 and words:
        # USDT issues to and redeems from its owner with no Transfer event.
        moves = [(ZERO, None, None, words[0], "erc20") if t[0] == ISSUE else (None, ZERO, None, words[0], "erc20")]
    elif t[0] == DESTROYED and len(t) == 1 and len(words) >= 2:
        # USDT empties a blacklisted holder with no Transfer event.
        moves = [("0x" + format(words[0], "040x"), ZERO, None, words[1], "erc20")]
    else:
        moves = []
    return EVENTS.get(t[0]), moves


def move_kind(frm, to):
    """"burn", "mint", or None for a movement between two holders.

    A movement to the zero address is a burn even when it comes from it: USDT's DestroyedBlackFunds can
    empty the zero address itself, which holds every USDT ever sent there.
    """
    return "burn" if to == ZERO else "mint" if frm == ZERO else None


def log_legs(log, wallet, wrapped):
    """(direction, kind, asset, standard, token_id, amount, counterparty, event) for each side of a token log the wallet is on."""
    event, moves = log_moves(log, wrapped)
    asset = addr(log["address"])
    legs = []
    for frm, to, token_id, amount, standard in moves:
        kind = move_kind(frm, to) or "transfer"
        if to == wallet:
            legs.append(("in", kind, asset, standard, token_id, amount, frm, event))
        if frm == wallet:
            legs.append(("out", kind, asset, standard, token_id, amount, to, event))
    return legs


def admin_event(log):
    """(event, action, subject, previous) for an admin log, or Nones for any other log.

    subject is the address the action applies to: the account blacklisted or frozen, or the new owner,
    proxy admin, or implementation. previous is the old owner or proxy admin. Their addresses can sit in
    the topics or the data, depending on whether the contract indexed them.
    """
    t = log["topics"]
    if not t or t[0] not in ADMIN_EVENTS:
        return None, None, None, None
    event, action = ADMIN_EVENTS[t[0]]
    addresses = [topic_addr(x) for x in t[1:]] + ["0x" + format(w, "064x")[-40:] for w in log_words(log["data"])]
    if action in ("paused", "unpaused"):
        return event, action, None, None
    if action in ("ownership_transferred", "proxy_admin_changed"):
        return event, action, addresses[1] if len(addresses) > 1 else None, addresses[0] if addresses else None
    return event, action, addresses[0] if addresses else None, None


# ---------- rows ----------

def fee_parts(tx, receipt, head, eth_burn):
    gas_used = num(receipt["gasUsed"])
    price = num(receipt.get("effectiveGasPrice") or tx.get("gasPrice"))
    base_fee = num(head.get("baseFeePerGas"))
    blob = num(receipt.get("blobGasUsed")) * num(receipt.get("blobGasPrice"))
    l1 = num(receipt.get("l1Fee"))  # L2 receipts only
    return {"fee_wei": gas_used * price + blob + l1, "gas_used": gas_used, "effective_gas_price": price,
            "base_fee_per_gas": base_fee, "burnt_wei": gas_used * base_fee + blob if eth_burn else None,
            "priority_wei": gas_used * (price - base_fee), "blob_fee_wei": blob, "l1_fee_wei": l1,
            "tx_type": num(tx.get("type")), "fee_currency": tx.get("feeCurrency")}


def fee_row(tx, receipt, head, base, native, eth_burn):
    parts = fee_parts(tx, receipt, head, eth_burn)
    detail = {k: str(v) if k.endswith("_wei") and v is not None else v for k, v in parts.items() if k != "fee_wei"}
    return {"record": "fee", **base, "payer": addr(tx["from"]), "fee_wei": str(parts["fee_wei"]),
            "fee": scaled(parts["fee_wei"], 18), "fee_symbol": native if not parts["fee_currency"] else None,
            "fee_detail": detail}


@functools.lru_cache(maxsize=None)
def fee_token_of(url, currency):
    """The token a Celo fee currency charges: the token behind an adapter (getAdaptedToken(), used for tokens
    with fewer than 18 decimals such as USDT and USDC), else the fee currency itself."""
    try:
        selector = rpc(url, "web3_sha3", "0x" + b"getAdaptedToken()".hex())[:10]
    except (RpcError, requests.HTTPError):
        return currency
    value = call_uint(url, currency, selector, "latest")
    return "0x" + format(value, "040x") if value else currency


def add_fee_token(url, fee, tx_rows, native):
    """Adds what the fee was paid in and how much: fee_token, fee_token_symbol, fee_token_amount_base_units,
    and fee_token_amount.

    A native fee is fee_wei of the native coin. A Celo fee currency charges a token, and the exact amount is the
    Transfer to FEE_CURRENCY_ACCOUNT before the transaction ran less the refund after it (fee_charge and
    fee_refund rows). Those Transfers are among the wallet's rows only where the wallet paid the fee, so
    elsewhere the amount is null; fee_wei is then in the fee currency's own units (18 decimals for an adapter).
    """
    currency = fee["fee_detail"]["fee_currency"]
    if not currency:
        fee.update(fee_token="native", fee_token_symbol=native,
                   fee_token_amount_base_units=fee["fee_wei"], fee_token_amount=fee["fee"])
        return
    token = fee_token_of(url, addr(currency))
    moves = [r for r in tx_rows if r.get("kind") in ("fee_charge", "fee_refund") and r["asset"] == token]
    amount = (sum(int(r["amount_base_units"]) * (1 if r["kind"] == "fee_charge" else -1) for r in moves)
              if moves else None)
    symbol, decimals = token_info(url, token)
    fee.update(fee_token=token, fee_token_symbol=symbol,
               fee_token_amount_base_units=None if amount is None else str(amount),
               fee_token_amount=None if amount is None else scaled(amount, decimals))


def fee_split(url, chain_id, tx, receipt):
    """(fee payer, fee ratio, wei the fee payer paid) for a Kaia fee-delegated transaction, else None.

    Kaia charges the gas limit at the effective gas price before the transaction runs and returns the unused gas after
    it, splitting each by the fee ratio with the fee payer's part rounded down. The fee payer's part of the fee is its
    part of the charge less its part of the return.
    """
    if chain_id not in FEE_DELEGATION:
        return None
    found = fee_payers(url, num(tx["blockNumber"])).get(tx["hash"])
    if not found:
        return None
    payer, ratio = found
    price = num(receipt.get("effectiveGasPrice") or tx.get("gasPrice"))
    limit, used = num(tx["gas"]), num(receipt["gasUsed"])
    return payer, ratio, limit * price * ratio // 100 - (limit - used) * price * ratio // 100


def paid_by(wallet, sender, fee_wei, split):
    """The part of fee_wei the wallet paid: as the sender, all of it less any part a Kaia fee payer paid (split, from
    fee_split()); as the fee payer, its part."""
    payer, _, payer_wei = split or (None, None, 0)
    return (fee_wei - payer_wei if sender == wallet else 0) + (payer_wei if payer == wallet else 0)


def add_fee_payer(fee, split):
    """Adds how a Kaia fee payer and the sender split the fee: fee_payer, fee_payer_ratio, fee_payer_wei, and
    sender_fee_wei, all null where the sender paid it all. payer becomes the fee payer where it paid all of it."""
    payer, ratio, payer_wei = split or (None, None, None)
    fee.update(fee_payer=payer, fee_payer_ratio=ratio,
               fee_payer_wei=None if split is None else str(payer_wei),
               sender_fee_wei=None if split is None else str(int(fee["fee_wei"]) - payer_wei))
    if ratio == 100:
        fee["payer"] = payer


def tx_base(chain, tx, receipt, head, how):
    data = tx.get("input") or "0x"
    return {"chain": chain, "tx_hash": tx["hash"], "block_number": num(tx["blockNumber"]),
            "block_hash": tx["blockHash"], "timestamp_utc": iso(num(head["timestamp"])),
            "success": num(receipt["status"]) == 1, "sender": addr(tx["from"]),
            "to": addr(tx["to"]) if tx.get("to") else None, "method_id": data[:10] if len(data) >= 10 else None,
            "discovered_by": how, "source": SOURCE}


def admin_row(url, chain, log):
    """(position in block, row) for an admin log: what was done, to which address, and who sent the transaction."""
    event, action, subject, previous = admin_event(log)
    n, tx, contract = num(log["blockNumber"]), transaction(url, log["transactionHash"]), addr(log["address"])
    return num(tx["transactionIndex"]), {
        "record": "admin", "chain": chain, "tx_hash": log["transactionHash"], "block_number": n,
        "block_hash": log["blockHash"], "log_index": num(log["logIndex"]),
        "timestamp_utc": iso(num(header(url, n)["timestamp"])), "contract": contract,
        "symbol": token_info(url, contract)[0], "event": event, "action": action, "subject": subject,
        "previous": previous, "tx_from": addr(tx["from"]), "source": SOURCE}


def status_row(url, chain, asset, n, **status):
    return {"record": "status", "chain": chain, "block_number": n, "block_hash": header(url, n)["hash"],
            "timestamp_utc": iso(num(header(url, n)["timestamp"])), "asset": asset,
            "symbol": token_info(url, asset)[0], **status, "source": SOURCE}


def print_admin_summary(admin_rows):
    if admin_rows:
        counts = Counter(row["action"] for row in admin_rows)
        print(f"# admin: {len(admin_rows)} events: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())),
              file=sys.stderr)


# ---------- reports ----------

def window(url, start_iso, end_iso):
    """The chain and the run's blocks [start_b, end_b], ending at the latest finalized block by default."""
    chain_id = num(rpc(url, "eth_chainId"))
    chain, native = CHAINS.get(chain_id, (f"evm-{chain_id}", "native"))
    head, head_tag = head_block(url)
    start_b = block_at(url, to_unix(start_iso))
    end_b = block_at(url, to_unix(end_iso)) - 1 if end_iso else head
    if start_b > end_b:
        sys.exit(f"No blocks between {start_iso} and {end_iso or 'the ' + head_tag + ' block'}.")
    print(f"# run {datetime.now(timezone.utc).isoformat(timespec='seconds')}: {chain} (chain id {chain_id}), "
          f"blocks {start_b}..{end_b}, first block hash {header(url, start_b)['hash']}, "
          f"last block hash {header(url, end_b)['hash']}", file=sys.stderr)
    if head_tag == "latest":
        print("# warning: the endpoint has no finalized block tag, so the window's last blocks may still be "
              "reorganized", file=sys.stderr)
    elif end_b > head:
        print(f"# warning: the window runs past the finalized block {head}, so its last blocks may still be "
              "reorganized", file=sys.stderr)
    return chain_id, chain, native, start_b, end_b


def report(url, wallet, chain_id, chain, native, wrapped, start_b, end_b, workers, chunk):
    eth_burn = chain_id == ETHEREUM
    code = rpc(url, "eth_getCode", wallet, hex(end_b)).lower()
    has_code = code not in ("0x", "")
    delegated = code.startswith("0xef0100")
    failed_traces = []

    with ThreadPoolExecutor(workers) as pool:
        # Blocks where the wallet sent transactions: its nonce rose there.
        spans = split(start_b - 1, end_b, workers * 4)
        send_blocks = set().union(*pool.map(lambda s: changes_in(lambda b: nonce(url, wallet, b), *s), spans))

        # Blocks between the wallet's own sends where its native balance rose.
        bounds = [start_b - 1, *sorted(send_blocks)]
        spans = []
        for i, lo in enumerate(bounds):
            hi = bounds[i + 1] - 1 if i + 1 < len(bounds) else end_b
            spans += split(lo, hi, -(-(hi - lo) // 50_000))
        eth_blocks = set().union(*pool.map(lambda s: changes_in(lambda b: balance(url, wallet, b), *s), spans))
        eth_blocks -= send_blocks

        # Only the logs the wallet is on: DestroyedBlackFunds comes back for every blacklisted holder.
        logs = [log for log in token_logs(pool, url, wallet, start_b, end_b, chunk) if log_legs(log, wallet, wrapped)]

        # A contract or EIP-7702 wallet moves value in calls others make: take every transaction its code emitted an event in.
        own = wallet_event_logs(pool, url, wallet, start_b, end_b, chunk) if has_code else []
        own_blocks = {num(log["blockNumber"]) for log in own}

        # Full blocks wherever the native balance can have moved, to match their transactions to the wallet.
        scope = sorted(send_blocks | eth_blocks | own_blocks)
        blocks = dict(zip(scope, pool.map(lambda b: rpc(url, "eth_getBlockByNumber", hex(b), True), scope)))
        txs = {}
        for blk in blocks.values():
            for tx in blk["transactions"]:
                if addr(tx["from"]) == wallet:
                    txs[tx["hash"]] = (tx, "sent")
                elif addr(tx.get("to") or "") == wallet:
                    txs[tx["hash"]] = (tx, "balance_change")
        own_hashes = {log["transactionHash"] for log in own}
        for n in own_blocks:
            for tx in blocks[n]["transactions"]:
                if tx["hash"] in own_hashes and tx["hash"] not in txs:
                    txs[tx["hash"]] = (tx, "wallet_event")
        # On Kaia the wallet can pay others' fees as their fee payer, which the eth namespace does not show.
        if chain_id in FEE_DELEGATION:
            for n, payers in zip(scope, pool.map(lambda b: fee_payers(url, b), scope)):
                for tx in blocks[n]["transactions"]:
                    if tx["hash"] not in txs and payers.get(tx["hash"], (None,))[0] == wallet:
                        txs[tx["hash"]] = (tx, "fee_payer")
        log_only = sorted({log["transactionHash"] for log in logs} - set(txs))
        for tx in pool.map(lambda h: transaction(url, h), log_only):
            txs[tx["hash"]] = (tx, "token_log")
        hashes = list(txs)
        receipts = dict(zip(hashes, pool.map(lambda h: rpc(url, "eth_getTransactionReceipt", h), hashes)))

        def eth_legs(h):
            # Contract calls can move native value in internal calls, so trace them where it can matter.
            tx = txs[h][0]
            if (tx.get("input") or "0x") != "0x" and (num(tx["blockNumber"]) in blocks or has_code):
                frame = trace_tx(url, h)
                if frame is not None:
                    return call_legs(frame, wallet)
                failed_traces.append(h)
            return top_legs(tx, receipts[h], wallet)

        legs = dict(zip(hashes, pool.map(eth_legs, hashes)))

    # On Celo, CELO moved through its token contract logs a Transfer but shows no native value in the trace:
    # count those Transfers as native movements, and leave them out of the token rows.
    native_token = NATIVE_TOKEN.get(chain_id)
    log_native = defaultdict(list)  # tx hash -> (direction, counterparty, amount, log index)
    if native_token:
        for log in logs:
            if addr(log["address"]) == native_token:
                for d, _, _, _, _, amount, cp, _ in log_legs(log, wallet, wrapped):
                    log_native[log["transactionHash"]].append((d, cp, amount, num(log["logIndex"])))
        logs = [log for log in logs if addr(log["address"]) != native_token]

    by_block = defaultdict(list)
    for h, (tx, _) in txs.items():
        by_block[num(tx["blockNumber"])].append(h)

    def explained_in(n):
        """The wallet's native balance change in block n that the legs, fees, and withdrawals found account for."""
        total = sum(num(w["amount"]) * 10 ** 9 for w in blocks[n].get("withdrawals") or []
                    if addr(w["address"]) == wallet)
        for h in by_block[n]:
            tx = txs[h][0]
            total += sum(v if d == "in" else -v for d, _, v, *_ in legs[h])
            total += sum(a if d == "in" else -a for d, _, a, _ in log_native[h])
            if not tx.get("feeCurrency"):
                fee_wei = fee_parts(tx, receipts[h], header(url, n), eth_burn)["fee_wei"]
                total -= paid_by(wallet, addr(tx["from"]), fee_wei, fee_split(url, chain_id, tx, receipts[h]))
        return total

    # Reconcile the native balance block by block; trace the whole block where the transactions fall short.
    unexplained, traced = {}, 0
    for n in scope:
        delta = balance(url, wallet, n) - balance(url, wallet, n - 1)
        if explained_in(n) == delta:
            continue
        traced += 1
        block_txs = {tx["hash"]: tx for tx in blocks[n]["transactions"]}
        for h, frame in (trace_block(url, n, list(block_txs)) or {}).items():
            found = call_legs(frame, wallet)
            if found and h not in txs:
                txs[h] = (block_txs[h], "block_trace")
                receipts[h] = rpc(url, "eth_getTransactionReceipt", h)
                by_block[n].append(h)
            if h in txs:
                legs[h] = found
        if gap := delta - explained_in(n):
            unexplained[n] = gap

    token_by_tx = defaultdict(list)
    to_zero = defaultdict(set)  # asset -> blocks where the wallet made a Transfer to the zero address
    for log in sorted(logs, key=lambda log: num(log["logIndex"])):
        for leg in log_legs(log, wallet, wrapped):
            token_by_tx[log["transactionHash"]].append((*leg, num(log["logIndex"])))
            _, kind, asset, standard, _, _, _, event = leg
            if kind == "burn" and standard == "erc20" and event == "Transfer":
                to_zero[asset].add(num(log["blockNumber"]))
    assets = sorted({leg[2] for token_legs in token_by_tx.values() for leg in token_legs})
    with ThreadPoolExecutor(workers) as pool:
        sent_to_zero = {asset: sent_to_zero_blocks(pool, url, asset, ns, start_b, end_b) for asset, ns in to_zero.items()}
        admin = wallet_admin_logs(pool, url, wallet, assets, start_b, end_b, chunk)
        statuses = dict(zip(assets, pool.map(
            lambda a: (token_paused(url, a, end_b), holder_frozen(url, a, wallet, end_b)), assets)))

    rows = []  # (block, position in block, row)
    splits = {}  # tx hash -> fee_split(), on chains with fee delegation
    for h, (tx, how) in txs.items():
        receipt, n = receipts[h], num(tx["blockNumber"])
        head = header(url, n)
        base = tx_base(chain, tx, receipt, head, how)
        tx_rows = [{"record": "transfer", **base, "direction": d, "kind": "transfer", "asset": "native",
                    "standard": "native", "symbol": native, "token_id": None, "amount_base_units": str(v),
                    "amount": scaled(v, 18), "counterparty": cp, "via": via, "event": None,
                    "log_index": None, "trace_address": path}
                   for d, cp, v, via, path in legs[h]]
        tx_rows += [{"record": "transfer", **base, "direction": d, "kind": "transfer", "asset": "native",
                     "standard": "native", "symbol": native, "token_id": None, "amount_base_units": str(a),
                     "amount": scaled(a, 18), "counterparty": cp, "via": "log", "event": "Transfer",
                     "log_index": i, "trace_address": None, "token_contract": native_token}
                    for d, cp, a, i in log_native.get(h, [])]
        for d, kind, asset, standard, token_id, amount, cp, event, log_index in token_by_tx.get(h, []):
            if kind == "burn" and event == "Transfer" and n in sent_to_zero.get(asset, ()):
                kind = "sent_to_zero"
            if cp == FEE_CURRENCY_ACCOUNT and tx.get("feeCurrency") and addr(tx["from"]) == wallet:
                kind = "fee_charge" if d == "out" else "fee_refund"
            symbol, decimals = token_info(url, asset)
            tx_rows.append({"record": "transfer", **base, "direction": d, "kind": kind, "asset": asset,
                            "standard": standard, "symbol": symbol,
                            "token_id": str(token_id) if token_id is not None else None,
                            "amount_base_units": str(amount),
                            "amount": scaled(amount, decimals if standard == "erc20" else 0),
                            "counterparty": cp, "via": "log", "event": event,
                            "log_index": log_index, "trace_address": None})
        # A fee row for every transaction the wallet sent, moved value in, or paid the fee of as a Kaia fee payer,
        # and, for a contract wallet, every call into it (a Safe's executions, for example), whether or not value moved.
        called = has_code and (how == "wallet_event" or addr(tx.get("to") or "") == wallet)
        if tx_rows or how in ("sent", "fee_payer") or called:
            fee = fee_row(tx, receipt, head, base, native, eth_burn)
            add_fee_token(url, fee, tx_rows, native)
            if chain_id in FEE_DELEGATION:
                splits[h] = fee_split(url, chain_id, tx, receipt)
                add_fee_payer(fee, splits[h])
            tx_rows.append(fee)
            rows += [(n, num(tx["transactionIndex"]), row) for row in tx_rows]
    for n, blk in blocks.items():
        for w in blk.get("withdrawals") or []:
            if addr(w["address"]) == wallet:
                amount = num(w["amount"]) * 10 ** 9
                rows.append((n, WITHDRAWALS_LAST, {
                    "record": "transfer", "chain": chain, "tx_hash": None, "block_number": n,
                    "block_hash": blk["hash"], "timestamp_utc": iso(num(blk["timestamp"])), "success": True,
                    "sender": None, "to": wallet, "method_id": None, "discovered_by": "balance_change",
                    "source": SOURCE, "direction": "in", "kind": "withdrawal", "asset": "native",
                    "standard": "native", "symbol": native, "token_id": None, "amount_base_units": str(amount),
                    "amount": scaled(amount, 18), "counterparty": None, "via": "beacon_withdrawal", "event": None,
                    "log_index": None, "trace_address": None, "withdrawal_index": num(w["index"])}))
    for n, gap in unexplained.items():
        rows.append((n, WITHDRAWALS_LAST + 1, {
            "record": "unexplained", "chain": chain, "block_number": n, "block_hash": blocks[n]["hash"],
            "timestamp_utc": iso(num(blocks[n]["timestamp"])), "asset": "native", "symbol": native,
            "amount_base_units": str(gap), "amount": scaled(gap, 18), "source": SOURCE,
            "note": "native balance change in this block that no transaction, trace, or withdrawal found accounts for"}))
    admin_rows = []
    for log in admin:
        position, row = admin_row(url, chain, log)
        rows.append((row["block_number"], position, row))
        admin_rows.append(row)
    for asset, (paused, frozen) in statuses.items():
        if (paused, frozen) != (None, None):
            rows.append((end_b, WITHDRAWALS_LAST + 2, status_row(url, chain, asset, end_b, paused=paused,
                                                                  holder=wallet, holder_frozen=frozen)))
    rows.sort(key=lambda r: (r[0], r[1]))

    explained = defaultdict(int)  # (asset, standard, ERC-1155 token id) -> net amount in
    minted_burned = defaultdict(lambda: [0, 0])
    burnt = 0
    for _, _, row in rows:
        if row["record"] == "transfer":
            amount = int(row["amount_base_units"])
            token_id = int(row["token_id"]) if row["standard"] == "erc1155" else None
            explained[(row["asset"], row["standard"], token_id)] += amount if row["direction"] == "in" else -amount
            if row["kind"] in ("mint", "burn", "sent_to_zero"):
                tally = minted_burned[(row["kind"], row["asset"], row["standard"], row["symbol"])]
                tally[0] += 1
                tally[1] += amount
        elif row["record"] == "fee" and not row["fee_detail"]["fee_currency"]:
            paid = paid_by(wallet, row["sender"], int(row["fee_wei"]), splits.get(row["tx_hash"]))
            explained[("native", "native", None)] -= paid
            if paid and row["fee_detail"]["burnt_wei"] is not None:
                burnt += int(row["fee_detail"]["burnt_wei"])

    # Reconcile each asset over the window before printing, so each transfer row can say whether its asset reconciled.
    explained.setdefault(("native", "native", None), 0)
    reconciled = {}  # (asset, standard, ERC-1155 token id) -> (balance change, status)
    for (asset, standard, token_id), got in explained.items():
        if standard == "native":
            actual = balance(url, wallet, end_b) - balance(url, wallet, start_b - 1)
        else:
            after = token_balance(url, asset, wallet, end_b, token_id)
            before = token_balance(url, asset, wallet, start_b - 1, token_id)
            actual = None if None in (after, before) else after - before
        reconciled[(asset, standard, token_id)] = (
            actual, "balance unreadable" if actual is None else "OK" if actual == got else f"MISMATCH by {actual - got}")

    unverified, imitating = 0, set()
    for _, _, row in rows:
        if row["record"] == "transfer":
            token_id = int(row["token_id"]) if row["standard"] == "erc1155" else None
            row["balance_verified"] = reconciled[(row["asset"], row["standard"], token_id)][1] == "OK"
            row["symbol_flags"] = ([] if row["standard"] == "native"
                                   else symbol_flags(row["symbol"], row["asset"], chain_id, native))
            unverified += not row["balance_verified"]
            if row["symbol_flags"]:
                imitating.add(row["asset"])
        print(json.dumps(row), flush=True)

    sent = sum(1 for _, how in txs.values() if how == "sent")
    print(f"# {chain} blocks {start_b}..{end_b}: {sent} sent, {len(logs)} token logs, "
          f"{len(eth_blocks)} other blocks with a native balance change, {len(own)} logs emitted by the wallet, "
          f"{traced} blocks traced", file=sys.stderr)
    if chain_id in FEE_DELEGATION:
        helped = sum(1 for h, split in splits.items() if split and addr(txs[h][0]["from"]) == wallet)
        paid_for = sum(1 for h, split in splits.items()
                       if split and split[0] == wallet and addr(txs[h][0]["from"]) != wallet)
        print(f"# fee delegation: a fee payer paid toward {helped} of the wallet's transactions; the wallet paid toward "
              f"{paid_for} other senders' transactions as their fee payer", file=sys.stderr)
    if has_code and not delegated:
        print("# nonce: not checked (a contract's nonce counts the contracts it creates, not its transactions)",
              file=sys.stderr)
    else:
        nonce_change = nonce(url, wallet, end_b) - nonce(url, wallet, start_b - 1)
        print(f"# nonce: rose by {nonce_change}, {sent} sent transactions found -> "
              f"{'OK' if nonce_change == sent else 'MISMATCH'}", file=sys.stderr)
    if delegated:
        print(f"# warning: the wallet is an EIP-7702 delegated account (delegate 0x{code[8:48]}). Transactions in "
              "which its code emitted an event were traced; value its code moved without emitting one shows only "
              "in the native reconciliation. Authorizations it signs raise its nonce without a sent transaction",
              file=sys.stderr)
    elif has_code:
        print("# warning: the wallet is a contract, so its sends do not raise its nonce. Transactions in which its "
              "code emitted an event were traced; value it moved without emitting one shows only in the native "
              "reconciliation", file=sys.stderr)
    if failed_traces:
        print(f"# warning: debug_traceTransaction failed for {len(failed_traces)} transactions; internal value "
              "transfers in them rely on the block reconciliation", file=sys.stderr)
    if unexplained:
        print(f"# warning: {len(unexplained)} blocks have native balance changes nothing found explains "
              "(see the unexplained rows)", file=sys.stderr)
    if unverified:
        print(f"# warning: {unverified} transfer rows are for assets whose balance change does not confirm them "
              "(balance_verified false); treat them as unconfirmed", file=sys.stderr)
    if imitating:
        print(f"# warning: {len(imitating)} tokens have symbols that imitate other assets (see symbol_flags), as "
              "address-poisoning tokens do: " + ", ".join(sorted(imitating)), file=sys.stderr)

    for (asset, standard, token_id), (actual, status) in sorted(reconciled.items(), key=str):
        got = explained[(asset, standard, token_id)]
        name = native if standard == "native" else token_info(url, asset)[0] or asset
        token = f" id {token_id}" if token_id is not None else ""
        print(f"# {name} ({standard} {asset}{token}): balance change {actual}, explained {got} -> {status}",
              file=sys.stderr)

    for (kind, asset, standard, symbol), (count, amount) in sorted(minted_burned.items(), key=str):
        decimals = token_info(url, asset)[1] if standard == "erc20" else 0
        total = scaled(amount, decimals) if decimals is not None else amount
        print(f"# {kind}: {count} events of {symbol or asset} ({standard} {asset}), total {total}", file=sys.stderr)
    if eth_burn:
        print(f"# {native} burnt in base and blob fees of the wallet's transactions: {scaled(burnt, 18)}",
              file=sys.stderr)
    print_admin_summary(admin_rows)
    for asset, (paused, frozen) in sorted(statuses.items()):
        if (paused, frozen) != (None, None):
            name = token_info(url, asset)[0] or asset
            print(f"# status at block {end_b}: {name} ({asset}) paused {paused}, wallet blacklisted or frozen {frozen}",
                  file=sys.stderr)
            if paused or frozen:
                print(f"# warning: the wallet cannot move its {name} at the end of the window", file=sys.stderr)


def supply_report(url, chain, tokens, wrapped, start_b, end_b, workers, chunk):
    """Every mint, burn, and admin event of each token in blocks [start_b, end_b], with mints and burns checked against its totalSupply change."""
    moves, sent_to_zero, admin = {}, {}, {}  # token -> [(log, event, from, to, token_id, amount, standard)], blocks, admin logs
    with ThreadPoolExecutor(workers) as pool:
        found = {token: supply_logs(pool, url, token, start_b, end_b, chunk, wrapped) for token in tokens}
        admin = {token: logs_matching(pool, url, [{"address": token, "topics": [list(ADMIN_EVENTS)]}], start_b, end_b, chunk)
                 for token in tokens}
        list(pool.map(lambda n: header(url, n), {num(log["blockNumber"]) for logs in found.values() for log in logs}))
        for token in tokens:
            moves[token] = []
            for log in found[token]:
                event, token_moves = log_moves(log, wrapped)
                moves[token] += [(log, event, *move) for move in token_moves]
            # Tether's newer contracts (Avalanche USDt) log Issue or Redeem alongside a Transfer from or to the
            # zero address for the same movement; Ethereum USDT logs only Issue or Redeem. Count each movement once.
            paired = {(log["transactionHash"], amount, "mint" if frm == ZERO else "burn")
                      for log, event, frm, to, _, amount, _ in moves[token] if event == "Transfer" and ZERO in (frm, to)}
            moves[token] = [m for m in moves[token]
                            if not (m[1] in ("Issue", "Redeem")
                                    and (m[0]["transactionHash"], m[5], "mint" if m[1] == "Issue" else "burn") in paired)]
            to_zero = {num(log["blockNumber"]) for log, event, frm, to, _, _, standard in moves[token]
                       if event == "Transfer" and standard == "erc20" and to == ZERO and frm != ZERO}
            sent_to_zero[token] = sent_to_zero_blocks(pool, url, token, to_zero, start_b, end_b) if to_zero else set()

    for token in tokens:
        symbol, decimals = token_info(url, token)
        rows, totals = [], defaultdict(lambda: [0, 0])  # (kind, standard) -> [events, amount]
        for log, event, frm, to, token_id, amount, standard in moves[token]:
            n, log_index = num(log["blockNumber"]), num(log["logIndex"])
            kind = move_kind(frm, to)
            if kind is None:
                continue
            if kind == "burn" and event == "Transfer" and n in sent_to_zero[token]:
                kind = "sent_to_zero"
            totals[(kind, standard)][0] += 1
            totals[(kind, standard)][1] += amount
            rows.append(((n, log_index), {
                "record": "supply", "chain": chain, "tx_hash": log["transactionHash"], "block_number": n,
                "block_hash": log["blockHash"], "log_index": log_index,
                "timestamp_utc": iso(num(header(url, n)["timestamp"])), "kind": kind, "asset": token,
                "standard": standard, "symbol": symbol,
                "token_id": str(token_id) if token_id is not None else None,
                "amount_base_units": str(amount),
                "amount": scaled(amount, decimals if standard == "erc20" else 0),
                "account": (to if kind == "mint" else frm) or token_owner(url, token, n),
                "event": event, "source": SOURCE}))
        admin_rows = [admin_row(url, chain, log)[1] for log in admin[token]]
        rows += [((row["block_number"], row["log_index"]), row) for row in admin_rows]
        paused, owner = token_paused(url, token, end_b), token_owner(url, token, end_b)
        rows.append(((end_b, WITHDRAWALS_LAST), status_row(url, chain, token, end_b, paused=paused, owner=owner)))
        for _, row in sorted(rows, key=lambda r: r[0]):
            print(json.dumps(row), flush=True)

        name = symbol or token
        for (kind, standard), (count, amount) in sorted(totals.items()):
            d = decimals if standard == "erc20" else 0
            total = scaled(amount, d) if d is not None else amount
            print(f"# supply {kind}: {count} events of {name} ({standard} {token}), total {total}", file=sys.stderr)
        if sent_to_zero[token]:
            print(f"# supply note: {name} keeps tokens sent to the zero address as that address's balance, so its "
                  "sent_to_zero rows leave totalSupply unchanged and are not counted as burns", file=sys.stderr)
        net = sum(amount if kind == "mint" else -amount if kind == "burn" else 0
                  for (kind, _), (_, amount) in totals.items())
        if any(standard == "erc1155" for _, standard in totals):
            actual, status = None, "not reconciled (ERC-1155 has no single totalSupply)"
        else:
            after, before = token_supply(url, token, end_b), token_supply(url, token, start_b - 1)
            actual = None if None in (after, before) else after - before
            status = ("totalSupply unreadable" if actual is None else "OK" if actual == net
                      else f"MISMATCH by {actual - net}")
        print(f"# supply {name} ({token}): totalSupply change {actual}, minted minus burnt {net} -> {status}",
              file=sys.stderr)
        print_admin_summary(admin_rows)
        print(f"# status at block {end_b}: {name} paused {paused}, owner {owner}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--supply-tokens", default="",
                        help="token contracts whose every mint, burn, and admin event to report, comma-separated")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest finalized block")
    parser.add_argument("--log-chunk", type=int, default=10_000, help="blocks per eth_getLogs request")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    tokens = [addr(t.strip()) for t in args.supply_tokens.split(",") if t.strip()]
    if not args.address and not tokens:
        parser.error("give --address, --supply-tokens, or both")

    url = evm_url()
    chain_id, chain, native, start_b, end_b = window(url, args.start, args.end)
    wrapped = {WRAPPED[chain_id]} if chain_id in WRAPPED else set()
    if args.address:
        report(url, addr(args.address), chain_id, chain, native, wrapped, start_b, end_b, args.workers, args.log_chunk)
    if tokens:
        supply_report(url, chain, tokens, wrapped, start_b, end_b, args.workers, args.log_chunk)


if __name__ == "__main__":
    main()
