#!/usr/bin/env python3
"""
Compare the Quicknode Streams rows in Postgres with aptos-report.py's rows over the same blocks.

The stream side is the data column of the stream's table, one message per line:
  psql "$PG" -At -c "SELECT data FROM public.aptos_streams ORDER BY from_block_number" > aptos_stream.jsonl

The RPC side is aptos-report.py's JSON Lines output over exactly the stream's blocks (--start-block and
--end-block): one --address run per wallet in the filter's WALLETS, whose rows do not name the wallet, so each
is given with its address, and a --supply-assets run for the filter's ASSETS.

Checks:
  blocks   every block in the stream's range arrived, each block's first version follows the previous block's
           last, and each block's payload held every transaction in its version range
  rows     every transfer, fee, and supply row pairs one for one with a row on the other side by its place on
           chain (wallet, version, and event index for a transfer; wallet and version for a fee; asset and
           version for a supply change), and the fields both sides fill in agree
  admin    every admin row aptos-report.py found has a state write in the stream in the same transaction:
           for a framework freeze, the wallet's store with the new flag; for anything else, a write at one of
           the asset's watched addresses or a table item naming the wallet. Each change the stream shows
           between two writes of a tracked wallet's store flag, or of a watched object's owner, has an admin row.
           For an issuer freeze or blocklisting (an admin row read through an issuer view), it also counts
           whether a write in the transaction names the wallet: a table item keyed by it, or a resource whose
           wallets field lists it. An unfreeze removes the wallet from an inline list, so only a table item
           can name it; the count is reported, not treated as a difference

Fields only one side has are not compared: wallet, discovered_by, and source differ by design. The stream
leaves symbol and amount null for assets outside its ASSETS list (other than APT), since those need a state
read. Numbers the stream delivers as strings are compared as numbers.

A state write with no admin row is counted, not treated as a difference: an issuer can rewrite a resource
without changing a control, and a wallet's store is written with every deposit and withdrawal.

Usage
  python compare-aptos.py --stream aptos_stream.jsonl --supply cmp_supply.jsonl \\
      --wallet 0x... cmp_wallet1.jsonl --wallet 0x... cmp_wallet2.jsonl
  python compare-aptos.py --print-config cmp_supply.jsonl [more runs]

Exits 1 when anything differs.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict

RECORDS = ("transfer", "fee", "supply")
SKIP = {"wallet", "discovered_by", "source"}
STREAM_MAY_LEAVE_NULL = {"symbol", "amount"}
FRAMEWORK = {"0x" + f"{i:x}".rjust(64, "0") for i in range(16)}
HOLDER = re.compile(r"\((0x[0-9a-f]+)\)")
HOLDER_ACTIONS = {"frozen", "unfrozen", "blocklisted", "unblocklisted"}
SHOW = 20  # differences printed per check


def apt(addr):
    return "0x" + addr.lower().removeprefix("0x").rjust(64, "0")


def read_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip() and not line.startswith("#")]


def messages(path):
    """Stream messages, whether each line holds one filter output or a list of them."""
    for item in read_jsonl(path):
        yield from item if isinstance(item, list) else [item]


def canon(v):
    """A value with integer strings read as integers, so "151" from the stream equals 151 from the RPC side."""
    if isinstance(v, str) and re.fullmatch(r"-?\d+", v):
        return int(v)
    if isinstance(v, dict):
        return {k: canon(x) for k, x in v.items()}
    if isinstance(v, list):
        return [canon(x) for x in v]
    return v


def key(row, wallet):
    """Where a row sits on chain, which both sides fill in the same way."""
    r = row["record"]
    if r == "transfer":
        return (r, wallet, row["version"], row.get("event_index"))
    if r == "fee":
        return (r, wallet, row["version"])
    return (r, row["asset"], row["version"])


def differences(stream_row, rpc_row):
    out = {}
    for field in sorted(set(stream_row) | set(rpc_row)):
        if field in SKIP:
            continue
        s, r = canon(stream_row.get(field)), canon(rpc_row.get(field))
        if s is None and field in STREAM_MAY_LEAVE_NULL:
            continue
        if s != r:
            out[field] = {"stream": stream_row.get(field), "rpc": rpc_row.get(field)}
    return out


def check_blocks(msgs):
    """The stream's blocks by height, whether they cover their range completely, and their version range."""
    blocks, ok = {}, True
    for msg in msgs:
        for b in msg.get("blocks", []):
            n = b["block_height"]
            if n in blocks and blocks[n]["block_hash"] != b["block_hash"]:
                print(f"# block {n}: the table holds two hashes, {blocks[n]['block_hash']} and {b['block_hash']}")
                ok = False
            blocks[n] = b
    if not blocks:
        sys.exit("No blocks in the stream file: check that the data column holds the filter's output.")
    first, last = min(blocks), max(blocks)
    missing = [n for n in range(first, last + 1) if n not in blocks]
    gaps = [n for n in range(first + 1, last + 1)
            if n in blocks and n - 1 in blocks and blocks[n]["first_version"] != blocks[n - 1]["last_version"] + 1]
    incomplete = [n for n, b in sorted(blocks.items()) if b["transactions"] != b["last_version"] - b["first_version"] + 1]
    print(f"# stream: blocks {first}..{last} ({len(blocks)} of {last - first + 1}), versions "
          f"{blocks[first]['first_version']}..{blocks[last]['last_version']}, {len(missing)} missing, "
          f"{len(gaps)} version gaps, {len(incomplete)} blocks with an incomplete payload")
    for label, ns in (("missing", missing), ("version gap before", gaps), ("incomplete payload", incomplete)):
        if ns:
            print(f"#   {label}: {', '.join(map(str, ns[:SHOW]))}{' ...' if len(ns) > SHOW else ''}")
    versions = (blocks[first]["first_version"], blocks[last]["last_version"])
    return ok and not (missing or gaps or incomplete), versions


