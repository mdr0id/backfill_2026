#!/usr/bin/env python3
"""
Compare the TRON Quicknode Streams rows in Postgres with tron-report.py's rows over the same blocks.

The stream side is the data column of the stream's table, one tron-stream-filter.js message per line:
  psql "$PG" -At -c "SELECT data FROM public.tron_stream ORDER BY (data->>'from_block_number')::bigint" > tron_stream.jsonl

The RPC side is tron-report.py's JSON Lines output for the same window, run with --start-block and --end-block:
one run per wallet (--address), whose rows do not name the wallet, so each is given with its address, and a run
for the filter's TOKENS (--supply-tokens). Keep each run's stderr beside its output, with the same name ending
.log (out/cmp_tron_supply.jsonl and out/cmp_tron_supply.log): the log's first line names the run's blocks.

Checks:
  window   before anything else, that the stream holds every block of the RPC files' window once and no other
           block, and that the supply runs cover every token in --tokens, whose every mint, burn, and admin
           event the stream reports. Where not, the compare stops with "# result: NOT COMPARED" before reading
           any row: a table left with another test's rows, a stream that has not finished, or a missing supply
           run would otherwise read as rows on one side only
  blocks   each block's parent hash is the previous block's hash, each block's payload had a receipt and a
           native transaction for every transaction, and the block hashes on the RPC rows are the ones the
           stream saw
  logs     no RPC run's own reconciliation printed a MISMATCH, which would mean its rows are incomplete
  rows     every transfer, fee, supply, and admin row pairs one for one with a row on the other side by its
           place on chain, and the fields both sides fill in agree
  gaps     a row on one side only, or a field difference, that the stream has by design is counted under its
           reason in EXPECTED, not as a difference. The stream's rpc_needed rows are counted by need, with how
           many an RPC row over the same transaction filled

TRX rows pair by wallet and transaction, not by direction: tron-report.py writes one TRX row per transaction, net
of internal transfers, and the filter writes the top-level amount. Fields only one side has are not compared:
wallet, discovered_by, and source differ by design, and receipt_gas_used and fee_limit are stream only. The stream
leaves the fee null (rpc_needed "fee"), and symbol and amount null for tokens outside its TOKENS (rpc_needed
"token_info"), so a null there on the stream side is not a difference. TRX counterparties are not compared:
tron-report.py takes them from getblockbalance operations.

Usage
  python compare-tron.py --stream tron_stream.jsonl --supply tron_cmp_supply.jsonl \\
      --wallet T... tron_cmp_wallet1.jsonl --wallet T... tron_cmp_wallet2.jsonl \\
      [--tokens T...,T...] [--watch-tokens T...,T...] [--show-expected]

--tokens is the filter's TOKENS (default USDT, as the filter ships); --watch-tokens is what the wallet runs were
given. Exits 1 when anything differs beyond the expected gaps, when an RPC run's reconciliation failed, or when
the stream does not hold exactly the RPC files' blocks.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from itertools import islice

RECORDS = ("transfer", "fee", "supply", "admin")
SKIP = {"wallet", "discovered_by", "source", "receipt_gas_used", "fee_limit"}
STREAM_MAY_LEAVE_NULL = {"symbol", "amount", "fee_sun", "fee", "fee_detail"}
STREAM_TRX = {"TransferContract", "FreezeBalanceContract", "FreezeBalanceV2Contract"}  # TRX amounts the filter reads
NET_FIELDS = {"direction", "amount", "amount_base_units"}
USDT_STYLE = {"AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds"}
USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
EXPECTED = {
    "internal_trx": "TRX a contract moved, which the stream does not see; tron-report.py's TRX row is net of it",
    "trx_amount": "TRX released by unstaking, withdrawals, or reward claims, which the payload does not hold",
    "stream_only_fee": "a transaction a wallet sent that changed no TRX balance and moved no token, which "
                       "tron-report.py does not find",
    "state_read": "a blacklist or pause change found from state with no event",
    "token_not_listed": "an event of a token outside the filter's TOKENS that names no wallet",
    "admin_scope": "a USDT-style blacklist event naming a wallet, from a token tron-report.py did not check",
}
WINDOW = re.compile(r"blocks (\d+)\.\.(\d+)")  # the run line of a tron-report.py log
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
        if row["asset"] == "native":
            return (r, wallet, row["block_number"], row["tx_hash"], "native")
        return (r, wallet, row["block_number"], row["tx_hash"], row["asset"], row.get("log_index"), row["direction"])
    if r == "fee":
        return (r, wallet, row["block_number"], row["tx_hash"])
    if r == "supply":
        return (r, None, row["block_number"], row["tx_hash"], row["log_index"], row["asset"])
    return (r, None, row["block_number"], row["tx_hash"], row.get("log_index"), row.get("contract"), row.get("action"))


def differences(stream_row, rpc_row):
    out = {}
    native = stream_row.get("asset") == "native"
    for field in sorted(set(stream_row) | set(rpc_row)):
        if field in SKIP or (native and field == "counterparty"):
            continue
        s, r = stream_row.get(field), rpc_row.get(field)
        if s is None and field in STREAM_MAY_LEAVE_NULL:
            continue
        if s != r:
            out[field] = {"stream": s, "rpc": r}
    return out


def expected(side, row, diff, ctx):
    """The EXPECTED reason for a row on one side only (side "stream" or "rpc") or for a field difference (side
    "both", with the stream row and diff), or None where it is a real difference."""
    r = row["record"]
    native = r == "transfer" and row["asset"] == "native"
    if side == "both":
        if native and row.get("contract_type") == "TriggerSmartContract" and set(diff) <= NET_FIELDS:
            return "internal_trx"
        return None
    if side == "stream":
        if r == "fee":
            return "stream_only_fee"
        if native and row.get("contract_type") == "TriggerSmartContract":
            return "internal_trx"  # call_value the contract paid back within the transaction, so net zero
        blacklist = (r == "admin" and row.get("event") in USDT_STYLE
                     or r == "transfer" and row.get("event") == "DestroyedBlackFunds")
        if blacklist and row.get("wallet") and \
                row.get("contract", row.get("asset")) not in ctx["checked"].get(row["wallet"], set()):
            return "admin_scope"
        return None
    if r == "admin" and row.get("discovered_by") == "state_change":
        return "state_read"
    if r in ("admin", "supply") and row.get("contract", row.get("asset")) not in ctx["tokens"] \
            and not {row.get("subject"), row.get("previous")} & ctx["wallets"]:
        return "token_not_listed"
    if native:
        need = set(ctx["needs"].get(row["tx_hash"], {}).get("needs", []))
        if need & {"trx_amount", "native_block"}:
            return "trx_amount"
        if row.get("contract_type") not in STREAM_TRX:
            return "internal_trx"
    return None


def run_log(path):
    """The lines of the log beside an RPC file (same name, ending .log), or none where there is no log."""
    log = os.path.splitext(path)[0] + ".log"
    if not os.path.exists(log):
        return []
    with open(log) as f:
        return f.read().splitlines()


def run_window(path, rows):
    """The first and last blocks a run's rows and log name, as sets: the wallet's TRX status row sits at the
    window's last block, and the log beside the file starts with the run's blocks. A supply run's status rows
    carry no block number, so the log is what names its window."""
    firsts = set()
    lasts = {row["block_number"] for row in rows
             if row["record"] == "status" and isinstance(row.get("block_number"), int)}
    found = next(filter(None, map(WINDOW.search, run_log(path))), None)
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


def check_tokens(supply_paths, contents, tokens):
    """Whether the supply runs cover every token in the filter's TOKENS. The stream reports all their mints, burns,
    and admin events, which on the RPC side only a supply run reports."""
    covered = {row.get("asset") for path in supply_paths for row in contents[path] if row["record"] == "status"}
    missing = sorted(set(tokens) - covered)
    if missing:
        print(f"# error: no --supply run covers {', '.join(missing)}, which --tokens lists: run tron-report.py "
              f"--supply-tokens {','.join(sorted(tokens))} over the same blocks, or give --tokens as the filter has it")
    return not missing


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
    incomplete = [n for n, b in sorted(blocks.items()) if b.get("missing_receipts") or b.get("missing_native")
                  or not b["transactions"] == b["receipts"] == b["native_transactions"]]
    print(f"# stream: blocks {first}..{last} ({len(blocks)} of {last - first + 1}), {len(missing)} missing, "
          f"{len(broken)} parent-hash breaks, {len(incomplete)} blocks with an incomplete payload")
    for label, ns in (("missing", missing), ("parent-hash break", broken), ("incomplete payload", incomplete)):
        if ns:
            print(f"#   {label}: {', '.join(map(str, ns[:SHOW]))}{' ...' if len(ns) > SHOW else ''}")
    return blocks, ok and not (missing or broken or incomplete)


def check_logs(contents):
    """Whether every RPC run's own reconciliation passed. A MISMATCH means its rows miss something."""
    ok = True
    for path in contents:
        for line in run_log(path):
            if "MISMATCH" in line:
                print(f"# warning: {path}: tron-report.py's reconciliation failed: {line.lstrip('# ')}")
                ok = False
    return ok


