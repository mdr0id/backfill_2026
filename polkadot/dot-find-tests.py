#!/usr/bin/env python3
"""
Finds public Polkadot Asset Hub accounts for the dot-report.py tests in recent blocks, and prints shell exports.

  transfers  T2: an account without proxies that signed a DOT transfer and still exists after it, so its nonce rose.
             T3: an account that received USDT (USDC where no USDT transfer is in the blocks read)
  admin      T4: a proxy added or removed. T5: an asset account frozen, blocked or thawed; where no such event is in
             the blocks read, a USDT or USDC holder whose status is Frozen or Blocked now, and the 2026 block where
             that status was set
  freezes    T5 across every asset: reads the Assets.Account entry of every holder of every asset for a status of
             Frozen or Blocked, and every Assets.Asset entry for a status of Frozen, then finds the block where each
             status was set, in 2026 where there is one. T5 is a frozen or blocked holder; T5B is a frozen asset.
             Where every status was set before 2026, it finds the block anyway, searching back to the earliest block
             with state, and marks it T5_BEFORE_2026=1: outside R1, but it tests the report's admin row

Each pick is checked against state read at the block before and at the block itself: the nonce rose, the balance
moved, the proxy appeared or went, the status changed. That before-and-after reading is what the report's rows are
compared with. Progress and the checks go to stderr; only export lines go to stdout. The endpoint URL is read from
QN_DOT_URL and never printed.

Usage
  python3 polkadot/dot-find-tests.py transfers [--blocks 300] > out/dot_test_wallets.env
  python3 polkadot/dot-find-tests.py admin [--blocks 3000] [--holder-pages 30] > out/dot_admin_tests.env
  python3 polkadot/dot-find-tests.py freezes [--holder-pages 1000] > out/dot_freeze_tests.env
"""
import argparse
import collections
import functools
import importlib.util
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

spec = importlib.util.spec_from_file_location(
    "dot_report", os.path.join(os.path.dirname(os.path.abspath(__file__)), "dot-report.py"))
dot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dot)

USDT, USDC = 1984, 1337
HOLDER_STATUS = {"01": "Frozen", "02": "Blocked"}  # AssetAccount status byte, after the 16-byte balance
EXPECT = {"Frozen": "account_frozen", "Blocked": "account_blocked"}


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def recent(blocks):
    """(height, hash, events) for the last `blocks` finalized blocks, fetched 8 at a time and decoded in order."""
    top = dot.finalized_height()
    heights = range(top - blocks, top + 1)
    events_key = dot.storage_key("System", "Events")

    def fetch(n):
        h = dot.block_hash(n)
        dot.spec_at(h)
        dot.storage(h, events_key)
        return n, h

    with ThreadPoolExecutor(8) as pool:
        pairs = list(pool.map(fetch, heights))
    log(f"read the events of heights {heights[0]}..{heights[-1]}")
    for n, h in pairs:
        yield n, h, dot.events(h)


def entries(prefix, pages, head):
    """(key, value) of every storage entry under a prefix at a block, 1,000 keys a page, at most `pages` pages."""
    start = None
    for _ in range(pages):
        keys = dot.rpc("state_getKeysPaged", [prefix, 1000, start, head])
        for i in range(0, len(keys), 200):
            for changes in dot.rpc("state_queryStorageAt", [keys[i:i + 200], head]):
                yield from changes["changes"]
        if len(keys) < 1000:
            return
        start = keys[-1]
    log(f"stopped after {pages} pages of {prefix[:20]}…; raise --holder-pages to read the rest")


def holder_status(value):
    """Frozen or Blocked from a raw AssetAccount value, or None where the holder is Liquid."""
    return HOLDER_STATUS.get(value[34:36]) if value and len(value) >= 36 else None


def start_2026():
    return dot.height_at(dot.to_ms(dot.DEFAULT_START), dot.finalized_height())


@functools.lru_cache(maxsize=None)
def earliest_state():
    """The first block whose state the endpoint returns (binary search on Timestamp.Now)."""
    lo, hi = 1, start_2026()
    while lo < hi:
        mid = (lo + hi) // 2
        if dot.block_time_ms(mid) is None:
            lo = mid + 1
        else:
            hi = mid
    return lo


def changes_from(read_status, lo):
    """(height, before, after) for each change in read_status from block lo to the head."""
    return dot.value_changes(read_status, lo, dot.finalized_height())


