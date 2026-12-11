#!/usr/bin/env python3
"""
Compare the Quicknode Streams rows in Postgres with bnb-report.py's rows over the same blocks.

The stream side is the data column of the stream's table, one message per line:
  psql "$PG" -At -c "SELECT data FROM public.bnb_streams ORDER BY from_block_number" > bnb_stream.jsonl

The RPC side is bnb-report.py's JSON Lines output over exactly the stream's blocks (--start-block and
--end-block): one --address run per wallet in the filter's WALLETS, whose rows do not name the wallet, so each
is given with its address, and a --supply-tokens run for the filter's TOKENS. bnb-admin-state.py runs over
the same blocks can be added with --admin-state. Keep each run's stderr beside its output, with the same name
ending .log (out/cmp_s1_supply.jsonl and out/cmp_s1_supply.log): the log's first line names the run's blocks.

Checks:
  window   before anything else, that the stream holds every block of the RPC files' window once and no other
           block. The window comes from each RPC file: its status rows sit at the window's last block, its
           stake_status and admin_state rows name the block before the window and its last block, and its log
           starts with the run's blocks. Every file must show its first and last block, and all must agree.
           Where not, the compare stops with "# result: NOT COMPARED" before reading any row: a table left
           with another test's rows, a stream that has not finished, or overlapping deliveries would otherwise
           read as missing blocks and rows on one side only
  runs     every RPC file has rows, and each wallet run is for the wallet given with it: a complete
           bnb-report.py --address run always ends with the StakeHub status row naming its wallet, and a
           --supply-tokens run with a status row per token. An empty file is a run that failed (see its log),
           and would otherwise read as a wallet with no activity
  blocks   each block's parent hash is the previous block's hash, each block's payload had a receipt and a
           trace for every transaction, and the block hashes on the RPC rows are the ones the stream saw
  rows     every transfer, fee, supply, admin, and staking row pairs one for one with a row on the other side
           by its place on chain (transaction, log index or trace address, direction, asset, token id), and
           the fields both sides fill in agree
  calls    every change bnb-report.py found from state (admin rows with discovered_by state_change) and every
           change bnb-admin-state.py found has a stream call into the contract in the same block, and the
           count of those calls that name the change's subject (the holder, or the new owner or admin). A
           stream call is tied to a change where it goes into the changed contract in that block, or names the
           change's subject in that block, as an issuer's own contract does when it forwards a freeze to the
           token; the calls tied to no change are counted

Fields only one side has are not compared: wallet, discovered_by, and source differ by design;
balance_verified and symbol_flags are RPC only, and spam_suspect is stream only. The stream leaves symbol and
amount null for tokens outside its TOKENS list, and credit_contract null on staking rows, since those need
state reads, so a null there on the stream side is not a difference. Pause events of tokens a wallet moved
that are outside the stream's TOKENS come from bnb-report.py only; they are counted, not treated as a
difference.

Usage
  python compare-bnb.py --stream bnb_stream.jsonl --supply bnb_cmp_supply.jsonl \\
      --wallet 0x... bnb_cmp_wallet1.jsonl --wallet 0x... bnb_cmp_wallet2.jsonl \\
      [--admin-state bnb_cmp_admin_state.jsonl]

Exits 1 when anything differs, or when the stream does not hold exactly the RPC files' blocks.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from itertools import islice

RECORDS = ("transfer", "fee", "supply", "admin", "staking")
SKIP = {"wallet", "discovered_by", "source", "balance_verified", "symbol_flags", "spam_suspect"}
STREAM_MAY_LEAVE_NULL = {"symbol", "amount", "credit_contract", "credit_contract_to"}
ZERO = "0x" + "0" * 40
ADDRESS = re.compile(r"0x[0-9a-f]{40}")
WINDOW = re.compile(r"blocks (\d+)\.\.(\d+)")  # the run line of a bnb-report.py or bnb-admin-state.py log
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
                row["log_index"], trace)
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
    """The first and last blocks a run's rows and log name, as sets: status rows sit at the window's last
    block, stake_status and admin_state rows name the block before the window and its last block, and the log
    beside the file (same name, ending .log) starts with the run's blocks."""
    firsts, lasts = set(), set()
    for row in rows:
        if row["record"] == "status":
            lasts.add(row["block_number"])
        elif row["record"] == "stake_status":
            firsts.add(row["start_block_number"] + 1)
            lasts.add(row["block_number"])
        elif row["record"] == "admin_state":
            firsts.add(row["block_start"] + 1)
            lasts.add(row["block_end"])
    log = os.path.splitext(path)[0] + ".log"
    if os.path.exists(log):
        with open(log) as f:
            found = next(filter(None, map(WINDOW.search, f)), None)
        if found:
            firsts.add(int(found[1]))
            lasts.add(int(found[2]))
    return firsts, lasts


