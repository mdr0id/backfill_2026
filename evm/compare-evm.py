#!/usr/bin/env python3
"""
Compare the Quicknode Streams rows in Postgres with evm-report.py's rows over the same blocks.

The stream side is the data column of the stream's table, one message per line:
  psql "$PG" -At -c "SELECT data FROM public.evm_stream ORDER BY (data->>'from_block_number')::bigint" > evm_stream.jsonl

The RPC side is evm-report.py's JSON Lines output for the same window: one run per wallet (--address), whose
rows do not name the wallet, so each is given with its address, and a run for the tokens (--supply-tokens).
Keep each run's stderr beside its output, with the same name ending .log (out/cmp_avax_supply.jsonl and
out/cmp_avax_supply.log): the log's first line names the run's blocks.

Checks:
  window   before anything else, that the stream holds every block of the RPC files' window once and no other
           block. The window comes from each RPC file: the run line its log starts with, and its status rows,
           which sit at the window's last block. Every file must show its first and last block, and all must
           agree. Where not, the compare stops with "# result: NOT COMPARED" before reading any row: a table
           left with another test's rows, a stream that has not finished, or overlapping deliveries would
           otherwise read as missing blocks and rows on one side only
  blocks   each block's parent hash is the previous block's hash, each block's payload had a receipt and a
           trace for every transaction, and the block hashes on the RPC rows are the ones the stream saw
  rows     every transfer, fee, supply, and admin row pairs one for one with a row on the other side by its
           place on chain (transaction, log index or trace address, direction, asset, token id), and the
           fields both sides fill in agree

Fields only one side has are not compared: wallet, discovered_by, and source differ by design;
balance_verified and symbol_flags are RPC only, and spam_suspect is stream only. The stream leaves symbol
and amount null for tokens outside its TOKENS list, and account null on USDT Issue and Redeem, since those
need state reads, so a null there on the stream side is not a difference.

Usage
  python compare-evm.py --stream evm_stream.jsonl --supply evm_cmp_supply.jsonl \\
      --wallet 0x... evm_cmp_wallet1.jsonl --wallet 0x... evm_cmp_wallet2.jsonl

Exits 1 when anything differs, or when the stream does not hold exactly the RPC files' blocks.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from itertools import islice

RECORDS = ("transfer", "fee", "supply", "admin")
SKIP = {"wallet", "discovered_by", "source", "balance_verified", "symbol_flags", "spam_suspect"}
STREAM_MAY_LEAVE_NULL = {"symbol", "amount", "account"}
WINDOW = re.compile(r"blocks (\d+)\.\.(\d+)")  # the run line of an evm-report.py log
SHOW = 20  # differences printed per record type


def read_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip() and not line.startswith("#")]


def messages(path):
    """Stream messages, whether each line holds one filter output or a list of them."""
    for item in read_jsonl(path):
        yield from item if isinstance(item, list) else [item]


def key(row, wallet):
    """Where a row sits on chain, which both sides fill in the same way."""
    r = row["record"]
    if r == "transfer":
        trace = tuple(row["trace_address"]) if row.get("trace_address") is not None else None
        return (r, wallet, row["block_number"], row["tx_hash"], row["direction"], row["asset"], row["token_id"],
                row["log_index"], trace, row.get("withdrawal_index"))
    if r == "fee":
        return (r, wallet, row["block_number"], row["tx_hash"])
    if r == "supply":
        return (r, None, row["block_number"], row["tx_hash"], row["log_index"], row["asset"], row["token_id"])
    return (r, None, row["block_number"], row["tx_hash"], row["log_index"])


def differences(stream_row, rpc_row):
    out = {}
    for field in sorted(set(stream_row) | set(rpc_row)):
        if field in SKIP:
            continue
        s, r = stream_row.get(field), rpc_row.get(field)
        if s is None and field in STREAM_MAY_LEAVE_NULL:
            continue
        if s != r:
            out[field] = {"stream": s, "rpc": r}
    return out


def run_window(path, rows):
    """The first and last blocks a run's rows and log name, as sets: status rows sit at the window's last block,
    and the log beside the file (same name, ending .log) starts with the run's blocks. A wallet run with no
    activity and no flagged tokens has no rows, so the log is what names its window."""
    firsts, lasts = set(), {row["block_number"] for row in rows if row["record"] == "status"}
    log = os.path.splitext(path)[0] + ".log"
    if os.path.exists(log):
        with open(log) as f:
            found = next(filter(None, map(WINDOW.search, f)), None)
        if found:
            firsts.add(int(found[1]))
            lasts.add(int(found[2]))
    return firsts, lasts


def rpc_window(contents):
    """The blocks every RPC file covers, or None, with the reasons printed, where a file does not show its
    first or last block or the files disagree."""
    firsts, lasts, ok = defaultdict(set), defaultdict(set), True
    for path, rows in contents.items():
        run_firsts, run_lasts = run_window(path, rows)
        for label, ns in (("first", run_firsts), ("last", run_lasts)):
            if not ns:
                print(f"# error: {path} does not show the {label} block of its run: keep the log the run wrote "
                      f"beside it ({os.path.splitext(path)[0]}.log)")
                ok = False
        for n in run_firsts:
            firsts[n].add(path)
        for n in run_lasts:
            lasts[n].add(path)
    for label, found in (("first", firsts), ("last", lasts)):
        if len(found) > 1:
            print(f"# error: the RPC files disagree on their {label} block: "
                  + "; ".join(f"{n} in {', '.join(sorted(paths))}" for n, paths in sorted(found.items())))
            ok = False
    if not ok:
        return None
    return min(firsts), min(lasts)


def check_coverage(msgs, first, last):
    """Whether the stream holds each block of the RPC files' window once and no other block. Prints what it
    found either way."""
    counts = Counter(b["block_number"] for msg in msgs for b in msg.get("blocks", []))
    if not counts:
        sys.exit("No blocks in the stream file: check that the data column holds the filter's output.")
    outside = sorted(n for n in counts if not first <= n <= last)
    twice = sorted(n for n, c in counts.items() if c > 1)
    missing = (last - first + 1) - (len(counts) - len(outside))
    ready = not (outside or twice or missing)
    print(f"# window: the RPC files cover blocks {first}..{last} ({last - first + 1}); the stream holds "
          f"{min(counts)}..{max(counts)}, {len(outside)} blocks outside the window, {missing} of the window's "
          f"blocks missing, {len(twice)} delivered more than once -> {'READY' if ready else 'NOT READY'}")
    gaps = list(islice((n for n in range(first, last + 1) if n not in counts), SHOW + 1)) if missing else []
    for label, ns in (("outside the window", outside), ("missing", gaps), ("delivered more than once", twice)):
        if ns:
            print(f"#   {label}: {', '.join(map(str, ns[:SHOW]))}{' ...' if len(ns) > SHOW else ''}")
    return ready


def check_blocks(msgs):
    """The stream's blocks by number, and whether they cover their range completely."""
    blocks, ok = {}, True
    for msg in msgs:
        for b in msg.get("blocks", []):
            n = b["block_number"]
            if n in blocks and blocks[n]["block_hash"] != b["block_hash"]:
                print(f"# block {n}: the table holds two hashes, {blocks[n]['block_hash']} and {b['block_hash']}")
                ok = False
            blocks[n] = b
    if not blocks:
        sys.exit("No blocks in the stream file: check that the data column holds the filter's output.")
    first, last = min(blocks), max(blocks)
    missing = [n for n in range(first, last + 1) if n not in blocks]
    broken = [n for n in range(first + 1, last + 1)
              if n in blocks and n - 1 in blocks and blocks[n]["parent_hash"] != blocks[n - 1]["block_hash"]]
    incomplete = [n for n, b in sorted(blocks.items()) if b.get("untraced") or b.get("missing_receipts")
                  or not b["transactions"] == b["receipts"] == b["traces"]]
    print(f"# stream: blocks {first}..{last} ({len(blocks)} of {last - first + 1}), {len(missing)} missing, "
          f"{len(broken)} parent-hash breaks, {len(incomplete)} blocks with an incomplete payload")
    for label, ns in (("missing", missing), ("parent-hash break", broken), ("incomplete payload", incomplete)):
        if ns:
            print(f"#   {label}: {', '.join(map(str, ns[:SHOW]))}{' ...' if len(ns) > SHOW else ''}")
    return blocks, ok and not (missing or broken or incomplete)