def load_rpc(args, contents, first, last):
    """tron-report.py's rows in the stream's range by key. A token's admin and supply rows can come from more
    than one run (a wallet run also reports pauses of the tokens it moved), so each is kept once."""
    rows, outside = defaultdict(list), Counter()
    runs = [(path, wallet) for wallet, path in args.wallet] + [(path, None) for path in args.supply]
    for path, wallet in runs:
        found = defaultdict(list)
        for row in contents[path]:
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
    return rows, not outside


def needs_summary(needs, rpc_rows):
    """How many of the stream's rpc_needed rows ask for each thing, and how many an RPC row over the same
    transaction filled."""
    by_tx = defaultdict(list)
    for found in rpc_rows.values():
        for row in found:
            by_tx[row["tx_hash"]].append(row)
    fills = {
        "fee": lambda row: row["record"] == "fee" and row.get("fee_sun") is not None,
        "trx_amount": lambda row: row["record"] == "transfer" and row["asset"] == "native",
        "token_info": lambda row: row["record"] == "transfer" and row["asset"] != "native" and row.get("symbol"),
        "native_block": lambda row: True,
    }
    asked, filled = Counter(), Counter()
    for tx, need in needs.items():
        for n in need["needs"]:
            asked[n] += 1
            if any(fills.get(n, lambda row: False)(row) for row in by_tx.get(tx, [])):
                filled[n] += 1
    print(f"# rpc_needed: {len(needs)} transactions; "
          + (", ".join(f"{n} {asked[n]} asked, {filled[n]} filled by an RPC row" for n in sorted(asked)) or "none"))
    if asked["fee"] > filled["fee"] or asked["trx_amount"] > filled["trx_amount"]:
        print("#   an unfilled fee is a transaction tron-report.py did not find (stream_only_fee); an unfilled "
              "trx_amount is one where the wallet's TRX did not change on net")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stream", required=True, help="the stream table's data column, one JSON message per line")
    parser.add_argument("--wallet", nargs=2, action="append", default=[], metavar=("ADDRESS", "FILE"),
                        help="a tron-report.py --address run and its wallet (T...); repeat for each wallet")
    parser.add_argument("--supply", action="append", default=[], metavar="FILE",
                        help="a tron-report.py --supply-tokens run")
    parser.add_argument("--tokens", default=USDT, help="the filter's TOKENS, comma-separated (default: USDT)")
    parser.add_argument("--watch-tokens", default="", help="the --watch-tokens the wallet runs were given")
    parser.add_argument("--show-expected", action="store_true", help="print the expected gaps too")
    args = parser.parse_args()
    if not args.wallet and not args.supply:
        parser.error("give at least one --wallet or --supply run")
    for wallet, _ in args.wallet:
        if not (wallet.startswith("T") and len(wallet) == 34):
            parser.error(f"--wallet: {wallet!r} is not a base58 TRON address (T..., 34 characters)")
    tokens = {t.strip() for t in args.tokens.split(",") if t.strip()}
    watch = {t.strip() for t in args.watch_tokens.split(",") if t.strip()}

    msgs = list(messages(args.stream))
    contents = {path: read_jsonl(path) for path in [path for _, path in args.wallet] + args.supply}
    window = rpc_window(contents)
    if not window:
        print("# result: NOT COMPARED: the RPC files' blocks could not be told or differ (see the errors above); "
              "run them again over the same window, keeping each run's log")
        sys.exit(1)
    if not check_tokens(args.supply, contents, tokens):
        print("# result: NOT COMPARED: the supply runs do not cover the filter's TOKENS (see the error above)")
        sys.exit(1)
    if not check_coverage(msgs, *window):
        print("# result: NOT COMPARED: the stream does not hold exactly the RPC files' blocks. Clear the stream's "
              "table and run the stream over those blocks, or wait for it to finish, then export it again")
        sys.exit(1)
    blocks, ok = check_blocks(msgs)
    ok = check_logs(contents) and ok
    first, last = min(blocks), max(blocks)

    stream_rows, needs = defaultdict(list), {}
    for msg in msgs:
        for row in msg.get("rows", []):
            if row["record"] in RECORDS:
                stream_rows[key(row, row.get("wallet"))].append(row)
            elif row["record"] == "rpc_needed":
                needs[row["tx_hash"]] = row
    rpc_rows, rpc_ok = load_rpc(args, contents, first, last)
    ok = ok and rpc_ok

    wrong_hash = sorted({(row["block_number"], row["block_hash"]) for found in rpc_rows.values() for row in found
                         if blocks.get(row["block_number"], {}).get("block_hash") not in (None, row["block_hash"])})
    for n, h in wrong_hash:
        print(f"# block {n}: tron-report.py read hash {h}, the stream {blocks[n]['block_hash']} (a reorg between the two?)")
    ok = ok and not wrong_hash

    # The tokens tron-report.py checked for each wallet: USDT, --watch-tokens, and the tokens the wallet moved.
    wallets = {wallet for wallet, _ in args.wallet}
    checked = {wallet: {USDT} | watch | {k[4] for k in rpc_rows if k[0] == "transfer" and k[1] == wallet and k[4] != "native"}
               for wallet in wallets}
    ctx = {"needs": needs, "tokens": tokens, "wallets": wallets, "checked": checked}

    tally = {r: Counter() for r in RECORDS}
    found = {r: [] for r in RECORDS}
    gaps = {r: Counter() for r in RECORDS}
    gap_items = {r: [] for r in RECORDS}
    for k in sorted(set(stream_rows) | set(rpc_rows), key=str):
        r, s, p = k[0], stream_rows.get(k, []), rpc_rows.get(k, [])
        tally[r]["stream"] += len(s)
        tally[r]["rpc"] += len(p)
        pairs = ([("both", a, b) for a, b in zip(s, p)] + [("stream", a, None) for a in s[len(p):]]
                 + [("rpc", None, b) for b in p[len(s):]])
        for side, a, b in pairs:
            diff = differences(a, b) if side == "both" else {}
            if side == "both" and not diff:
                tally[r]["matched"] += 1
                continue
            label = {"both": "fields differ", "stream": "stream only", "rpc": "rpc only"}[side]
            item = ({"difference": label, "tx_hash": a["tx_hash"], "block_number": a["block_number"], "fields": diff}
                    if side == "both" else {"difference": label, **(a or b)})
            reason = expected(side, a or b, diff, ctx)
            if reason:
                gaps[r][reason] += 1
                gap_items[r].append({"expected": reason, **item})
            else:
                tally[r][label] += 1
                found[r].append(item)

    for r in RECORDS:
        t = tally[r]
        expected_text = ", ".join(f"{n} {reason}" for reason, n in sorted(gaps[r].items())) or "none"
        print(f"# {r}: {t['stream']} stream rows, {t['rpc']} RPC rows -> {t['matched']} matched, "
              f"{t['fields differ']} fields differ, {t['stream only']} stream only, {t['rpc only']} RPC only; "
              f"expected gaps: {expected_text}")
        for item in found[r][:SHOW]:
            print(json.dumps(item))
        if len(found[r]) > SHOW:
            print(f"#   ... {len(found[r]) - SHOW} more {r} differences")
        if args.show_expected:
            for item in gap_items[r][:SHOW]:
                print(json.dumps(item))
            if len(gap_items[r]) > SHOW:
                print(f"#   ... {len(gap_items[r]) - SHOW} more {r} expected gaps")
        ok = ok and not found[r]
    needs_summary(needs, rpc_rows)
    reasons = sorted({reason for r in RECORDS for reason in gaps[r]})
    for reason in reasons:
        print(f"#   {reason}: {EXPECTED[reason]}")
    total = sum(sum(g.values()) for g in gaps.values())
    print(f"# result: {'MATCH' if ok else 'DIFFERENCES'}" + (f" ({total} expected gaps, by reason above)" if total else ""))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
