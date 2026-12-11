#!/usr/bin/env python3
"""
Finds BNB Smart Chain wallets to test bnb-report.py's staking checks on, from recent StakeHub events,
and prints the bnb-report.py command for each test (see README.md, "Tests to run").

  T2 delegate   a wallet with a recent Delegated event: checks its staking row, the st<Validator> share
                mint, and the BNB it sent to StakeHub
  T3 claim      a wallet with a recent Claimed event: checks the unbonding reconciliation and the BNB
                paid back in an internal call
  T4 dormant    a wallet that delegated 30+ days ago, still has at least 0.01 BNB staked with that
                validator, and sent nothing in the last 7 days: checks that rewards show in
                stake_status with no transfer events

The window is the UTC day of the event for T2 and T3, and the last 7 full UTC days for T4. A window
that would end after now is left open, so it runs to the latest finalized block; pin --end before
rerunning it so the blocks stay the same.

Usage
  export QN_BSC_URL=https://<name>.bsc.quiknode.pro/<token>/
  python bnb/find-test-wallets.py [--count 3] [--max-blocks 2000000]

Searches back from the chain head in 10,000-block eth_getLogs requests, up to --max-blocks per search
(default 2,000,000, about 10 days of blocks). The T4 checks read nonces at a past block, so they need an
archive endpoint.
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

STAKE_HUB = "0x0000000000000000000000000000000000002002"
DEAD = "0x000000000000000000000000000000000000dead"  # createValidator locks 1 BNB for it with a Delegated event
DELEGATED = "0x24d7bda8602b916d64417f0dbfe2e2e88ec9b1157bd9f596dfdb91ba26624e04"  # Delegated(address indexed operatorAddress, address indexed delegator, uint256 shares, uint256 bnbAmount)
CLAIMED = "0xf7a40077ff7a04c7e61f6f26fb13774259ddf1b6bce9ecf26a8276cdd3992683"    # Claimed(address indexed operatorAddress, address indexed delegator, uint256 bnbAmount)
GET_CREDIT_CONTRACT = "0xdbda7fb3"  # StakeHub getValidatorCreditContract(address operatorAddress)
GET_POOLED_BNB = "0x0913db47"       # StakeCredit getPooledBNB(address): shares at the current exchange rate
MIN_STAKE = 10 ** 16                # 0.01 BNB: dust positions of a few wei earn no visible rewards
BLOCKS_PER_DAY = 192_000            # 0.45-second blocks since the Fermi hard fork (2026-01-14 02:30 UTC)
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
                raise RuntimeError(f"{method}: {out['error'].get('code')} {out['error'].get('message')}")
            return out["result"]
        time.sleep(2 ** attempt)  # rate limited or upstream error: back off and retry
    raise_for_status(resp)


def num(value):
    return int(value, 16) if value and value != "0x" else 0


def word(a):
    return a.lower()[2:].rjust(64, "0")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def stake_events(url, topic0, newest, max_blocks, count):
    """Up to `count` (delegator, validator, block) from StakeHub events, one per delegator, newest first, at or below block `newest`."""
    found, seen, hi = [], set(), newest
    while len(found) < count and hi > max(newest - max_blocks, 0):
        lo = max(hi - 9_999, 0)
        logs = rpc(url, "eth_getLogs", {"address": STAKE_HUB, "fromBlock": hex(lo), "toBlock": hex(hi),
                                        "topics": [topic0]})
        for log in sorted(logs, key=lambda log: num(log["blockNumber"]), reverse=True):
            delegator = "0x" + log["topics"][2][-40:]
            if delegator != DEAD and delegator not in seen and len(found) < count:
                seen.add(delegator)
                found.append((delegator, "0x" + log["topics"][1][-40:], num(log["blockNumber"])))
        hi = lo - 1
    return found


def block_time(url, n):
    return datetime.fromtimestamp(num(rpc(url, "eth_getBlockByNumber", hex(n), False)["timestamp"]), timezone.utc)


def command(wallet, start, end, now, name):
    """The bnb-report.py command for one test, leaving the window open where its end is still in the future."""
    window = f"--start {iso(start)}" + (f" --end {iso(end)}" if end <= now else "")
    return f"python bnb/bnb-report.py --address {wallet} {window} > out/{name}.jsonl 2> out/{name}.log"


def staked_bnb(url, delegator, validator):
    """The BNB the delegator has staked with the validator now (shares at the current exchange rate), or 0."""
    try:
        credit = num(rpc(url, "eth_call", {"to": STAKE_HUB, "data": GET_CREDIT_CONTRACT + word(validator)}, "latest"))
        if not credit:
            return 0
        out = rpc(url, "eth_call", {"to": "0x" + format(credit, "040x"), "data": GET_POOLED_BNB + word(delegator)},
                  "latest")
    except RuntimeError:
        return 0
    return num(out[:66])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--count", type=int, default=3, help="wallets to find per test")
    parser.add_argument("--max-blocks", type=int, default=2_000_000, help="blocks to search back per test")
    args = parser.parse_args()

    url = bsc_url()
    chain_id = num(rpc(url, "eth_chainId"))
    if chain_id != 56:
        sys.exit(f"QN_BSC_URL is not BNB Smart Chain mainnet (chain id {chain_id}).")
    latest = num(rpc(url, "eth_blockNumber"))
    now = datetime.now(timezone.utc)
    print(f"# head block {latest} at {iso(block_time(url, latest))}; run these from the repo root after mkdir -p out")

    for test, topic0 in (("t2_delegate", DELEGATED), ("t3_claim", CLAIMED)):
        events = stake_events(url, topic0, latest, args.max_blocks, args.count)
        print(f"\n# {test}: {len(events)} wallets")
        for i, (delegator, validator, n) in enumerate(events, 1):
            at = block_time(url, n)
            start = at.replace(hour=0, minute=0, second=0, microsecond=0)
            print(f"# {delegator}: {'delegated to' if topic0 == DELEGATED else 'claimed from'} validator {validator} "
                  f"at block {n}, {iso(at)}")
            print(command(delegator, start, start + timedelta(days=1), now, f"{test}_{i}"))

    # Dormant: delegated at least 30 days back, at least MIN_STAKE still staked, and no sends in about the last 7 days.
    week_ago = latest - 7 * BLOCKS_PER_DAY
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    dormant = []
    for delegator, validator, n in stake_events(url, DELEGATED, latest - 30 * BLOCKS_PER_DAY, args.max_blocks,
                                                args.count * 10):
        nonce_then = num(rpc(url, "eth_getTransactionCount", delegator, hex(week_ago)))
        nonce_now = num(rpc(url, "eth_getTransactionCount", delegator, hex(latest)))
        if nonce_then != nonce_now:
            continue
        staked = staked_bnb(url, delegator, validator)
        if staked >= MIN_STAKE:
            dormant.append((delegator, validator, n, staked))
        if len(dormant) == args.count:
            break
    print(f"\n# t4_dormant: {len(dormant)} wallets")
    for i, (delegator, validator, n, staked) in enumerate(dormant, 1):
        print(f"# {delegator}: delegated to validator {validator} at block {n}, {iso(block_time(url, n))}; "
              f"{staked / 10 ** 18:.4f} BNB staked now; no sends since block {week_ago}")
        print(command(delegator, end - timedelta(days=7), end, now, f"t4_dormant_{i}"))
    if len(dormant) < args.count:
        print("# fewer dormant wallets than asked for: raise --max-blocks to search further back", file=sys.stderr)


if __name__ == "__main__":
    main()