def load_rpc(args, contents, first, last):
    """evm-report.py's rows in the stream's range by key. A token's admin and supply rows can come from more
    than one run (a wallet run also reports pauses of the tokens it moved), so each is kept once."""
    rows, outside, unexplained = defaultdict(list), Counter(), []
    runs = [(path, wallet.lower()) for wallet, path in args.wallet] + [(path, None) for path in args.supply]
    for path, wallet in runs:
        found = defaultdict(list)
        for row in contents[path]:
            if row["record"] == "unexplained":
                unexplained.append(row)
            if row["record"] not in RECORDS:
                continue
            if not first <= row["block_number"] <= last:
                outside[path] += 1
                continue
            found[key(row, wallet)].append(row)
        for k, found_rows in found.items():
            if k[0] in ("admin", "supply") and k in rows:
                continue
            rows[k] += found_rows
    for path, count in outside.items():
        print(f"# warning: {count} rows in {path} fall outside the stream's blocks; check the run's window")
    for row in unexplained:
        print(f"# warning: evm-report.py left a native balance change unexplained in block {row['block_number']}: "
              f"{row['amount']} {row['symbol']}")
    return rows, not outside and not unexplained


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stream", required=True, help="the stream table's data column, one JSON message per line")
    parser.add_argument("--wallet", nargs=2, action="append", default=[], metavar=("ADDRESS", "FILE"),
                        help="an evm-report.py --address run and its wallet; repeat for each wallet")
    parser.add_argument("--supply", action="append", default=[], metavar="FILE",
                        help="an evm-report.py --supply-tokens run")
    args = parser.parse_args()
    if not args.wallet and not args.supply:
        parser.error("give at least one --wallet or --supply run")

    msgs = list(messages(args.stream))
    contents = {path: read_jsonl(path) for path in [path for _, path in args.wallet] + args.supply}
    window = rpc_window(contents)
    if not window:
        print("# result: NOT COMPARED: the RPC files' blocks could not be told or differ (see the errors above); "
              "run them again over the same window, keeping each run's log")
        sys.exit(1)
    if not check_coverage(msgs, *window):
        print("# result: NOT COMPARED: the stream does not hold exactly the RPC files' blocks. Clear the stream's "
              "table and run the stream over those blocks, or wait for it to finish, then export it again")
        sys.exit(1)
    blocks, ok = check_blocks(msgs)
    first, last = min(blocks), max(blocks)

    stream_rows = defaultdict(list)
    for msg in msgs:
        for row in msg.get("rows", []):
            if row["record"] in RECORDS:
                stream_rows[key(row, row.get("wallet"))].append(row)
    rpc_rows, rpc_ok = load_rpc(args, contents, first, last)
    ok = ok and rpc_ok

    wrong_hash = sorted({(row["block_number"], row["block_hash"]) for found in rpc_rows.values() for row in found
                         if blocks.get(row["block_number"], {}).get("block_hash") not in (None, row["block_hash"])})
    for n, h in wrong_hash:
        print(f"# block {n}: evm-report.py read hash {h}, the stream {blocks[n]['block_hash']} (a reorg between the two?)")
    ok = ok and not wrong_hash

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
                found[r].append({"difference": "fields differ", "tx_hash": a["tx_hash"],
                                 "block_number": a["block_number"], "fields": diff})
        for a in s[len(p):]:
            tally[r]["stream only"] += 1
            found[r].append({"difference": "stream only", **a})
        for b in p[len(s):]:
            tally[r]["rpc only"] += 1
            found[r].append({"difference": "rpc only", **b})

    for r in RECORDS:
        t = tally[r]
        print(f"# {r}: {t['stream']} stream rows, {t['rpc']} RPC rows -> {t['matched']} matched, "
              f"{t['fields differ']} fields differ, {t['stream only']} stream only, {t['rpc only']} RPC only")
        for item in found[r][:SHOW]:
            print(json.dumps(item))
        if len(found[r]) > SHOW:
            print(f"#   ... {len(found[r]) - SHOW} more {r} differences")
        ok = ok and not found[r]
    print(f"# result: {'MATCH' if ok else 'DIFFERENCES'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
