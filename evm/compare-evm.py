#!/usr/bin/env python3
"""
Compare the Quicknode Streams rows in Postgres with evm-report.py's rows over the same blocks.

The stream side is the data column of the stream's table, one message per line:
  psql "$PG" -At -c "SELECT data FROM public.evm_stream ORDER BY (data->>'from_block_number')::bigint" > evm_stream.jsonl

The RPC side is evm-report.py's JSON Lines output for the same window: one run per wallet (--address), whose
rows do not name the wallet, so each is given with its address, and a run for the tokens (--supply-tokens).

Checks:
  blocks   every block in the stream's range arrived, each block's parent hash is the previous block's hash,
           each block's payload had a receipt and a trace for every transaction, and the block hashes on the
           RPC rows are the ones the stream saw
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

Exits 1 when anything differs.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict

RECORDS = ("transfer", "fee", "supply", "admin")
SKIP = {"wallet", "discovered_by", "source", "balance_verified", "symbol_flags", "spam_suspect"}
STREAM_MAY_LEAVE_NULL = {"symbol", "amount", "account"}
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


def load_rpc(args, first, last):
    """evm-report.py's rows in the stream's range by key. A token's admin and supply rows can come from more
    than one run (a wallet run also reports pauses of the tokens it moved), so each is kept once."""
    rows, outside, unexplained = defaultdict(list), Counter(), []
    runs = [(path, wallet.lower()) for wallet, path in args.wallet] + [(path, None) for path in args.supply]
    for path, wallet in runs:
        found = defaultdict(list)
        for row in read_jsonl(path):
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
    blocks, ok = check_blocks(msgs)
    first, last = min(blocks), max(blocks)

    stream_rows = defaultdict(list)
    for msg in msgs:
        for row in msg.get("rows", []):
            if row["record"] in RECORDS:
                stream_rows[key(row, row.get("wallet"))].append(row)
    rpc_rows, rpc_ok = load_rpc(args, first, last)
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