def load_rpc(args, lo, hi):
    """aptos-report.py's rows in the stream's versions. Returns the transfer, fee, and supply rows by key; the
    admin rows, once each (wallet and supply runs can report the same control change); the assets the supply
    runs covered; the (wallet, asset) pairs the wallet runs tracked; every asset any run reported on; and
    whether every row fell inside the stream's versions."""
    rows, admin, outside = defaultdict(list), {}, Counter()
    supply_assets, tracked, watched = set(), set(), set()
    runs = [(path, apt(wallet)) for wallet, path in args.wallet] + [(path, None) for path in args.supply]
    for path, wallet in runs:
        for row in read_jsonl(path):
            r = row["record"]
            if r == "status":
                if row.get("asset"):
                    watched.add(row["asset"])
                    if wallet:
                        tracked.add((wallet, row["asset"]))
                    else:
                        supply_assets.add(row["asset"])
                continue
            if not lo <= row["version"] <= hi:
                outside[path] += 1
                continue
            if r == "admin":
                admin[(row["version"], row["action"], row["asset"], row.get("view"), str(row.get("subject")),
                       row.get("object"), row.get("package"))] = row
            elif r in RECORDS:
                rows[key(row, wallet)].append(row)
    for path, count in outside.items():
        print(f"# warning: {count} rows in {path} fall outside the stream's versions; run aptos-report.py with "
              "--start-block and --end-block set to the stream's first and last block")
    return rows, list(admin.values()), supply_assets, tracked, watched, not outside


