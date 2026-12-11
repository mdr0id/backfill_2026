#!/usr/bin/env python3
"""
BNB Smart Chain wallet and token report over Quicknode RPC, without a full-chain scan.

Wallet report (--address), for one wallet and a time window (default 2026-01-01T00:00:00Z to the
latest finalized block):
  - every transaction the wallet sent, by binary-searching its nonce at past blocks
  - every BEP-20, ERC-721, and ERC-1155 transfer to or from the wallet, from eth_getLogs topic
    filters, including mints (from the zero address), burns (to the zero address), and WBNB
    Deposit/Withdrawal events
  - every other block that changed the wallet's BNB balance, by binary-searching historical balances
    between the wallet's sent transactions
  - for a contract or EIP-7702 wallet, every transaction in which the wallet's code emitted an event
  - admin events about the wallet: blacklisted or frozen by a token issuer or by the StakeHub, and
    ownership of a contract moving to or from it; and pauses of the tokens it moved
  - for each token it moved, for USD1 and FDUSD on mainnet, and for any --watch-tokens, every block where
    the issuer's blacklist or freeze flag for the wallet, or the token's paused flag, changed, found by
    binary-searching those values over the window. This catches a freeze or pause made through a function
    that logs no event, or logs one this script does not know (USD1's freeze logs none it knows), and a
    freeze of a token the wallet holds but did not move in the window
  - native staking (BEP-294): its StakeHub delegations, undelegations, redelegations, and claims, and
    its position with every validator at both ends of the window
  JSON Lines rows:
    transfer      one row per asset movement in or out of the wallet, with its counterparty; kind is
                  transfer, mint, burn, or sent_to_zero. balance_verified is true where the asset's
                  balance change over the window equals the rows found. symbol_flags lists signs that
                  the token imitates another (hidden_characters, imitates_USDT, ...), as
                  address-poisoning tokens do. spam_suspect is true where the token contract names
                  itself as the sender of its own Transfer, as fake airdrops do
    fee           one row per transaction hash: the total fee, its parts, and who paid it
    unexplained   a block whose BNB balance change the rows above do not account for
    admin         one row per admin event: the action, the address it applies to, and who sent it
                  (discovered_by log); and one per flag change found from state with no known event in its
                  block (discovered_by state_change, with the view read and its value before and after)
    status        one row per token checked: whether it is paused, and whether the issuer has blacklisted
                  or frozen the wallet (and through which view), at the window's last block; and one for
                  the StakeHub (scope staking): whether staking is paused and whether the wallet is on its
                  blacklist
    staking       one row per StakeHub Delegated, Undelegated, Redelegated, or Claimed event with the
                  wallet as delegator: the validator, its StakeCredit contract, shares, and BNB
    stake_status  one row per validator the wallet held shares or unbonding BNB with at either end of
                  the window: shares, pooled BNB, and unbonding BNB at both ends

Token supply report (--supply-tokens), for each token contract given:
  - every mint and burn of the token in the window, whoever it involved
  - every admin event of the token contract: ownership and proxy admin changes, implementation
    upgrades, pauses, blacklists, and freezes
  JSON Lines rows:
    supply       one row per mint, burn, or sent_to_zero, with the account minted to or burnt from
    admin        as above
    status       whether the token is paused, and its owner(), at the window's last block

Admin events are the ones these contracts use: OpenZeppelin Ownable and Pausable, EIP-1967 proxies
(the Binance-Peg tokens are upgradeable proxies), USDC-style (Blacklisted, Pause), USDT-style
(AddedBlackList), Paxos-style (AddressFrozen, FreezeAddress, FrozenAddressWiped), and the StakeHub's own
blacklist (BlackListed). None of them moves tokens. The issuer flags read from state are isBlacklisted (USDC
style), isBlackListed (USDT style), isFrozen (Paxos style), and frozen (USD1 and FDUSD style, named through
web3_sha3 on the endpoint).

Staking matters for an audit because rewards never move as transfers. Delegating mints shares of a
validator's StakeCredit contract (st<Validator>, not transferable) and rewards raise what each share is
worth, so the wallet's staked BNB grows with no event naming it. The script reads the position directly:
getPooledBNB (shares at the current exchange rate) and lockedBNBs (undelegated BNB waiting out the
unbonding period) at the block before the window and at its last block, for every registered validator.
Delegating also mints govBNB (0x...2005), the non-transferable governance token that tracks staked BNB;
it shows as mint and burn transfer rows and reconciles like any other token.

Some tokens (WBNB) keep tokens sent to the zero address as that address's balance, so there a Transfer to
it moves tokens without burning them. Those rows come out as kind sent_to_zero, judged by the zero
address's balance (see sent_to_zero_blocks()), and are left out of the mint and burn totals.

Every row carries its block hash. Token rows also carry the log index and BNB rows the trace address, so
each row points at one exact place on chain. Amounts in base units (wei, token units) are strings, since
they often exceed 2^53. USDT and USDC on BNB Smart Chain use 18 decimals; decimals are read from each
contract.

Stderr starts with the run's chain, block range, and block hashes. The wallet report then prints a
reconciliation per asset (the wallet's balance change over the window against the transfers and fees
found), the nonce change against the sent transactions found, mint and burn totals per token, each state
value searched at both ends of the window, and two staking reconciliations:
  - unbonding BNB: the change in unbonding BNB against undelegated minus claimed. This is exact, since
    each undelegation records its BNB amount and a claim pays those amounts out
  - staking rewards accrued: the change in pooled BNB not explained by delegations and undelegations.
    This is an estimate: it also absorbs redelegation fees (Redelegated carries the amount after the fee)
    and rounding in the share exchange rate. For a validator's own wallet it includes commission, which
    StakeCredit mints as shares
An asset whose balance did not change at all while its Transfer events say it did reconciles as
UNCONFIRMED rather than MISMATCH: those events moved nothing, which is the fake-transfer pattern of
airdrop spam and address poisoning. Its rows keep balance_verified false.
The supply report prints each token's mint and burn totals against its totalSupply change.

BNB that contracts send the wallet (swaps, refunds, unwraps, staking claims) moves in internal calls that
emit no log. The script traces the wallet's contract calls with debug_traceTransaction (callTracer), then
reconciles the BNB balance block by block and traces a whole block with debug_traceBlockByNumber when its
transactions do not explain the change. Without the debug API those blocks come out as unexplained rows.

The balance search assumes the wallet's BNB balance only rises between its own transactions, which holds
for a plain EOA. A contract or EIP-7702 wallet can move value in calls others make, so for those the
script also traces every transaction in which the wallet's code emitted an event, and the BNB
reconciliation shows whether anything is still missing. Rebasing tokens change balances without Transfer
events and show as reconciliation mismatches.

Fees on BNB Smart Chain are not burnt per transaction. Each block's fees go to the ValidatorSet system
contract in a zero-gas-price system transaction, which passes a share to the SystemReward contract and
burns a governance-set share to 0x...dEaD (BEP-95). So burnt_wei on fee rows is null, and with a base fee
of 0 the whole fee shows as priority_wei.

The window is a time range (--start, --end) or a block range (--start-block, --end-block). A block range
covers exactly the blocks a Quicknode Stream delivers for the same numbers, so compare-bnb.py can pair the
two row for row.

Usage
  export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
  python bnb-report.py --address 0x... [--start ISO] [--end ISO] [--watch-tokens 0x...,0x...]
  python bnb-report.py --supply-tokens 0x...,0x... [--start ISO] [--end ISO]
  either run with --start-block N --end-block M in place of --start and --end
  Every address given must be 0x and 40 hex characters; anything else stops the run before any request.

Needs an archive endpoint, since balances, nonces, flags, and staking positions are read at past blocks, and
the debug API for internal value transfers, which is also how unbonded BNB comes back to the wallet.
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
SOURCE = "Quicknode BNB Smart Chain RPC"
ZERO = "0x" + "0" * 40
ADDRESS = re.compile(r"0x[0-9a-f]{40}")
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TRANSFER_SINGLE = "0xc3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62"
TRANSFER_BATCH = "0x4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb"
DEPOSIT = "0xe1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c"     # WBNB Deposit(address indexed dst, uint wad)
WITHDRAWAL = "0x7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65"  # WBNB Withdrawal(address indexed src, uint wad)
EVENTS = {TRANSFER: "Transfer", TRANSFER_SINGLE: "TransferSingle", TRANSFER_BATCH: "TransferBatch",
          DEPOSIT: "Deposit", WITHDRAWAL: "Withdrawal"}

# Admin events: (event name, action). The address they apply to is their first address argument,
# indexed or not; ownership and admin changes carry the previous address first and the new one second.
OWNERSHIP = "0x8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0"          # OwnershipTransferred(address previousOwner, address newOwner)
ADMIN_CHANGED = "0x7e644d79422f17c01e4894b5f4f588d331ebfa28653d42ae832dc59e38c9798f"      # EIP-1967 AdminChanged(address previousAdmin, address newAdmin)
UPGRADED = "0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b"           # EIP-1967 Upgraded(address indexed implementation)
PAUSED = "0x62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258"             # OpenZeppelin Paused(address account)
UNPAUSED = "0x5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa"           # OpenZeppelin Unpaused(address account)
PAUSE = "0x6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625"              # Pause() (USDC, USDT, Paxos style)
UNPAUSE = "0x7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33"            # Unpause()
BLACKLISTED = "0xffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855"        # USDC-style Blacklisted(address indexed _account)
UNBLACKLISTED = "0x117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e"      # USDC-style UnBlacklisted(address indexed _account)
ADDED_BLACKLIST = "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc"    # USDT-style AddedBlackList(address _user), not indexed
REMOVED_BLACKLIST = "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c"  # USDT-style RemovedBlackList(address _user), not indexed
FROZEN = "0x90811a8edd3b3c17eeaefffc17f639cc69145d41a359c9843994dc2538203690"             # Paxos V1 AddressFrozen(address indexed addr)
UNFROZEN = "0xc3776b472ebf54114339eec9e4dc924e7ce307a97f5c1ee72b6d474e6e5e8b7c"           # Paxos V1 AddressUnfrozen(address indexed addr)
FREEZE = "0x1aa660498c83ea285bc55e4cfc00afcaa7120798db87b74f3c0d7c6e001bc392"             # Paxos V2 FreezeAddress(address indexed addr)
UNFREEZE = "0x150465b020dfc06a59269da94ed66db9b65a516cf4fdd5f583b0f12752339bbe"           # Paxos V2 UnfreezeAddress(address indexed addr)
WIPED = "0xfc5960f1c5a5d2b60f031bf534af053b1bf7d9881989afaeb8b1d164db23aede"              # Paxos FrozenAddressWiped(address indexed addr); the burn is a Transfer to the zero address
STAKING_BLACKLISTED = "0x7fd26be6fc92aff63f1f4409b2b2ddeb272a888031d7f55ec830485ec6194186"    # StakeHub BlackListed(address indexed target)
STAKING_UNBLACKLISTED = "0xe0db3499b7fdc3da4cddff5f45d694549c19835e7f719fb5606d3ad1a5de4011"  # StakeHub UnBlackListed(address indexed target)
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
                STAKING_BLACKLISTED: ("BlackListed", "blacklisted"),
                STAKING_UNBLACKLISTED: ("UnBlackListed", "unblacklisted")}
PAUSE_EVENTS = [PAUSED, UNPAUSED, PAUSE, UNPAUSE]
HOLDER_EVENTS = [BLACKLISTED, UNBLACKLISTED, FROZEN, UNFROZEN, FREEZE, UNFREEZE, WIPED,
                 STAKING_BLACKLISTED, STAKING_UNBLACKLISTED]  # holder indexed as topic 1
# View functions for the issuer's blacklist or freeze flag, as (signature, selector).
HOLDER_FLAGS = (("isBlacklisted(address)", "0xfe575a87"),  # USDC style
                ("isBlackListed(address)", "0xe47d6060"),  # USDT style
                ("isFrozen(address)", "0xe5839836"))       # Paxos style
EXTRA_HOLDER_FLAGS = ("frozen(address)",)  # USD1 and FDUSD style; the selector comes from web3_sha3
OWNER_SELECTOR = "0x8da5cb5b"  # owner(), used to check web3_sha3
PAUSED_FLAG = "0x5c975abb"  # paused()

BSC, BSC_TESTNET = 56, 97
CHAINS = {BSC: ("bsc", "BNB"), BSC_TESTNET: ("bsc-testnet", "tBNB")}
WBNB = "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"
# Tokens whose issuers freeze holders, checked for every wallet whether or not it moved them in the window.
FREEZABLE = {BSC: ("0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d",   # USD1
                   "0xc5f0f7b66764f6ec8c8dff7ba683102295e16409")}  # FDUSD
# Symbols that address-poisoning tokens copy, and the one contract each belongs to.
KNOWN_TOKENS = {BSC: {"USDT": "0x55d398326f99059ff775485246999027b3197955",
                      "USDC": "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d",
                      "WBNB": WBNB,
                      "ETH": "0x2170ed0880ac9a755fd29b2688956bd959f933f8",
                      "BTCB": "0x7130d2a12b9bcbfae4f2634d864a1ee1ce3ead9c",
                      "FDUSD": "0xc5f0f7b66764f6ec8c8dff7ba683102295e16409"}}
# Unicode categories of characters that render as nothing: format controls (zero-width space and joiner,
# U+206F), control characters, private-use and unassigned code points, and line and paragraph separators.
HIDDEN_CATEGORIES = {"Cf", "Cc", "Co", "Cn", "Zl", "Zp"}

# Native staking system contracts (bnb-chain/bsc-genesis-contract), at the same addresses on mainnet and testnet.
STAKE_HUB = "0x0000000000000000000000000000000000002002"
# StakeHub events. The delegator is topic 2, or topic 3 for Redelegated.
DELEGATED = "0x24d7bda8602b916d64417f0dbfe2e2e88ec9b1157bd9f596dfdb91ba26624e04"    # Delegated(address indexed operatorAddress, address indexed delegator, uint256 shares, uint256 bnbAmount)
UNDELEGATED = "0x3aace7340547de7b9156593a7652dc07ee900cea3fd8f82cb6c9d38b40829802"  # Undelegated(address indexed operatorAddress, address indexed delegator, uint256 shares, uint256 bnbAmount)
REDELEGATED = "0xfdac6e81913996d95abcc289e90f2d8bd235487ce6fe6f821e7d21002a1915b4"  # Redelegated(address indexed srcValidator, address indexed dstValidator, address indexed delegator, uint256 oldShares, uint256 newShares, uint256 bnbAmount)
CLAIMED = "0xf7a40077ff7a04c7e61f6f26fb13774259ddf1b6bce9ecf26a8276cdd3992683"      # Claimed(address indexed operatorAddress, address indexed delegator, uint256 bnbAmount)
STAKING_EVENTS = {DELEGATED: ("Delegated", "delegate"), UNDELEGATED: ("Undelegated", "undelegate"),
                  REDELEGATED: ("Redelegated", "redelegate"), CLAIMED: ("Claimed", "claim")}
GET_VALIDATORS = "0xbff02e20"          # StakeHub getValidators(uint256 offset, uint256 limit): a limit of 0 returns all
GET_CREDIT_CONTRACT = "0xdbda7fb3"     # StakeHub getValidatorCreditContract(address operatorAddress)
STAKING_BLACKLIST_FLAG = "0x4838d165"  # StakeHub blackList(address)
STAKING_PAUSED_FLAG = "0xb187bd26"     # StakeHub isPaused()
GET_POOLED_BNB = "0x0913db47"          # StakeCredit getPooledBNB(address): shares at the current exchange rate
LOCKED_BNBS = "0xa9664feb"             # StakeCredit lockedBNBs(address, uint256 number): 0 sums every unbond request
PENDING_UNBOND = "0x038c0023"          # StakeCredit pendingUnbondRequest(address): unbond requests not yet claimed

END_OF_BLOCK = 10 ** 9  # sort key: unexplained and status rows follow a block's transactions
UNCONFIRMED = "UNCONFIRMED: balance unchanged, so these Transfer events moved nothing (fake-transfer pattern)"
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


def bsc_url():
    url = os.environ.get("QN_BSC_URL", "").strip().removeprefix("curl ").strip().strip("'\"")
    if not url.startswith(("http://", "https://")):
        sys.exit("Set QN_BSC_URL to your Quicknode BNB Smart Chain endpoint URL (starting with https://).")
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


def word_addr(word):
    return "0x" + format(word, "040x")


def to_unix(iso_ts):
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def iso(unix_ts):
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def scaled(amount, decimals):
    return format(Decimal(amount).scaleb(-decimals), "f") if decimals is not None else None


def bnb(amount):
    return scaled(amount, 18)


def split(lo, hi, parts):
    """(lo, hi] cut into about `parts` consecutive ranges that share their ends."""
    step = max(1, -(-(hi - lo) // max(1, parts)))
    return [(a, min(a + step, hi)) for a in range(lo, hi, step)]


def decode_string(data):
    """An ABI string return value, or a bytes32 one (older tokens)."""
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
    """Signs that a token's symbol imitates another asset's: characters that render as nothing (zero-width and
    hair spaces, U+206F), or the symbol of a well-known token on a different contract once those are gone.

    Other non-ASCII symbols, such as Chinese token names, are not flagged on their own.
    """
    if not symbol:
        return []
    hidden = any(unicodedata.category(c) in HIDDEN_CATEGORIES or (c.isspace() and c != " ") for c in symbol)
    flags = ["hidden_characters"] if hidden else []
    folded = re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFKC", symbol).upper())
    known = {**KNOWN_TOKENS.get(chain_id, {}), native.upper(): "native"}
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


def head_block(url):
    """The latest finalized block and "finalized", or the latest block and "latest" where the endpoint has no finalized tag."""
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
    The nonce always qualifies; the BNB balance does between the wallet's own sends (see report()).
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


def value_changes(read, lo, hi):
    """(block, before, after) for each block b in (lo, hi] where read(b) differs from read(b - 1), in order.

    Found by halving each range whose ends differ, so a value that changes and changes back between two
    reads is not seen.
    """
    found, stack = [], [(lo, read(lo), hi, read(hi))]
    while stack:
        lo, vlo, hi, vhi = stack.pop()
        if vlo == vhi:
            continue
        if hi - lo == 1:
            found.append((hi, vlo, vhi))
            continue
        mid = (lo + hi) // 2
        vmid = read(mid)
        stack += [(mid, vmid, hi, vhi), (lo, vlo, mid, vmid)]  # the earlier half is searched first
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
    """Every token log naming the wallet as sender or recipient in blocks [start_b, end_b]."""
    w = topic(wallet)
    return logs_matching(pool, url, [
        {"topics": [[TRANSFER, DEPOSIT, WITHDRAWAL], w]},                 # BEP-20/721 sent, wrap, unwrap
        {"topics": [TRANSFER, None, w]},                                  # BEP-20/721 received
        {"topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, w]},         # ERC-1155 sent
        {"topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, None, w]},   # ERC-1155 received
    ], start_b, end_b, chunk)


def wallet_event_logs(pool, url, wallet, start_b, end_b, chunk):
    """Every log the wallet's own code emitted in blocks [start_b, end_b] (contract and EIP-7702 wallets)."""
    return logs_matching(pool, url, [{"address": wallet}], start_b, end_b, chunk)