def holder_reader(asset, who):
    """A holder's status at a block: Liquid, Frozen or Blocked. Older runtimes stored a frozen flag, not a status."""
    def status_at(m):
        v = dot.read(dot.block_hash(m), "Assets", "Account", dot.asset_key(asset), dot.raw(who))
        if not v:
            return "Liquid"
        if "status" in v:
            return dot.status_name(v["status"])
        return "Frozen" if v.get("is_frozen") else "Liquid"
    return status_at


def asset_reader(asset):
    """An asset's status at a block: Live, Frozen or Destroying, or None before it existed."""
    def status_at(m):
        d = dot.asset_detail(dot.block_hash(m), asset)
        if not d:
            return None
        if "status" in d:
            return dot.status_name(d["status"])
        return "Frozen" if d.get("is_frozen") else "Live"
    return status_at


def transfers(blocks):
    head = dot.block_hash(dot.finalized_height())
    senders, t3 = [], {}
    for n, h, evs in recent(blocks):
        payers = {(ext, dot.norm(a.get("who"))) for _, ext, name, a in evs
                  if ext is not None and name == "TransactionPayment.TransactionFeePaid"}
        for _, ext, name, a in evs:
            if name == "Balances.Transfer" and len(senders) < 20:
                frm, to = dot.norm(a.get("from")), dot.norm(a.get("to"))
                if frm and frm != to and (ext, frm) in payers and frm not in {s[0] for s in senders}:
                    senders.append((frm, n, int(a["amount"])))
            if name == "Assets.Transferred" and dot.as_int(a.get("asset_id")) in (USDT, USDC):
                asset, frm, to = dot.as_int(a["asset_id"]), dot.norm(a.get("from")), dot.norm(a.get("to"))
                if frm and to and frm != to and asset not in t3:
                    t3[asset] = (to, n, frm, int(a["amount"]))

    t2 = None
    for frm, n, amount in senders:
        if dot.proxies(head, frm):
            log(f"skip T2 {dot.ss58(frm)}: has proxies")
            continue
        n0 = dot.account_data(dot.block_hash(n - 1), frm)[0]
        n1, exists = (lambda d: (d[0], d[4]))(dot.account_data(dot.block_hash(n), frm))
        if not exists:
            log(f"skip T2 {dot.ss58(frm)} at {n}: the account was reaped by its transfer, which resets the nonce")
            continue
        if n1 <= n0:
            log(f"skip T2 {dot.ss58(frm)} at {n}: nonce {n0} -> {n1} did not rise")
            continue
        t2 = (frm, n, amount)
        log(f"T2: {dot.ss58(frm)} sent {dot.scaled(amount, dot.DOT_DECIMALS)} DOT at height {n}")
        log(f"T2 independent check: nonce {n0} at {n - 1}, {n1} at {n} -> rose; the account still exists")
        print(f"export T2={dot.ss58(frm)} T2_H={n}")
        break
    if t2 is None:
        log("T2: no account without proxies signed a DOT transfer and kept its account in these blocks; run again")
    asset = USDT if USDT in t3 else USDC if USDC in t3 else None
    if asset:
        to, n, frm, amount = t3[asset]
        symbol, decimals = dot.asset_metadata(asset)
        b0, b1 = (dot.holding(dot.block_hash(m), asset, to) for m in (n - 1, n))
        moved = (b1[0] if b1 else 0) - (b0[0] if b0 else 0)
        log(f"T3: {dot.ss58(to)} received {dot.scaled(amount, decimals)} {symbol} from {dot.ss58(frm)} at height {n}")
        log(f"T3 independent check: {symbol} balance {b0[0] if b0 else 0} at {n - 1}, {b1[0] if b1 else 0} at {n}, "
            f"change {moved} (the event says {amount}; they differ only where the block has more than one transfer "
            f"for this account)")
        print(f"export T3={dot.ss58(to)} T3_ASSET={asset} T3_H={n} T3_AMOUNT={amount} T3_FROM={dot.ss58(frm)}")
    else:
        log("T3: no USDT or USDC transfer in these blocks; run again or raise --blocks")


def frozen_holder(asset, pages, head):
    """(public key, status) of the first holder of an asset whose Assets.Account status is Frozen or Blocked."""
    seen = 0
    for key, value in entries(dot.storage_key("Assets", "Account", dot.asset_key(asset)), pages, head):
        seen += 1
        status = holder_status(value)
        if status:
            return "0x" + key[-64:], status
    log(f"T5: none of the {seen} {dot.asset_metadata(asset)[0]} holders read is Frozen or Blocked")
    return None