def rpc_window(contents):
    """The blocks every RPC file covers, or None, with the reasons printed, where a file is empty, does not
    show its first or last block, or the files disagree."""
    firsts, lasts, ok = defaultdict(set), defaultdict(set), True
    for path, rows in contents.items():
        if not rows:
            print(f"# error: {path} has no rows: the run failed or was cut short; check its log")
            ok = False
            continue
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
    """Whether the stream holds each block of the RPC files' window once and no other block, as the table
    check in step 5 of the README does. Prints what it found either way."""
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


def check_run(path, wallet, rows):
    """Whether a bnb-report.py output file is a complete run: it has rows, and a wallet run has the status
    rows naming its wallet. Prints why not."""
    if not rows:
        print(f"# error: {path} has no rows: the bnb-report.py run failed or was cut short; check its log")
        return False
    status = [row for row in rows if row["record"] == "status"]
    if wallet and not any(row.get("holder") == wallet for row in status):
        holders = sorted({row["holder"] for row in status if row.get("holder")})
        print(f"# error: {path} has no status row for {wallet}: it is not a complete bnb-report.py --address run "
              f"for that wallet" + (f" (its status rows name {', '.join(holders)})" if holders else ""))
        return False
    if not wallet and not status:
        print(f"# error: {path} has no status rows: it is not a complete bnb-report.py --supply-tokens run")
        return False
    return True


def load_rpc(args, contents, first, last):
    """bnb-report.py's rows in the stream's range. Returns the rows by key, the admin rows found from state,
    the tokens the supply runs covered, and whether every run was complete and every row fell inside the
    stream's blocks with nothing left unexplained. A token's admin and supply rows can come from more than one
    run (a wallet run also reports pauses of the tokens it moved), so each is kept once."""
    rows, state, outside, unexplained = defaultdict(list), [], Counter(), []
    runs = [(path, wallet.lower()) for wallet, path in args.wallet] + [(path, None) for path in args.supply]
    complete = all([check_run(path, wallet, contents[path]) for path, wallet in runs])
    supply_tokens = set()
    for path in args.supply:
        for row in contents[path]:
            if row["record"] in ("supply", "status") and row.get("asset"):
                supply_tokens.add(row["asset"])
    other_pauses = Counter()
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
            if row["record"] == "admin" and row.get("discovered_by") == "state_change":
                state.append(row)
                continue
            if (row["record"] == "admin" and row["action"] in ("paused", "unpaused") and wallet
                    and row["contract"] not in supply_tokens):
                other_pauses[row["contract"]] += 1
                continue
            found[key(row, wallet)].append(row)
        for k, found_rows in found.items():
            if k[0] in ("admin", "supply") and k in rows:
                continue
            rows[k] += found_rows
    for path, count in outside.items():
        print(f"# warning: {count} rows in {path} fall outside the stream's blocks; run bnb-report.py with "
              "--start-block and --end-block set to the stream's first and last block")
    for row in unexplained:
        print(f"# warning: bnb-report.py left a BNB balance change unexplained in block {row['block_number']}: "
              f"{row['amount']} {row['symbol']}")
    for contract, count in sorted(other_pauses.items()):
        print(f"# note: {count} pause events of {contract}, a token a wallet moved outside the stream's TOKENS, "
              "come from bnb-report.py only and were not compared")
    return rows, state, supply_tokens, complete and not outside and not unexplained


def expected_changes(state_rows, admin_state_paths, first, last):
    """(source, contract, block, subject, label) for each change found from state in the stream's blocks.
    subject is the holder, or the new owner or admin, or None. Contract creations are left out: a contract
    sets its first owner in its constructor, which is not a call."""
    out = []
    for row in state_rows:
        out.append(("bnb-report.py", row["contract"], row["block_number"], row["subject"],
                    f"{row['symbol'] or row['contract']} {row['view']} {row['before']} -> {row['after']}"))
    skipped = 0
    for path in admin_state_paths:
        for row in read_jsonl(path):
            if row["record"] != "admin_state_change" or not first <= row["block_number"] <= last:
                continue
            if row["kind"] == "contract_created":
                skipped += 1
                continue
            subject = row["holder"] or (row["after"] if isinstance(row["after"], str) else None)
            out.append(("bnb-admin-state.py", row["token"], row["block_number"],
                        None if subject == ZERO else subject,
                        f"{row['symbol'] or row['token']} {row['field']}"
                        + (f" {row['holder']}" if row["holder"] else "") + f" {row['before']} -> {row['after']}"))
    return out, skipped


def names(call, subject):
    """Whether a call's input names the address, past its method id."""
    return bool(subject) and subject[2:] in call["input"][10:]