def wallet_admin_logs(pool, url, wallet, assets, start_b, end_b, chunk):
    """Admin logs about the wallet in blocks [start_b, end_b], wherever emitted, and pauses of the given tokens.

    USDT-style tokens name the account they blacklist in the log data, which eth_getLogs cannot filter on,
    so those logs come back for every account and only the wallet's own are kept.
    """
    w = topic(wallet)
    logs = logs_matching(pool, url, [
        {"topics": [HOLDER_EVENTS, w]},                          # blacklisted, frozen, or wiped (USDC, Paxos, StakeHub)
        {"topics": [OWNERSHIP, w]},                              # the wallet handed over ownership
        {"topics": [OWNERSHIP, None, w]},                        # the wallet was made owner
        {"topics": [[ADDED_BLACKLIST, REMOVED_BLACKLIST]]},      # USDT-style blacklisted or removed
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
    filters = [{"address": token, "topics": [TRANSFER, z]},                                       # BEP-20/721 minted
               {"address": token, "topics": [TRANSFER, None, z]},                                 # BEP-20/721 burnt
               {"address": token, "topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, z]},        # ERC-1155 minted
               {"address": token, "topics": [[TRANSFER_SINGLE, TRANSFER_BATCH], None, None, z]}]  # ERC-1155 burnt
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


def call_raw(url, to, data, block):
    """The raw return data of a view call, or None where the contract reverts or returns nothing."""
    try:
        out = rpc(url, "eth_call", {"to": to, "data": data}, block)
    except (RpcError, requests.HTTPError):
        return None
    return out if out and out != "0x" else None


def call_uint(url, asset, data, block):
    """A uint256 view call, or None where the contract reverts or returns nothing."""
    out = call_raw(url, asset, data, block)
    return num(out[:66]) if out and len(out) >= 66 else None


@functools.lru_cache(maxsize=None)
def token_info(url, asset):
    """Symbol and decimals from the token contract; tokens without them stay unscaled."""
    return decode_string(call_raw(url, asset, "0x95d89b41", "latest")), call_uint(url, asset, "0x313ce567", "latest")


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
    return None if value is None else word_addr(value)


@functools.lru_cache(maxsize=None)
def token_paused(url, asset, n):
    """paused() of the token contract at block n, or None where it has none."""
    value = call_uint(url, asset, PAUSED_FLAG, hex(n))
    return None if value is None else bool(value)


@functools.lru_cache(maxsize=None)
def holder_flag_views(url):
    """(signature, selector) of each issuer blacklist or freeze flag the script reads: HOLDER_FLAGS, plus
    EXTRA_HOLDER_FLAGS where the endpoint's web3_sha3 can give their selectors."""
    views = list(HOLDER_FLAGS)
    try:
        if rpc(url, "web3_sha3", "0x" + b"owner()".hex())[:10] == OWNER_SELECTOR:
            views += [(sig, rpc(url, "web3_sha3", "0x" + sig.encode().hex())[:10]) for sig in EXTRA_HOLDER_FLAGS]
    except (RpcError, requests.HTTPError):
        pass
    return tuple(views)


@functools.lru_cache(maxsize=None)
def flag_value(url, asset, selector, holder, n):
    """An issuer flag for holder at block n, or None where the token has no such view."""
    value = call_uint(url, asset, selector + topic(holder)[2:], hex(n))
    return None if value is None else bool(value)


def holder_flag(url, asset, holder, n):
    """(view, value): the issuer's blacklist or freeze flag for holder at block n, through the first known view
    the token answers, or (None, None) where it answers none."""
    for signature, selector in holder_flag_views(url):
        value = flag_value(url, asset, selector, holder, n)
        if value is not None:
            return signature, value
    return None, None


def sent_to_zero_blocks(pool, url, asset, blocks, start_b, end_b):
    """The blocks among `blocks` where the token's Transfers to the zero address moved tokens there rather than burning them.

    Most tokens burn on a Transfer to the zero address or refuse one, but some (WBNB) credit the zero
    address like any other holder, which leaves the supply unchanged. Where the zero address's balance is
    the same at both ends of the window, every such Transfer was a burn. Otherwise a block counts as sent
    where the zero address's balance rose by exactly what all the block's Transfers sent it.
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


# ---------- staking reads ----------

def credit_contracts(url, n):
    """StakeCredit contract -> validator operator address, for every validator registered at block n."""
    out = call_raw(url, STAKE_HUB, GET_VALIDATORS + "0" * 128, hex(n))
    if out is None:
        return {}
    words = log_words(out)  # (address[] operatorAddrs, address[] creditAddrs, uint256 totalLength)
    ops_at, credits_at = words[0] // 32, words[1] // 32
    ops = words[ops_at + 1:ops_at + 1 + words[ops_at]]
    credits = words[credits_at + 1:credits_at + 1 + words[credits_at]]
    return {word_addr(c): word_addr(o) for o, c in zip(ops, credits)}


@functools.lru_cache(maxsize=None)
def credit_of(url, operator):
    """A validator's StakeCredit contract, which never changes once the validator is created."""
    value = call_uint(url, STAKE_HUB, GET_CREDIT_CONTRACT + topic(operator)[2:], "latest")
    return word_addr(value) if value else None


def position(url, credit, wallet, n):
    """(shares, pooled BNB, unbonding BNB, unbond requests) of the wallet in a StakeCredit contract at block n.

    A contract created after block n has no state there, so it reads as zeros. Pooled and unbonding BNB
    are only read where there are shares or unbond requests, to keep the reads per validator to two.
    """
    holder, block = topic(wallet)[2:], hex(n)
    shares = token_balance(url, credit, wallet, n) or 0
    requests_open = call_uint(url, credit, PENDING_UNBOND + holder, block) or 0
    pooled = (call_uint(url, credit, GET_POOLED_BNB + holder, block) or 0) if shares else 0
    unbonding = (call_uint(url, credit, LOCKED_BNBS + holder + "0" * 64, block) or 0) if requests_open else 0
    return shares, pooled, unbonding, requests_open


# ---------- legs ----------

def call_legs(frame, wallet, path=()):
    """(direction, counterparty, value, via, trace_address) for BNB moved to or from the wallet in a callTracer frame tree.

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
    """The event name and (from, to, token_id, amount, standard) for each movement a token log records."""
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
    else:
        moves = []
    return EVENTS.get(t[0]), moves


def move_kind(frm, to):
    """"burn", "mint", or None for a movement between two holders."""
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

def fee_parts(tx, receipt, head):
    """The fee and its parts. Nothing is burnt per transaction on BNB Smart Chain (see the module docstring)."""
    gas_used = num(receipt["gasUsed"])
    price = num(receipt.get("effectiveGasPrice") or tx.get("gasPrice"))
    base_fee = num(head.get("baseFeePerGas"))
    blob = num(receipt.get("blobGasUsed")) * num(receipt.get("blobGasPrice"))
    return {"fee_wei": gas_used * price + blob, "gas_used": gas_used, "effective_gas_price": price,
            "base_fee_per_gas": base_fee, "burnt_wei": None, "priority_wei": gas_used * (price - base_fee),
            "blob_fee_wei": blob, "tx_type": num(tx.get("type"))}


def fee_row(tx, receipt, head, base, native):
    parts = fee_parts(tx, receipt, head)
    detail = {k: str(v) if k.endswith("_wei") and v is not None else v for k, v in parts.items() if k != "fee_wei"}
    return {"record": "fee", **base, "payer": addr(tx["from"]), "fee_wei": str(parts["fee_wei"]),
            "fee": bnb(parts["fee_wei"]), "fee_symbol": native, "fee_detail": detail}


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
        "previous": previous, "tx_from": addr(tx["from"]), "discovered_by": "log", "source": SOURCE}


def state_admin_row(url, chain, asset, view, kind, n, before, after, wallet):
    """An admin row for a flag change found from state. The search finds the block, not the transaction:
    bnb-admin-state.py traces the block for the call that made the change, and a stream records the call."""
    if kind == "paused":
        action, subject = ("paused" if after else "unpaused"), None
    else:
        word = "frozen" if "rozen" in view else "blacklisted"
        action, subject = (word if after else "un" + word), wallet
    head = header(url, n)
    return {"record": "admin", "chain": chain, "tx_hash": None, "block_number": n, "block_hash": head["hash"],
            "log_index": None, "timestamp_utc": iso(num(head["timestamp"])), "contract": asset,
            "symbol": token_info(url, asset)[0], "event": None, "action": action, "subject": subject,
            "previous": None, "tx_from": None, "view": view, "before": before, "after": after,
            "discovered_by": "state_change", "source": SOURCE}


def status_row(url, chain, asset, n, **status):
    return {"record": "status", "chain": chain, "block_number": n, "block_hash": header(url, n)["hash"],
            "timestamp_utc": iso(num(header(url, n)["timestamp"])), "asset": asset,
            "symbol": token_info(url, asset)[0], **status, "source": SOURCE}


def staking_row(url, chain, wallet, log):
    """(block, log index, row) for a StakeHub staking event with the wallet as delegator."""
    t, words, n = log["topics"], log_words(log["data"]), num(log["blockNumber"])
    event, action = STAKING_EVENTS[t[0]]
    validator = topic_addr(t[1])
    row = {"record": "staking", "chain": chain, "tx_hash": log["transactionHash"], "block_number": n,
           "block_hash": log["blockHash"], "log_index": num(log["logIndex"]),
           "timestamp_utc": iso(num(header(url, n)["timestamp"])), "action": action,
           "delegator": wallet, "validator": validator, "credit_contract": credit_of(url, validator),
           "validator_to": None, "credit_contract_to": None, "shares": None, "shares_to": None}
    if t[0] == REDELEGATED:
        validator_to = topic_addr(t[2])
        row.update(validator_to=validator_to, credit_contract_to=credit_of(url, validator_to),
                   shares=str(words[0]), shares_to=str(words[1]))
        amount = words[2]  # after the redelegation fee
    elif t[0] == CLAIMED:
        amount = words[0]
    else:
        row["shares"] = str(words[0])
        amount = words[1]
    row.update(bnb_amount_wei=str(amount), bnb_amount=bnb(amount), event=event, source=SOURCE)
    return n, row["log_index"], row


def print_admin_summary(admin_rows):
    if admin_rows:
        counts = Counter(row["action"] for row in admin_rows)
        print(f"# admin: {len(admin_rows)} events: " + ", ".join(f"{a} {c}" for a, c in sorted(counts.items())),
              file=sys.stderr)


# ---------- state checks ----------

def state_checks(url, wallet, statuses):
    """(asset, view, kind, read) for each state value to search over the window: for each token whose status
    had them at the window's end, the issuer flag that answered for the wallet, and paused()."""
    selectors = dict(holder_flag_views(url))
    checks = []
    for asset, (paused, view, _) in sorted(statuses.items()):
        if view:
            checks.append((asset, view, "holder", functools.partial(flag_value, url, asset, selectors[view], wallet)))
        if paused is not None:
            checks.append((asset, "paused()", "paused", functools.partial(token_paused, url, asset)))
    return checks


# ---------- reports ----------

def window(url, start_iso, end_iso, start_block=None, end_block=None):
    """The chain and the run's blocks [start_b, end_b], ending at the latest finalized block by default.

    --start-block and --end-block, where given, take the place of --start and --end.
    """
    chain_id = num(rpc(url, "eth_chainId"))
    if chain_id not in CHAINS:
        sys.exit(f"QN_BSC_URL is not a BNB Smart Chain endpoint (chain id {chain_id}).")
    chain, native = CHAINS[chain_id]
    head, head_tag = head_block(url)
    start_b = start_block if start_block is not None else block_at(url, to_unix(start_iso))
    if end_block is not None:
        end_b = end_block
    else:
        end_b = block_at(url, to_unix(end_iso)) - 1 if end_iso else head
    if start_b > end_b:
        sys.exit(f"No blocks between block {start_b} and block {end_b}.")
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


def report(url, wallet, chain_id, chain, native, wrapped, start_b, end_b, workers, chunk, watch=()):
    code = rpc(url, "eth_getCode", wallet, hex(end_b)).lower()
    has_code = code not in ("0x", "")
    delegated = code.startswith("0xef0100")
    failed_traces = []

    with ThreadPoolExecutor(workers) as pool:
        # Blocks where the wallet sent transactions: its nonce rose there.
        spans = split(start_b - 1, end_b, workers * 4)
        send_blocks = set().union(*pool.map(lambda s: changes_in(lambda b: nonce(url, wallet, b), *s), spans))

        # Blocks between the wallet's own sends where its BNB balance rose.
        bounds = [start_b - 1, *sorted(send_blocks)]
        spans = []
        for i, lo in enumerate(bounds):
            hi = bounds[i + 1] - 1 if i + 1 < len(bounds) else end_b
            spans += split(lo, hi, -(-(hi - lo) // 50_000))
        bnb_blocks = set().union(*pool.map(lambda s: changes_in(lambda b: balance(url, wallet, b), *s), spans))
        bnb_blocks -= send_blocks

        logs = [log for log in token_logs(pool, url, wallet, start_b, end_b, chunk) if log_legs(log, wallet, wrapped)]

        # A contract or EIP-7702 wallet moves value in calls others make: take every transaction its code emitted an event in.
        own = wallet_event_logs(pool, url, wallet, start_b, end_b, chunk) if has_code else []
        own_blocks = {num(log["blockNumber"]) for log in own}

        # Full blocks wherever the BNB balance can have moved, to match their transactions to the wallet.
        scope = sorted(send_blocks | bnb_blocks | own_blocks)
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
        log_only = sorted({log["transactionHash"] for log in logs} - set(txs))
        for tx in pool.map(lambda h: transaction(url, h), log_only):
            txs[tx["hash"]] = (tx, "token_log")
        hashes = list(txs)
        receipts = dict(zip(hashes, pool.map(lambda h: rpc(url, "eth_getTransactionReceipt", h), hashes)))

        def native_legs(h):
            # Contract calls can move BNB in internal calls, so trace them where it can matter.
            tx = txs[h][0]
            if (tx.get("input") or "0x") != "0x" and (num(tx["blockNumber"]) in blocks or has_code):
                frame = trace_tx(url, h)
                if frame is not None:
                    return call_legs(frame, wallet)
                failed_traces.append(h)
            return top_legs(tx, receipts[h], wallet)

        legs = dict(zip(hashes, pool.map(native_legs, hashes)))

    by_block = defaultdict(list)
    for h, (tx, _) in txs.items():
        by_block[num(tx["blockNumber"])].append(h)

    def explained_in(n):
        """The wallet's BNB balance change in block n that the legs and fees found account for."""
        total = 0
        for h in by_block[n]:
            tx = txs[h][0]
            total += sum(v if d == "in" else -v for d, _, v, *_ in legs[h])
            if addr(tx["from"]) == wallet:
                total -= fee_parts(tx, receipts[h], header(url, n))["fee_wei"]
        return total

    # Reconcile the BNB balance block by block; trace the whole block where the transactions fall short.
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
    # Tokens whose flags and pause to check: those the wallet moved, and those that freeze holders whether or
    # not the wallet moved them in the window.
    checked = sorted(set(assets) | set(watch))
    with ThreadPoolExecutor(workers) as pool:
        sent_to_zero = {asset: sent_to_zero_blocks(pool, url, asset, ns, start_b, end_b) for asset, ns in to_zero.items()}
        admin = wallet_admin_logs(pool, url, wallet, assets, start_b, end_b, chunk)
        statuses = dict(zip(checked, pool.map(
            lambda a: (token_paused(url, a, end_b), *holder_flag(url, a, wallet, end_b)), checked)))
        # Freezes, blacklistings, and pauses from state: an issuer can make them through a function that logs no
        # event, or logs one this script does not know.
        checks = state_checks(url, wallet, statuses)
        state = list(pool.map(lambda c: value_changes(c[3], start_b - 1, end_b), checks))

    rows = []  # (block, position in block, row)
    for h, (tx, how) in txs.items():
        receipt, n = receipts[h], num(tx["blockNumber"])
        head = header(url, n)
        base = tx_base(chain, tx, receipt, head, how)
        tx_rows = [{"record": "transfer", **base, "direction": d, "kind": "transfer", "asset": "native",
                    "standard": "native", "symbol": native, "token_id": None, "amount_base_units": str(v),
                    "amount": bnb(v), "counterparty": cp, "via": via, "event": None,
                    "log_index": None, "trace_address": path, "spam_suspect": False}
                   for d, cp, v, via, path in legs[h]]
        for d, kind, asset, standard, token_id, amount, cp, event, log_index in token_by_tx.get(h, []):
            if kind == "burn" and event == "Transfer" and n in sent_to_zero.get(asset, ()):
                kind = "sent_to_zero"
            symbol, decimals = token_info(url, asset)
            tx_rows.append({"record": "transfer", **base, "direction": d, "kind": kind, "asset": asset,
                            "standard": standard, "symbol": symbol,
                            "token_id": str(token_id) if token_id is not None else None,
                            "amount_base_units": str(amount),
                            "amount": scaled(amount, decimals if standard == "erc20" else 0),
                            "counterparty": cp, "via": "log", "event": event,
                            "log_index": log_index, "trace_address": None,
                            # A token naming itself as the sender of its own Transfer: fake airdrops emit these
                            # without moving balances. Flagged, not dropped; balance_verified confirms or not.
                            "spam_suspect": d == "in" and cp == asset})
        # A fee row for every transaction the wallet sent or moved value in, and, for a contract wallet,
        # every call into it (a Safe's executions, for example), whether or not value moved.
        called = has_code and (how == "wallet_event" or addr(tx.get("to") or "") == wallet)
        if tx_rows or how == "sent" or called:
            tx_rows.append(fee_row(tx, receipt, head, base, native))
            rows += [(n, num(tx["transactionIndex"]), row) for row in tx_rows]
    for n, gap in unexplained.items():
        rows.append((n, END_OF_BLOCK, {
            "record": "unexplained", "chain": chain, "block_number": n, "block_hash": blocks[n]["hash"],
            "timestamp_utc": iso(num(blocks[n]["timestamp"])), "asset": "native", "symbol": native,
            "amount_base_units": str(gap), "amount": bnb(gap), "source": SOURCE,
            "note": "BNB balance change in this block that no transaction or trace found accounts for"}))
    admin_rows = []
    for log in admin:
        position_in_block, row = admin_row(url, chain, log)
        rows.append((row["block_number"], position_in_block, row))
        admin_rows.append(row)
    # A flag change found from state, unless an event in the same block already says so.
    logged = {(row["block_number"], row["contract"], row["action"], row["subject"]) for row in admin_rows}
    state_rows = []
    for (asset, view, kind, _), changes in zip(checks, state):
        for n, before, after in changes:
            if before is None and not after:
                continue  # the view only became readable, with the flag off: a contract created or upgraded
            row = state_admin_row(url, chain, asset, view, kind, n, before, after, wallet)
            if (n, asset, row["action"], row["subject"]) in logged:
                continue
            rows.append((n, END_OF_BLOCK - 1, row))
            state_rows.append(row)
    for asset, (paused, view, frozen) in statuses.items():
        if (paused, frozen) != (None, None):
            rows.append((end_b, END_OF_BLOCK + 1, status_row(url, chain, asset, end_b, paused=paused, holder=wallet,
                                                              holder_frozen=frozen, holder_flag_view=view)))
    rows.sort(key=lambda r: (r[0], r[1]))

    explained = defaultdict(int)  # (asset, standard, ERC-1155 token id) -> net amount in
    minted_burned = defaultdict(lambda: [0, 0])
    for _, _, row in rows:
        if row["record"] == "transfer":
            amount = int(row["amount_base_units"])
            token_id = int(row["token_id"]) if row["standard"] == "erc1155" else None
            explained[(row["asset"], row["standard"], token_id)] += amount if row["direction"] == "in" else -amount
            if row["kind"] in ("mint", "burn", "sent_to_zero"):
                tally = minted_burned[(row["kind"], row["asset"], row["standard"], row["symbol"])]
                tally[0] += 1
                tally[1] += amount
        elif row["record"] == "fee" and row["payer"] == wallet:
            explained[("native", "native", None)] -= int(row["fee_wei"])

    # Reconcile each asset over the window before printing, so each transfer row can say whether its asset reconciled.
    # A token whose balance did not move at all while its Transfer events say it did is the fake-transfer
    # pattern (airdrop spam, address poisoning): reported as UNCONFIRMED, kept apart from real mismatches.
    explained.setdefault(("native", "native", None), 0)
    reconciled = {}  # (asset, standard, ERC-1155 token id) -> (balance change, status)
    for (asset, standard, token_id), got in explained.items():
        if standard == "native":
            actual = balance(url, wallet, end_b) - balance(url, wallet, start_b - 1)
        else:
            after = token_balance(url, asset, wallet, end_b, token_id)
            before = token_balance(url, asset, wallet, start_b - 1, token_id)
            actual = None if None in (after, before) else after - before
        if actual is None:
            status = "balance unreadable"
        elif actual == got:
            status = "OK"
        elif actual == 0 and standard != "native":
            status = UNCONFIRMED
        else:
            status = f"MISMATCH by {actual - got}"
        reconciled[(asset, standard, token_id)] = (actual, status)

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
          f"{len(bnb_blocks)} other blocks with a BNB balance change, {len(own)} logs emitted by the wallet, "
          f"{traced} blocks traced", file=sys.stderr)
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
              "in the BNB reconciliation. Authorizations it signs raise its nonce without a sent transaction",
              file=sys.stderr)
    elif has_code:
        print("# warning: the wallet is a contract, so its sends do not raise its nonce. Transactions in which its "
              "code emitted an event were traced; value it moved without emitting one shows only in the BNB "
              "reconciliation", file=sys.stderr)
    if failed_traces:
        print(f"# warning: debug_traceTransaction failed for {len(failed_traces)} transactions; internal BNB "
              "transfers in them rely on the block reconciliation", file=sys.stderr)
    if unexplained:
        print(f"# warning: {len(unexplained)} blocks have BNB balance changes nothing found explains "
              "(see the unexplained rows)", file=sys.stderr)
    if unverified:
        print(f"# warning: {unverified} transfer rows are for assets whose balance change does not confirm them "
              "(balance_verified false); treat them as unconfirmed", file=sys.stderr)
    fake = sum(1 for _, status in reconciled.values() if status == UNCONFIRMED)
    if fake:
        print(f"# warning: {fake} tokens emitted Transfer events naming the wallet that moved no balance "
              "(fake-transfer pattern of airdrop spam and address poisoning)", file=sys.stderr)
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
    print_admin_summary(admin_rows)
    if not holder_flag_views(url)[len(HOLDER_FLAGS):]:
        print("# warning: the endpoint has no web3_sha3, so frozen(address) (USD1 and FDUSD style) is not read",
              file=sys.stderr)
    for (asset, view, kind, read), changes in zip(checks, state):
        name = token_info(url, asset)[0] or asset
        target = " for the wallet" if kind == "holder" else ""
        print(f"# state {name} {view}{target}: {read(start_b - 1)} -> {read(end_b)}, {len(changes)} changes",
              file=sys.stderr)
    if state_rows:
        print(f"# warning: {len(state_rows)} freeze, blacklist, or pause changes were found from state with no known "
              "event in their block (admin rows with discovered_by state_change); bnb-admin-state.py names the "
              "call that made each", file=sys.stderr)
    for asset, (paused, view, frozen) in sorted(statuses.items()):
        if (paused, frozen) != (None, None):
            name = token_info(url, asset)[0] or asset
            print(f"# status at block {end_b}: {name} ({asset}) paused {paused}, wallet blacklisted or frozen "
                  f"{frozen}" + (f" ({view})" if view else ""), file=sys.stderr)
            if paused or frozen:
                print(f"# warning: the wallet cannot move its {name} at the end of the window", file=sys.stderr)


def staking_report(url, wallet, chain, start_b, end_b, workers, chunk):
    """The wallet's native staking in blocks [start_b, end_b]: its StakeHub events and its position with every validator."""
    w = topic(wallet)
    with ThreadPoolExecutor(workers) as pool:
        logs = logs_matching(pool, url, [
            {"address": STAKE_HUB, "topics": [[DELEGATED, UNDELEGATED, CLAIMED], None, w]},  # delegator is topic 2
            {"address": STAKE_HUB, "topics": [REDELEGATED, None, None, w]},                 # delegator is topic 3
        ], start_b, end_b, chunk)
        list(pool.map(lambda n: header(url, n), {num(log["blockNumber"]) for log in logs}))
        rows = sorted(pool.map(lambda log: staking_row(url, chain, wallet, log), logs), key=lambda r: r[:2])

        # Every validator, not only those in the window's events: a position with no activity still earns rewards.
        credits = credit_contracts(url, end_b)
        for _, _, row in rows:
            for credit, validator in ((row["credit_contract"], row["validator"]),
                                      (row["credit_contract_to"], row["validator_to"])):
                if credit:
                    credits.setdefault(credit, validator)
        positions = dict(zip(credits, pool.map(
            lambda c: (position(url, c, wallet, start_b - 1), position(url, c, wallet, end_b)), credits)))
        blacklisted = call_uint(url, STAKE_HUB, STAKING_BLACKLIST_FLAG + w[2:], hex(end_b))
        paused = call_uint(url, STAKE_HUB, STAKING_PAUSED_FLAG, hex(end_b))
    held = {c: p for c, p in positions.items() if any(p[0]) or any(p[1])}
    blacklisted = None if blacklisted is None else bool(blacklisted)
    paused = None if paused is None else bool(paused)

    for _, _, row in rows:
        print(json.dumps(row), flush=True)
    end_head, start_head = header(url, end_b), header(url, start_b - 1)
    for credit, (before, after) in sorted(held.items()):
        print(json.dumps({
            "record": "stake_status", "chain": chain, "block_number": end_b, "block_hash": end_head["hash"],
            "timestamp_utc": iso(num(end_head["timestamp"])), "start_block_number": start_b - 1,
            "start_block_hash": start_head["hash"], "delegator": wallet, "validator": credits[credit],
            "credit_contract": credit, "symbol": token_info(url, credit)[0],
            "shares_start": str(before[0]), "shares_end": str(after[0]),
            "pooled_bnb_start_wei": str(before[1]), "pooled_bnb_end_wei": str(after[1]),
            "unbonding_bnb_start_wei": str(before[2]), "unbonding_bnb_end_wei": str(after[2]),
            "unbond_requests_end": after[3], "source": SOURCE}), flush=True)
    print(json.dumps(status_row(url, chain, STAKE_HUB, end_b, paused=paused, holder=wallet,
                                holder_frozen=blacklisted, scope="staking")), flush=True)

    totals = Counter()
    for _, _, row in rows:
        totals[row["action"]] += int(row["bnb_amount_wei"])
    counts = Counter(row["action"] for _, _, row in rows)
    print(f"# staking: {counts['delegate']} delegate, {counts['undelegate']} undelegate, "
          f"{counts['redelegate']} redelegate, {counts['claim']} claim events with the wallet as delegator; "
          f"positions with {len(held)} of {len(credits)} validators", file=sys.stderr)
    for credit, (before, after) in sorted(held.items()):
        name = token_info(url, credit)[0] or credit
        print(f"# staking position {name} (validator {credits[credit]}, credit {credit}): shares {before[0]} -> "
              f"{after[0]}, pooled BNB {bnb(before[1])} -> {bnb(after[1])}, unbonding BNB {bnb(before[2])} -> "
              f"{bnb(after[2])}", file=sys.stderr)

    pooled_start = sum(p[0][1] for p in held.values())
    pooled_end = sum(p[1][1] for p in held.values())
    unbonding_start = sum(p[0][2] for p in held.values())
    unbonding_end = sum(p[1][2] for p in held.values())
    rewards = pooled_end - pooled_start - totals["delegate"] + totals["undelegate"]
    print(f"# staked BNB: pooled {bnb(pooled_start)} -> {bnb(pooled_end)}, delegated {bnb(totals['delegate'])}, "
          f"undelegated {bnb(totals['undelegate'])} -> rewards accrued about {bnb(rewards)} (estimate: also absorbs "
          "redelegation fees and share rounding)", file=sys.stderr)
    expected = totals["undelegate"] - totals["claim"]
    actual = unbonding_end - unbonding_start
    status = "OK" if actual == expected else f"MISMATCH by {actual - expected}"
    print(f"# unbonding BNB: {bnb(unbonding_start)} -> {bnb(unbonding_end)}, undelegated "
          f"{bnb(totals['undelegate'])}, claimed {bnb(totals['claim'])} -> {status}", file=sys.stderr)
    print(f"# status at block {end_b}: StakeHub paused {paused}, wallet on the staking blacklist {blacklisted}",
          file=sys.stderr)
    if blacklisted or paused:
        print("# warning: the wallet cannot delegate, undelegate, or claim unbonded BNB at the end of the window",
              file=sys.stderr)
    if not credits:
        print("# warning: StakeHub.getValidators returned nothing, so staking positions were not read", file=sys.stderr)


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
                "account": to if kind == "mint" else frm, "event": event, "source": SOURCE}))
        admin_rows = [admin_row(url, chain, log)[1] for log in admin[token]]
        rows += [((row["block_number"], row["log_index"]), row) for row in admin_rows]
        paused, owner = token_paused(url, token, end_b), token_owner(url, token, end_b)
        rows.append(((end_b, END_OF_BLOCK), status_row(url, chain, token, end_b, paused=paused, owner=owner)))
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