def admin(blocks, pages):
    t4 = t5 = None
    for n, h, evs in recent(blocks):
        before = dot.block_hash(n - 1)
        for _, ext, name, a in evs:
            if t4 is None and name in ("Proxy.ProxyAdded", "Proxy.ProxyRemoved"):
                who, delegate = dot.norm(a.get("delegator")), dot.norm(a.get("delegatee"))
                entry = (delegate, json.dumps(a.get("proxy_type")), int(a.get("delay") or 0))
                was, now = entry in dot.proxies(before, who), entry in dot.proxies(h, who)
                added = name.endswith("Added")
                if (not was and now) if added else (was and not now):
                    count = sum(1 for _, _, m, b in evs if m.startswith("Proxy.Proxy") and dot.norm(b.get("delegator")) == who)
                    t4 = (who, n, delegate, a.get("proxy_type"), "proxy_added" if added else "proxy_removed", count)
                    log(f"T4: {dot.ss58(who)}: {t4[4]} {dot.ss58(delegate)} type {t4[3]} at height {n}")
                    log(f"T4 independent check: proxy {'present' if was else 'absent'} at {n - 1}, "
                        f"{'present' if now else 'absent'} at {n}; {count} proxy event(s) for this account in the block")
                else:
                    log(f"skip {name} at {n}: Proxy.Proxies does not show the change (was {was}, now {now})")
            if t5 is None and name in ("Assets.Frozen", "Assets.Blocked", "Assets.Thawed"):
                who, asset = dot.norm(a.get("who")), dot.as_int(a.get("asset_id"))
                s0, s1 = (dot.holding(x, asset, who) for x in (before, h))
                s0, s1 = (s0[1] if s0 else "Liquid"), (s1[1] if s1 else "Liquid")
                if s0 != s1:
                    t5 = (who, asset, n, EXPECT.get(s1, "account_thawed"))
                    log(f"T5: {dot.ss58(who)}: {name} on asset {asset} at height {n}")
                    log(f"T5 independent check: status {s0} at {n - 1}, {s1} at {n}")
        if t4 and t5:
            break

    if t5 is None:
        log("T5: no freeze, block or thaw event in these blocks; looking for a USDT or USDC holder that is frozen now")
        head = dot.block_hash(dot.finalized_height())
        for asset in (USDT, USDC):
            found = frozen_holder(asset, pages, head)
            if not found:
                continue
            who, status = found
            changes = changes_from(holder_reader(asset, who), start_2026() - 1)
            log(f"T5: {dot.ss58(who)} is {status} on asset {asset} now; status changes since 2026-01-01: {changes}")
            if changes:
                m, s0, s1 = changes[-1]
                log(f"T5 independent check: status {s0} at {m - 1}, {s1} at {m}")
                t5 = (who, asset, m, EXPECT.get(s1, "account_thawed"))
            else:
                log("T5: the status was set before 2026; run the freezes mode, which also finds older changes")
                t5 = (who, asset, "", "status_only")
            break

    if t4:
        who, n, delegate, ptype, expect, count = t4
        print(f"export T4={dot.ss58(who)} T4_H={n} T4_DELEGATE={dot.ss58(delegate)} T4_EXPECT={expect} T4_N={count}")
    else:
        log("T4: no proxy added or removed in these blocks; run again or raise --blocks")
    if t5:
        who, asset, n, expect = t5
        print(f"export T5={dot.ss58(who)} T5_ASSET={asset} T5_H={n} T5_EXPECT={expect}")
    else:
        log("T5: no frozen or blocked account found; run the freezes mode, which reads every asset")