def compare_rows(stream_rows, rpc_rows):
    tally = {r: Counter() for r in RECORDS}
    found = {r: [] for r in RECORDS}
    for k in sorted(set(stream_rows) | set(rpc_rows), key=str):
        r, s, p = k[0], stream_rows.get(k, []), rpc_rows.get(k, [])
        tally[r]["stream"] += len(s)
        tally[r]["rpc"] += len(p)
        for a, b in zip(s, p):
            diff = differences(a, b)
            tally[r]["fields differ" if diff else "matched"] += 1
            if diff:
                found[r].append({"difference": "fields differ", "tx_hash": a["tx_hash"], "version": a["version"],
                                 "fields": diff})
        for a in s[len(p):]:
            tally[r]["stream only"] += 1
            found[r].append({"difference": "stream only", **a})
        for b in p[len(s):]:
            tally[r]["rpc only"] += 1
            found[r].append({"difference": "rpc only", **b})
    ok = True
    for r in RECORDS:
        t = tally[r]
        print(f"# {r}: {t['stream']} stream rows, {t['rpc']} RPC rows -> {t['matched']} matched, "
              f"{t['fields differ']} fields differ, {t['stream only']} stream only, {t['rpc only']} RPC only")
        for item in found[r][:SHOW]:
            print(json.dumps(item))
        if len(found[r]) > SHOW:
            print(f"#   ... {len(found[r]) - SHOW} more {r} differences")
        ok = ok and not found[r]
    return ok


def backing(row, writes):
    """The stream's state writes in an admin row's transaction that can carry its change."""
    if row.get("view") is None and row["action"] in ("frozen", "unfrozen"):
        want = row["action"] == "frozen"
        return [s for s in writes if s["state"] == "store_frozen" and s["wallet"] == row["subject"]
                and s["asset"] == row["asset"] and bool(s["frozen"]) == want]
    return [s for s in writes if (s["state"] != "store_frozen" and s.get("asset") and s["asset"] == row["asset"])
            or (s["state"] == "table_item" and s["wallet"] == row.get("subject"))]


def names_wallet(row, writes):
    """Whether a stream write in an issuer holder row's transaction names its wallet: a table item keyed by
    it, or a resource whose data holds it."""
    wallet = row.get("subject")
    return any((s["state"] == "table_item" and s["wallet"] == wallet)
               or (s["state"] == "resource" and wallet in s.get("wallets", [])) for s in writes)


def compare_admin(state, admin, tracked, watched):
    """Each RPC admin row against the stream's state writes in its transaction, and each change the stream
    shows in a tracked store flag or a watched object's owner against the RPC admin rows."""
    by_version, rpc_at = defaultdict(list), defaultdict(list)
    for s in state:
        by_version[s["version"]].append(s)
    for row in admin:
        rpc_at[row["version"]].append(row)
    problems, backed, explained = [], 0, set()
    for row in sorted(admin, key=lambda r: r["version"]):
        match = backing(row, by_version.get(row["version"], []))
        explained |= {id(s) for s in match}
        if match:
            backed += 1
        else:
            problems.append({"difference": "rpc admin row with no stream state write in its transaction", **row})
    holder = [r for r in admin if r.get("view") is not None and r["action"] in HOLDER_ACTIONS]
    named = sum(1 for r in holder if names_wallet(r, by_version.get(r["version"], [])))

    # Changes between consecutive stream writes. The first write of each value has no earlier one to compare.
    last = {}
    for s in sorted(state, key=lambda s: s["version"]):
        if s["state"] == "store_frozen" and (s["wallet"], s["asset"]) in tracked:
            k, value = ("store", s["wallet"], s["asset"]), bool(s["frozen"])
            fits = [r for r in rpc_at[s["version"]] if r.get("view") is None
                    and r["action"] == ("frozen" if value else "unfrozen")
                    and r["subject"] == s["wallet"] and r["asset"] == s["asset"]]
        elif s["state"] == "object_owner" and s["asset"] in watched:
            k, value = ("owner", s["address"]), s["owner"]
            fits = [r for r in rpc_at[s["version"]] if r["action"] in ("ownership_transferred", "package_ownership_transferred")
                    and s["address"] in (r.get("object"), r.get("package")) and r["subject"] == value]
        else:
            continue
        if k in last and last[k] != value and not fits:
            problems.append({"difference": "stream shows a change with no rpc admin row", "previous": last[k], **s})
        last[k] = value

    unexplained = Counter(s["state"] for s in state if id(s) not in explained)
    listed = ", ".join(f"{n} {k}" for k, n in sorted(unexplained.items())) or "none"
    print(f"# admin: {len(admin)} RPC admin rows -> {backed} with a stream state write in the transaction, "
          f"{len(admin) - backed} without; {len(state)} stream state rows, {sum(unexplained.values())} "
          f"with no admin row ({listed})")
    print(f"# admin: {named} of {len(holder)} issuer freeze and blocklist rows have a stream write naming the wallet")
    for item in problems[:SHOW]:
        print(json.dumps(item))
    if len(problems) > SHOW:
        print(f"#   ... {len(problems) - SHOW} more admin differences")
    return not problems