def addresses(parser, option, value):
    """The lowercase addresses in a comma-separated option. Anything that is not 0x and 40 hex characters, such
    as an Aptos address or a value left empty by an unset shell variable, stops the run with a usage error."""
    out = [addr(a.strip()) for a in (value or "").split(",") if a.strip()]
    for a in out:
        if not ADDRESS.fullmatch(a):
            parser.error(f"{option}: {a!r} is not a BNB Smart Chain address (0x and 40 hex characters)")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="wallet to report on")
    parser.add_argument("--supply-tokens", default="",
                        help="token contracts whose every mint, burn, and admin event to report, comma-separated")
    parser.add_argument("--watch-tokens", default="",
                        help="token contracts on which to check the wallet's freeze or blacklist flag and the paused "
                             "flag even if the wallet did not move them, comma-separated; USD1 and FDUSD are always "
                             "checked on mainnet")
    parser.add_argument("--start", default=DEFAULT_START, help="ISO-8601 UTC start time")
    parser.add_argument("--end", help="ISO-8601 UTC end time; defaults to the latest finalized block")
    parser.add_argument("--start-block", type=int, help="first block of the window, in place of --start")
    parser.add_argument("--end-block", type=int, help="last block of the window, in place of --end")
    parser.add_argument("--log-chunk", type=int, default=10_000, help="blocks per eth_getLogs request")
    parser.add_argument("--workers", type=int, default=8, help="concurrent requests")
    args = parser.parse_args()
    wallets = addresses(parser, "--address", args.address)
    if len(wallets) > 1:
        parser.error("--address takes one wallet; run the script once per wallet")
    tokens = addresses(parser, "--supply-tokens", args.supply_tokens)
    watch_tokens = addresses(parser, "--watch-tokens", args.watch_tokens)
    if not wallets and not tokens:
        parser.error("give --address, --supply-tokens, or both")

    url = bsc_url()
    chain_id, chain, native, start_b, end_b = window(url, args.start, args.end, args.start_block, args.end_block)
    wrapped = {WBNB} if chain_id == BSC else set()
    watch = set(watch_tokens) | set(FREEZABLE.get(chain_id, ()))
    if wallets:
        wallet = wallets[0]
        report(url, wallet, chain_id, chain, native, wrapped, start_b, end_b, args.workers, args.log_chunk, watch)
        staking_report(url, wallet, chain, start_b, end_b, args.workers, args.log_chunk)
    if tokens:
        supply_report(url, chain, tokens, wrapped, start_b, end_b, args.workers, args.log_chunk)


if __name__ == "__main__":
    main()