def freezes(pages):
    head = dot.block_hash(dot.finalized_height())
    in_2026 = start_2026()

    # Holders: the key is the Assets.Account prefix, blake2_128 and the asset ID, then blake2_128 and the account
    holders, seen = [], 0
    for key, value in entries(dot.storage_key("Assets", "Account"), pages, head):
        seen += 1
        status = holder_status(value)
        if status:
            asset = int.from_bytes(bytes.fromhex(key[2 + 64 + 32:2 + 64 + 32 + 8]), "little")
            holders.append(("0x" + key[-64:], asset, status))
    counts = collections.Counter((asset, status) for _, asset, status in holders)
    log(f"T5: read {seen} asset accounts across every asset; {len(holders)} are Frozen or Blocked: " +
        ", ".join(f"asset {a} ({dot.asset_metadata(a)[0]}) {s} {c}" for (a, s), c in sorted(counts.items())))

    picked = None  # (who, asset, height, before, after, in 2026)
    for who, asset, status in holders:
        changes = changes_from(holder_reader(asset, who), in_2026 - 1)
        if changes:
            m, s0, s1 = changes[-1]
            log(f"T5: {dot.ss58(who)} on asset {asset}: {s0} -> {s1} at {m}, in 2026")
            picked = (who, asset, m, s0, s1, True)
            break
    if picked is None and holders:
        lo = earliest_state()
        log(f"T5: every frozen or blocked holder read was set before 2026; searching from block {lo}, the earliest "
            f"with state on this endpoint")
        for who, asset, status in holders[:10]:
            changes = changes_from(holder_reader(asset, who), lo)
            log(f"  {dot.ss58(who)} on asset {asset} ({dot.asset_metadata(asset)[0]}) {status}: changes from {lo}: "
                f"{[(m, s0, s1) for m, s0, s1 in changes]}")
            if changes:
                m, s0, s1 = changes[-1]
                picked = (who, asset, m, s0, s1, False)
                break

    # Assets: the Assets.Asset value is decoded with the runtime, since its status field follows variable fields
    frozen_assets = []
    for key, value in entries(dot.storage_key("Assets", "Asset"), pages, head):
        detail = dot.decode(head, "Assets", "Asset", value) if value else None
        if detail and dot.status_name(detail.get("status")) == "Frozen":
            frozen_assets.append(int.from_bytes(bytes.fromhex(key[-8:]), "little"))
    log(f"T5B: {len(frozen_assets)} assets are Frozen: " +
        ", ".join(f"{a} ({dot.asset_metadata(a)[0]})" for a in frozen_assets[:20]))

    picked_b = None  # (asset, height, before, after, in 2026)
    for lo, label in ((in_2026 - 1, "2026"), (earliest_state(), "the earliest block with state")):
        for asset in frozen_assets[:20]:
            changes = changes_from(asset_reader(asset), lo)
            log(f"  asset {asset} ({dot.asset_metadata(asset)[0]}): changes from {label}: {changes}")
            if changes:
                m, s0, s1 = changes[-1]
                picked_b = (asset, m, s0, s1, lo >= in_2026 - 1)
                break
        if picked_b:
            break

    if picked:
        who, asset, m, s0, s1, current = picked
        log(f"T5 independent check: status {s0} at {m - 1}, {s1} at {m}" + ("" if current else " (before 2026)"))
        print(f"export T5={dot.ss58(who)} T5_ASSET={asset} T5_H={m} T5_EXPECT={EXPECT.get(s1, 'account_thawed')} "
              f"T5_BEFORE_2026={0 if current else 1}")
    elif holders:
        who, asset, status = holders[0]
        log("T5: no status change found for these holders on this endpoint; the test checks the status row only")
        print(f"export T5={dot.ss58(who)} T5_ASSET={asset} T5_H= T5_EXPECT=status_only T5_BEFORE_2026=1")
    else:
        log("T5: no holder of any asset is Frozen or Blocked")
    if picked_b:
        asset, m, s0, s1, current = picked_b
        log(f"T5B independent check: asset status {s0} at {m - 1}, {s1} at {m}" + ("" if current else " (before 2026)"))
        print(f"export T5B_ASSET={asset} T5B_H={m} T5B_BEFORE_2026={0 if current else 1}")
    else:
        log("T5B: no change found in the status of the frozen assets on this endpoint")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("transfers", "admin", "freezes"))
    parser.add_argument("--blocks", type=int, help="recent blocks to read (default 300 for transfers, 3000 for admin)")
    parser.add_argument("--holder-pages", type=int, help="pages of 1,000 storage entries to read "
                                                         "(default 30 per asset for admin, 1000 for freezes)")
    args = parser.parse_args()
    dot.connect()
    if args.mode == "transfers":
        transfers(args.blocks or 300)
    elif args.mode == "admin":
        admin(args.blocks or 3000, args.holder_pages or 30)
    else:
        freezes(args.holder_pages or 1000)


if __name__ == "__main__":
    main()