def print_config(paths):
    """The filter's ASSETS entries from aptos-report.py runs: each asset's symbol, decimals, and the addresses
    where its controls live (package, objects on the owner chain, and the addresses its role and pause calls
    and role fields name), from its status row."""
    assets = {}
    for path in paths:
        for row in read_jsonl(path):
            if row["record"] != "status" or not row.get("asset"):
                continue
            control = [row.get("package"), *row.get("objects", {})]
            for name in [*row.get("roles", {}), *row.get("paused", {})]:
                control += HOLDER.findall(name)
            control = [c for c in dict.fromkeys(apt(c) for c in control if c) if c not in FRAMEWORK and c != row["asset"]]
            assets[row["asset"]] = (row.get("symbol"), row.get("decimals"), control)
    print("const ASSETS = normAssets({")
    for asset, (symbol, decimals, control) in sorted(assets.items()):
        print(f'  "{asset}": {{symbol: {json.dumps(symbol)}, decimals: {json.dumps(decimals)},')
        print(f"    control: [{', '.join(json.dumps(c) for c in control)}]}},")
    print("});")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stream", help="the stream table's data column, one JSON message per line")
    parser.add_argument("--wallet", nargs=2, action="append", default=[], metavar=("ADDRESS", "FILE"),
                        help="an aptos-report.py --address run and its wallet; repeat for each wallet")
    parser.add_argument("--supply", action="append", default=[], metavar="FILE",
                        help="an aptos-report.py --supply-assets run")
    parser.add_argument("--print-config", nargs="+", metavar="FILE",
                        help="print the filter's ASSETS from aptos-report.py runs and exit")
    args = parser.parse_args()
    if args.print_config:
        print_config(args.print_config)
        return
    if not args.stream or not (args.wallet or args.supply):
        parser.error("give --stream and at least one --wallet or --supply run")

    msgs = list(messages(args.stream))
    ok, (lo, hi) = check_blocks(msgs)
    rpc_rows, admin, supply_assets, tracked, watched, rpc_ok = load_rpc(args, lo, hi)
    ok = ok and rpc_ok
    wallets = {apt(w) for w, _ in args.wallet}

    stream_rows, state, skipped = defaultdict(list), [], Counter()
    for msg in msgs:
        for row in msg.get("rows", []):
            r = row["record"]
            if r == "state":
                state.append(row)
            elif r in ("transfer", "fee") and row["wallet"] not in wallets:
                skipped[f"{r} rows for wallets with no --wallet run"] += 1
            elif r == "supply" and row["asset"] not in supply_assets:
                skipped["supply rows for assets with no --supply run"] += 1
            elif r in RECORDS:
                stream_rows[key(row, row.get("wallet"))].append(row)
    for what, n in skipped.items():
        print(f"# note: {n} {what} were not compared")
    if any(k[0] == "transfer" and k[3] is None for k in rpc_rows):
        print("# warning: the RPC transfer rows have no event_index; rerun them with the current aptos-report.py")
        ok = False

    ok = compare_rows(stream_rows, rpc_rows) and ok
    ok = compare_admin(state, admin, tracked, watched) and ok
    print(f"# result: {'MATCH' if ok else 'DIFFERENCES'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