def check_calls(calls, expected, skipped, supply_tokens, wallets):
    """Each change found from state against the stream's calls into its contract in its block, and each stream
    call against the changes: a call is tied to a change where it goes into the changed contract in that block,
    or names the change's subject in that block (an issuer's own contract forwarding a freeze to the token)."""
    by_place, by_block = defaultdict(list), defaultdict(list)
    for c in calls:
        by_place[(c["block_number"], c["contract"])].append(c)
        by_block[c["block_number"]].append(c)
    tied, backed, named, unchecked, problems = set(), 0, 0, 0, []
    for source, contract, block, subject, label in expected:
        found = by_place.get((block, contract), [])
        tied |= {id(c) for c in found}
        tied |= {id(c) for c in by_block.get(block, []) if names(c, subject)}
        if found:
            backed += 1
            named += any(names(c, subject) for c in found)
        elif contract in supply_tokens or (subject in wallets):
            problems.append({"difference": "change found from state with no stream call into the contract in its "
                             "block", "source": source, "contract": contract, "block_number": block,
                             "subject": subject, "change": label})
        else:
            unchecked += 1  # a token outside TOKENS, by a call that does not name a wallet as its only argument
    print(f"# calls: {len(expected)} changes found from state -> {backed} with a stream call into the contract in "
          f"that block, {named} of them naming the subject, {len(problems)} without; {unchecked} outside the "
          f"stream's TOKENS not checked; {skipped} contract creations left out")
    watched = sum(1 for c in calls if c["watched"])
    print(f"# calls: {len(calls)} stream call rows ({watched} into listed tokens, {len(calls) - watched} naming a "
          f"wallet elsewhere), {sum(1 for c in calls if id(c) not in tied)} tied to no change found from state "
          "(neither into a changed contract nor naming a change's subject in its block)")
    for item in problems[:SHOW]:
        print(json.dumps(item))
    if len(problems) > SHOW:
        print(f"#   ... {len(problems) - SHOW} more call differences")
    return not problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stream", required=True, help="the stream table's data column, one JSON message per line")
    parser.add_argument("--wallet", nargs=2, action="append", default=[], metavar=("ADDRESS", "FILE"),
                        help="a bnb-report.py --address run and its wallet; repeat for each wallet")
    parser.add_argument("--supply", action="append", default=[], metavar="FILE",
                        help="a bnb-report.py --supply-tokens run")
    parser.add_argument("--admin-state", action="append", default=[], metavar="FILE",
                        help="a bnb-admin-state.py run over the same blocks")
    args = parser.parse_args()
    if not args.wallet and not args.supply:
        parser.error("give at least one --wallet or --supply run")
    for wallet, path in args.wallet:
        if not ADDRESS.fullmatch(wallet.lower()):
            parser.error(f"--wallet {wallet} {path}: {wallet!r} is not a BNB Smart Chain address "
                         "(0x and 40 hex characters)")

    msgs = list(messages(args.stream))
    contents = {path: read_jsonl(path) for path in [path for _, path in args.wallet] + args.supply}
    window = rpc_window({**contents, **{path: read_jsonl(path) for path in args.admin_state}})
    if not window:
        print("# result: NOT COMPARED: the RPC files' blocks could not be told or differ (see the errors above); "
              "run them again with the same --start-block and --end-block, keeping each run's log")
        sys.exit(1)
    if not check_coverage(msgs, *window):
        print("# result: NOT COMPARED: the stream does not hold exactly the RPC files' blocks. Clear the stream's "
              "table and run the stream over those blocks, or wait for it to finish, then export it again")
        sys.exit(1)
    blocks, ok = check_blocks(msgs)
    first, last = min(blocks), max(blocks)

    stream_rows, calls = defaultdict(list), []
    for msg in msgs:
        for row in msg.get("rows", []):
            if row["record"] == "call":
                calls.append(row)
            elif row["record"] in RECORDS:
                stream_rows[key(row, row.get("wallet") if row["record"] in ("transfer", "fee") else None)].append(row)
    rpc_rows, state_rows, supply_tokens, rpc_ok = load_rpc(args, contents, first, last)
    ok = ok and rpc_ok

    wrong_hash = sorted({(row["block_number"], row["block_hash"]) for found in rpc_rows.values() for row in found
                         if blocks.get(row["block_number"], {}).get("block_hash") not in (None, row["block_hash"])})
    for n, h in wrong_hash:
        print(f"# block {n}: bnb-report.py read hash {h}, the stream {blocks[n]['block_hash']} (a reorg between the two?)")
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

    expected, skipped = expected_changes(state_rows, args.admin_state, first, last)
    wallets = {w.lower() for w, _ in args.wallet}
    ok = check_calls(calls, expected, skipped, supply_tokens, wallets) and ok
    print(f"# result: {'MATCH' if ok else 'DIFFERENCES'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
