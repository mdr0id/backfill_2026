# NEAR wallet report

The wallet report for NEAR mainnet, in the same row format as the Aptos, Ethereum, BNB Smart Chain, and Cosmos Hub reports:
- **Wallet report:** for one wallet and a time window, every change in its NEAR balance with its cause, every change in each token you name, the fee of each transaction it signed, and every access key added or deleted.
- **Supply report:** native NEAR's and each token's total supply at both ends of the window.

| File | Approach |
|---|---|
| `near-report.py` | Quicknode RPC: `query` at past heights, `EXPERIMENTAL_changes`, `EXPERIMENTAL_tx_status`, and `EXPERIMENTAL_receipt`. Finds one wallet's activity by binary-searching its state, without scanning blocks. |

Quicknode Streams does not support NEAR: NEAR is not on the [Streams supported-chains list](https://www.quicknode.com/docs/streams/supported-chains) (updated December 7, 2026). So this RPC report is the Quicknode route for NEAR, and R13 cannot be met with a Stream.

Status: all five tests passed on 2026-12-08; the Results section below has the details. Not yet tested: `gas_reward` rows, an access key deleted, an account with a contract, a block with several token receipts for one wallet, and a window as long as a year.

## Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode NEAR mainnet endpoint. It serves the archive from genesis (height 9820210).

## Run

```
export QN_NEAR_URL='<NEAR HTTP Provider URL>'
python near/near-report.py --address alice.near [--tokens usdt.tether-token.near] [--start ISO] [--end ISO] > near_wallet.jsonl 2> near_wallet.log
python near/near-report.py --supply-tokens near,usdt.tether-token.near [--start ISO] [--end ISO] > near_supply.jsonl 2> near_supply.log
```

- `--start` defaults to `2026-01-01T00:00:00Z`. The window starts at the first block at or after that time. Without `--end`, it runs to the latest final block.
- `--start-height` and `--end-height` set the window by height instead. Keep `--end-height` at or below the latest block.
- `--tokens` lists the token contracts to follow. NEAR has no RPC call that lists a wallet's tokens, so only the ones you name are reported.
- Every account must be a valid NEAR account ID. Anything else stops the run before any request.

## How the wallet report finds activity

NEAR RPC has no index from an account to its transactions, nothing like `tx_search` or `eth_getLogs`. So the report reads the wallet's state at past heights and halves the window until it has each block where that state changed. The state it compares:
- the account: balance, locked balance, storage used, and code hash
- each access key, its permission, and its nonce
- the balance of each token in `--tokens`

Every transaction the wallet signs raises a key's nonce, and a nonce never goes back down. A wallet with no contract can lose NEAR only through a transaction it signs. So between two reads, any change shows up as a difference, and the search finds every block where the wallet changed. Each change costs about 26 reads over a year of blocks.

For each block found:
1. **NEAR:** `EXPERIMENTAL_changes` `account_changes` gives each change in the balance and its cause: the transaction the wallet signed (`tx_hash`) or the receipt that reached it (`receipt_hash`).
2. **Signed transactions:** `EXPERIMENTAL_tx_status` gives the actions, the receiver, the status, and `tokens_burnt` for every outcome.
3. **Receipts:** `EXPERIMENTAL_receipt` gives the sender (`predecessor_id`) and the actions. A sender of `system` is a refund.
4. **Access keys:** keys present after the block but not before, or the reverse, become `admin` rows. `all_access_key_changes` names the cause. Two things that change on every use are left out of that comparison: the nonce, which every signed transaction raises, and the `allowance` of a function-call key, which falls each time the key pays for gas.
5. **Tokens:** `EXPERIMENTAL_changes` `data_changes` on the token contract, with an empty key prefix, lists the receipts that wrote to it in that block. The report keeps the function calls the wallet sent or that name the wallet in their arguments, skipping storage registrations.

## Fees

When the wallet signs a transaction, NEAR deducts the deposits and the gas at its full prepaid price in the block that includes it. Unused gas comes back later as a receipt from `system`. The report writes:
- `transfer` rows for that movement: the deposit (`kind` `transfer` or `function_call`), the rest as `gas_prepaid`, and the return as `gas_refund`
- a `fee` row per signed transaction: `tokens_burnt` summed over the transaction outcome and every receipt outcome. That is the NEAR the transaction cost the signer, and what NEAR explorers show as the fee

The reconciliation counts the `transfer` rows, not the `fee` rows, so the fee is not counted twice.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | Change in the wallet's NEAR balance, split by cause: `transfer`, `function_call`, `gas_prepaid`, `gas_refund`, `refund`, `stake`, `create_account`, `delete_account`, or the cause type for changes without a receipt, such as `validator_accounts_update`. Or a change in a token balance, with `kind` the method that moved it: `ft_transfer`, `ft_transfer_call`, `ft_resolve_transfer`, `mint`, `burn`, or whatever the contract calls it. Rows from a receipt carry `receipt_id`; rows from a signed transaction carry `tx_hash` |
| `fee` | Transaction the wallet signed: `fee_base_units` in yoctoNEAR, gas burnt, the receiver, and the action types |
| `admin` | Access key added to or deleted from the wallet: `full_access_key_added`, `full_access_key_deleted`, `function_call_key_added`, `function_call_key_deleted`. `subject` is the public key, `permission` its permission without the allowance, and `event` plus `tx_hash` or `receipt_id` the cause |
| `unexplained` | Block where a token balance changed by more than the receipts found account for |
| `status` | At the window's last block: balance, locked balance, storage, code hash, access keys with permissions (without allowance) and nonces, and token balances |

## Reconciliation

Stderr prints, per asset, the wallet's balance change over the window against the rows found, read at the block before the window and its last block. It also counts the blocks that changed the wallet and the transactions it signed, and lists the `admin` actions found.

For NEAR, the rows come from the chain's own record of each change, so a mismatch means the search missed a block. That can only happen on an account with a contract deployed, and the report warns when the wallet has one. For tokens, each block where the receipts found don't add up to the change gets an `unexplained` row.

## What this covers

| Requirement | On NEAR |
|---|---|
| R1, from 2026-01-01 | `--start` default. The window starts at the first block at or after that time; T1 started at `2026-11-30T00:00:00.149` for a start of `2026-11-30T00:00:00Z` |
| R2, all in and out transactions, no block scan | State search keyed to the wallet, then `EXPERIMENTAL_changes` per block found |
| R3, fee per transaction | `fee` rows from `tokens_burnt`. NEAR is not on the R3 list |
| R6 mint, R8 burn | Token `transfer` rows with `kind` `mint` or `burn` where they reach the wallet. The supply report gives the net change over the window, not itemized |
| R7 owner change | `admin` rows for full-access keys added or deleted. A full-access key is control of a NEAR account. T4 found a full-access key added by a receipt; T5 showed a function-call key in use makes no `admin` row. Owner fields inside a token contract are not read yet |
| R9 freeze, R10 blacklist | A blacklist action that moves the wallet's token balance appears as a `transfer` row named for its method. One that only marks the wallet, with no balance change, is not seen |
| R13 Streams | Quicknode Streams does not support NEAR, so no Stream can be built. This RPC report gives the same rows without scanning blocks |

## Limits

- **Contract accounts:** on an account with a contract, a balance can fall without a signed transaction. A change that reverses between two reads is then missed. The report warns, and the reconciliation shows it.
- **Tokens:** only the tokens in `--tokens` are followed. A token change that reverses between two reads is missed unless the wallet signed something in between.
- **Receipts and transactions:** NEAR RPC does not return the transaction a receipt came from. Incoming transfers and keys added by contracts carry `receipt_id`, not `tx_hash`.
- **Token rows across several receipts:** where one block has several receipts for the wallet on one token, each row takes its amount from the call's `amount` argument. A refund from `ft_resolve_transfer` has no such argument, so it shows up as an `unexplained` row.
- **Function-call key allowance:** left out of the key comparison, so an allowance changed by deleting and re-adding the same key in one block shows no `admin` row.
- **Freeze and blacklist:** not read as contract state. The method names for USDT on NEAR are not confirmed.
- **Busy wallets:** each block that changes the wallet costs a few requests. A wallet that transacts every block over a long window makes a long run.
- **Read timeouts:** the script retries rate limits and server errors, not read timeouts. A request that times out stops the run.

## Tests

Every test runs on public accounts. Run from the repository root.

```
export QN_NEAR_URL='<NEAR HTTP Provider URL>'
mkdir -p out
```

**Endpoint check.** This covers three calls beyond the archive and `view_account` reads: `EXPERIMENTAL_tx_status` on a transaction from January 2026, `EXPERIMENTAL_receipt`, and `EXPERIMENTAL_changes` `data_changes` on USDT. Each line should start `OK`. The `data_changes` line can show 0 changes when USDT was idle in the blocks it read; the T2/T3 finder checks it at a block with a USDT transfer:

```
python3 - <<'EOF'
import json, os, requests
url = os.environ["QN_NEAR_URL"].rstrip("/")
s = requests.Session()

def rpc(method, params):
    out = s.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60).json()
    if "error" in out:
        return None, json.dumps(out["error"])[:200]
    return out["result"], None

def first_tx(start, stop):
    for h in range(start, stop):
        blk, _ = rpc("block", {"block_id": h})
        for c in (blk or {}).get("chunks", []):
            ch, _ = rpc("chunk", {"chunk_id": c["chunk_hash"]})
            for tx in (ch or {}).get("transactions", []):
                return tx, h
    raise SystemExit(f"FAIL no transaction found in heights {start}..{stop}")

tx, h = first_tx(179199135, 179199200)
res, err = rpc("EXPERIMENTAL_tx_status", {"tx_hash": tx["hash"], "sender_account_id": tx["signer_id"], "wait_until": "EXECUTED"})
print(("OK   " if res else "FAIL ") + f"EXPERIMENTAL_tx_status on {tx['hash']} at height {h}: " + (f"{len(res['receipts_outcome'])} receipt outcomes" if res else err))
rid = res["receipts_outcome"][0]["id"] if res else None
rc, err = rpc("EXPERIMENTAL_receipt", {"receipt_id": rid})
print(("OK   " if rc else "FAIL ") + f"EXPERIMENTAL_receipt {rid}: " + (f"from {rc['predecessor_id']} to {rc['receiver_id']}" if rc else err))

final, _ = rpc("block", {"finality": "final"})
top = final["header"]["height"]
for h in range(top - 3, top - 300, -1):
    res, err = rpc("EXPERIMENTAL_changes", {"changes_type": "data_changes", "account_ids": ["usdt.tether-token.near"], "block_id": h, "key_prefix_base64": ""})
    if err or res["changes"]:
        break
print(("OK   " if not err else "FAIL ") + f"EXPERIMENTAL_changes data_changes on USDT at height {h}: " + (f"{len(res['changes'])} changes from {len({c['cause'].get('receipt_hash') for c in res['changes']})} receipts" if not err else err))
EOF
```

**T1: NEAR and USDT supply** over 7 days:

```
python3 near/near-report.py --supply-tokens near,usdt.tether-token.near --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/near_t1_supply.jsonl 2> out/near_t1_supply.log
```

**Finding T2 and T3 wallets.** This reads the transactions in the last 300 blocks and writes `out/near_test_wallets.env`. It accepts only accounts with no contract deployed and valid account IDs:
- **T2:** an account that sent NEAR with a `Transfer` action, named accounts first
- **T3:** a USDT `ft_transfer` recipient, the height that included the transaction, and the block where its receipt ran on USDT. It also checks `data_changes` there; the count on stderr should be above 0

```
python3 - <<'EOF' > out/near_test_wallets.env
import base64, json, os, re, sys, requests
from concurrent.futures import ThreadPoolExecutor
url = os.environ["QN_NEAR_URL"].rstrip("/")
s = requests.Session()
USDT = "usdt.tether-token.near"
NO_CODE = "1" * 32
ACCOUNT_ID = re.compile(r"^(?=.{2,64}$)(([a-z\d]+[-_])*[a-z\d]+\.)*([a-z\d]+[-_])*[a-z\d]+$")

def rpc(method, params):
    out = s.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60).json()
    return out.get("result")

def log(*args):
    print(*args, file=sys.stderr)

top = rpc("block", {"finality": "final"})["header"]["height"]

def txs(h):
    found = []
    for c in (rpc("block", {"block_id": h}) or {}).get("chunks", []):
        found += [(h, tx) for tx in (rpc("chunk", {"chunk_id": c["chunk_hash"]}) or {}).get("transactions", [])]
    return found

with ThreadPoolExecutor(8) as pool:
    all_txs = [t for found in pool.map(txs, range(top - 300, top)) for t in found]
log(f"{len(all_txs)} transactions in heights {top - 300}..{top}")

def plain(account):
    acct = rpc("query", {"request_type": "view_account", "finality": "final", "account_id": account}) or {}
    return acct.get("code_hash") == NO_CODE

# T2: a plain account that sent NEAR with a Transfer action, named accounts first
senders = []
for h, tx in all_txs:
    if tx["signer_id"] != tx["receiver_id"] and ACCOUNT_ID.match(tx["signer_id"]) and \
            any(isinstance(a, dict) and "Transfer" in a for a in tx["actions"]):
        senders.append((not tx["signer_id"].endswith(".near"), h, tx["signer_id"]))
t2 = next(((h, who) for _, h, who in sorted(set(senders))[:20] if plain(who)), None)

# T3: a USDT ft_transfer to a plain account, and the block where its receipt ran on USDT
transfers = []
for h, tx in all_txs:
    for a in tx["actions"]:
        call = a.get("FunctionCall", {}) if isinstance(a, dict) else {}
        if tx["receiver_id"] == USDT and call.get("method_name") == "ft_transfer":
            to = json.loads(base64.b64decode(call["args"])).get("receiver_id", "")
            if ACCOUNT_ID.match(to):
                transfers.append((not to.endswith(".near"), h, to, tx["hash"], tx["signer_id"]))
t3 = None
for _, h, to, tx_hash, signer in sorted(transfers)[:10]:
    if not plain(to):
        continue
    st = rpc("EXPERIMENTAL_tx_status", {"tx_hash": tx_hash, "sender_account_id": signer, "wait_until": "EXECUTED"})
    ran = [o for o in (st or {}).get("receipts_outcome", []) if o["outcome"]["executor_id"] == USDT]
    if not ran:
        continue
    rh = rpc("block", {"block_id": ran[0]["block_hash"]})["header"]["height"]
    ch = rpc("EXPERIMENTAL_changes", {"changes_type": "data_changes", "account_ids": [USDT], "block_id": rh, "key_prefix_base64": ""})
    log(f"T3 transfer {tx_hash}: included at {h}, ran on USDT at {rh}; data_changes there: {len((ch or {}).get('changes', []))} changes")
    t3 = (h, rh, to)
    break

if t2:
    log(f"T2: {t2[1]} sent NEAR at height {t2[0]}")
    print(f"export T2={t2[1]} T2_H={t2[0]}")
else:
    log("T2: no plain account sent a Transfer in these blocks; run again")
if t3:
    log(f"T3: {t3[2]} received USDT, receipt at height {t3[1]}")
    print(f"export T3={t3[2]} T3_H={t3[0]} T3_END={t3[1] + 2}")
else:
    log("T3: no USDT ft_transfer to a plain account in these blocks; run again")
EOF
cat out/near_test_wallets.env
source out/near_test_wallets.env
```

USDT moves about once per 150 blocks on NEAR, so if either line says `run again`, run the finder again.

**T2: a wallet that sends NEAR,** over 100 blocks either side of the transfer the finder found. A short window keeps the run quick on accounts that transact often:

```
python3 near/near-report.py --address "$T2" --start-height $((T2_H - 100)) --end-height $((T2_H + 100)) > out/near_t2_wallet.jsonl 2> out/near_t2_wallet.log
```

**T3: an incoming USDT transfer,** from the block that included the transaction to two blocks after its receipt ran on USDT:

```
python3 near/near-report.py --address "$T3" --tokens usdt.tether-token.near --start-height "$T3_H" --end-height "$T3_END" > out/near_t3_usdt.jsonl 2> out/near_t3_usdt.log
```

**Finding a T4 key change.** This reads the transactions and action receipts in the last 2,000 blocks (about 18,000 requests) and writes `out/near_key_test_t4.env`. Receipts matter here: most keys are added by contracts, such as account creation through `near` or a relayer, and those `AddKey` actions appear only in receipts. A first version that read only transactions found 0 key changes in 600 blocks.

It ranks key changes on the signer's own account first, then full-access keys, then deletions, and accepts only accounts with no contract. For the one it picks, it reads the key with `view_access_key` in each block from 2 before to 7 after the block it was seen in, to find the block where the key appeared or went. That before-and-after reading is the independent check the report's `admin` row is compared with:

```
SCAN_BLOCKS=2000 python3 - <<'EOF' > out/near_key_test_t4.env
import os, re, sys, requests
from concurrent.futures import ThreadPoolExecutor
url = os.environ["QN_NEAR_URL"].rstrip("/")
s = requests.Session()
BLOCKS = int(os.environ.get("SCAN_BLOCKS", "600"))
NO_CODE = "1" * 32
ACCOUNT_ID = re.compile(r"^(?=.{2,64}$)(([a-z\d]+[-_])*[a-z\d]+\.)*([a-z\d]+[-_])*[a-z\d]+$")
PUBLIC_KEY = re.compile(r"^(ed25519|secp256k1):[1-9A-HJ-NP-Za-km-z]+$")

def rpc(method, params):
    out = s.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60).json()
    return out.get("result")

def log(*args):
    print(*args, file=sys.stderr)

top = rpc("block", {"finality": "final"})["header"]["height"]

def items(h):
    """(height, signer, receiver, actions, source) for each transaction and action receipt in the block's chunks."""
    found = []
    for c in (rpc("block", {"block_id": h}) or {}).get("chunks", []):
        ch = rpc("chunk", {"chunk_id": c["chunk_hash"]}) or {}
        for tx in ch.get("transactions", []):
            found.append((h, tx["signer_id"], tx["receiver_id"], tx["actions"], "tx " + tx["hash"]))
        for r in ch.get("receipts", []):
            act = (r.get("receipt") or {}).get("Action")
            if act:
                found.append((h, act.get("signer_id"), r["receiver_id"], act.get("actions") or [], "receipt " + r["receipt_id"]))
    return found

with ThreadPoolExecutor(8) as pool:
    all_items = [i for found in pool.map(items, range(top - BLOCKS, top)) for i in found]
log(f"{len(all_items)} transactions and receipts in heights {top - BLOCKS}..{top}")

def plain(account):
    acct = rpc("query", {"request_type": "view_account", "finality": "final", "account_id": account}) or {}
    return acct.get("code_hash") == NO_CODE

def key_at(account, key, block_id):
    """The access key's permission at a block, or None where the account has no such key."""
    res = rpc("query", {"request_type": "view_access_key", "block_id": block_id, "account_id": account, "public_key": key}) or {}
    return res.get("permission")

def scope(permission):
    return "full_access" if permission == "FullAccess" else "function_call"

changes, seen = [], set()
for h, signer, account, actions, source in all_items:
    keyacts = []
    for a in actions:
        if isinstance(a, dict) and "AddKey" in a:
            keyacts.append(("added", a["AddKey"]["public_key"], a["AddKey"]["access_key"]["permission"]))
        elif isinstance(a, dict) and "DeleteKey" in a:
            keyacts.append(("deleted", a["DeleteKey"]["public_key"], None))
    for verb, key, perm in keyacts:
        if (account, key, verb) in seen or not ACCOUNT_ID.match(account or "") or not PUBLIC_KEY.match(key):
            continue
        seen.add((account, key, verb))
        rank = (0 if signer == account else 1, 0 if perm == "FullAccess" else 1 if verb == "deleted" else 2)
        changes.append((rank, h, source, signer, account, verb, key, len(keyacts)))
log(f"{len(changes)} key changes found")

def applied(account, key, h):
    """(height, before, after) for the first block near h where the key appeared or went, or None."""
    prev = None
    for height in range(h - 2, h + 8):
        blk = rpc("block", {"block_id": height})
        if not blk:
            continue  # no block produced at this height
        now = key_at(account, key, blk["header"]["hash"])
        if prev is not None and (prev is False) != (now is None):
            return height, (None if prev is False else prev), now
        prev = False if now is None else now
    return None

t4 = None
for rank, h, source, signer, account, verb, key, n in sorted(changes)[:15]:
    if not plain(account):
        continue
    found = applied(account, key, h)
    if not found or (verb == "added") != (found[2] is not None):
        log(f"skip {source}: no block near {h} where {key} was {verb} on {account}")
        continue
    rh, before, after = found
    expect = f"{scope(after if verb == 'added' else before)}_key_{verb}"
    log(f"T4: {account}: {expect} {key} from {source} (signer {signer}), seen at {h}, applied at {rh}")
    log(f"T4 independent check: key {'absent' if before is None else 'present'} before, {'absent' if after is None else 'present'} after; {n} key change(s) in that action list")
    t4 = (account, rh, rh + 2, key, expect, n)
    break

if t4:
    print(f"export T4={t4[0]} T4_H={t4[1]} T4_END={t4[2]} T4_KEY={t4[3]} T4_EXPECT={t4[4]} T4_N={t4[5]}")
else:
    log("T4: no usable key change in these blocks; run again or raise SCAN_BLOCKS")
EOF
cat out/near_key_test_t4.env
source out/near_key_test_t4.env
```

**T4: an access key change,** from the block where the key changed to two blocks after:

```
python3 near/near-report.py --address "$T4" --start-height "$T4_H" --end-height "$T4_END" > out/near_t4_key.jsonl 2> out/near_t4_key.log
echo "T4 expected: $T4_EXPECT $T4_KEY ($T4_N key change(s))"
grep '"record": "admin"' out/near_t4_key.jsonl | python3 -c 'import json,sys; [print("T4 got:     ", r["action"], r["subject"], "cause", r["event"], r["tx_hash"] or r["receipt_id"]) for r in map(json.loads, sys.stdin)]'
```

**Finding a T5 wallet.** This reads the transactions in the last 600 blocks and writes `out/near_t5_wallet.env`: an account with no contract that signed a function call with a function-call key, checked with `view_access_key` at that height:

```
python3 - <<'EOF' > out/near_t5_wallet.env
import os, re, sys, requests
from concurrent.futures import ThreadPoolExecutor
url = os.environ["QN_NEAR_URL"].rstrip("/")
s = requests.Session()
NO_CODE = "1" * 32
ACCOUNT_ID = re.compile(r"^(?=.{2,64}$)(([a-z\d]+[-_])*[a-z\d]+\.)*([a-z\d]+[-_])*[a-z\d]+$")

def rpc(method, params):
    out = s.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60).json()
    return out.get("result")

def log(*args):
    print(*args, file=sys.stderr)

top = rpc("block", {"finality": "final"})["header"]["height"]

def txs(h):
    found = []
    for c in (rpc("block", {"block_id": h}) or {}).get("chunks", []):
        found += [(h, tx) for tx in (rpc("chunk", {"chunk_id": c["chunk_hash"]}) or {}).get("transactions", [])]
    return found

with ThreadPoolExecutor(8) as pool:
    all_txs = [t for found in pool.map(txs, range(top - 600, top)) for t in found]

def plain(account):
    acct = rpc("query", {"request_type": "view_account", "finality": "final", "account_id": account}) or {}
    return acct.get("code_hash") == NO_CODE

t5, seen = None, set()
for h, tx in all_txs:
    signer = tx["signer_id"]
    if signer in seen or signer == tx["receiver_id"] or not ACCOUNT_ID.match(signer) or \
            not any(isinstance(a, dict) and "FunctionCall" in a for a in tx["actions"]):
        continue
    seen.add(signer)
    if len(seen) > 40:
        break
    key = rpc("query", {"request_type": "view_access_key", "block_id": h, "account_id": signer, "public_key": tx["public_key"]}) or {}
    perm = key.get("permission")
    if isinstance(perm, dict) and "FunctionCall" in perm and plain(signer):
        log(f"T5: {signer} signed {tx['hash']} at height {h} with a function-call key for {perm['FunctionCall'].get('receiver_id')}")
        t5 = (signer, h)
        break

if t5:
    print(f"export T5={t5[0]} T5_H={t5[1]}")
else:
    log("T5: no plain account signed with a function-call key in these blocks; run again")
EOF
cat out/near_t5_wallet.env
source out/near_t5_wallet.env
```

**T5: a function-call key in use,** over a few blocks around the transaction. The key's allowance falls when it pays for gas; this checks that makes no `admin` row:

```
python3 near/near-report.py --address "$T5" --start-height $((T5_H - 2)) --end-height $((T5_H + 3)) > out/near_t5_fckey.jsonl 2> out/near_t5_fckey.log
```

Checks:

```
grep -H -E "MISMATCH|warning|Traceback|error" out/near_*.log
grep -H -E "\-> (OK|MISMATCH)|admin:|supply |signed by" out/near_*.log
for f in out/near_*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
grep -o '"kind": "[a-z_]*"' out/near_t2_wallet.jsonl | sort | uniq -c
grep '"asset": "usdt' out/near_t3_usdt.jsonl | grep -o '"kind": "[a-z_]*"\|"direction": "[a-z]*"\|"amount": "[0-9.]*"\|"counterparty": "[^"]*"'
```

The first `grep` prints nothing when every check passed.

| Test | Passes when |
|---|---|
| Endpoint check | Three `OK` lines |
| T1 | Two `status` rows: NEAR's supply at both ends with a positive change (inflation), and USDT's supply at both ends |
| T2 | NEAR `OK`; `transfer` rows with `kind` `transfer`, `gas_prepaid`, and `gas_refund`, and a `fee` row for each transaction the wallet signed |
| T3 | One USDT `transfer` row `in`, `kind` `ft_transfer`, with the sender as `counterparty`; USDT `OK`; no `unexplained` rows |
| T4 | As many `admin` rows as `T4_N`, one with `action` `T4_EXPECT` and `subject` `T4_KEY`, and its cause filled in; NEAR `OK`; the finder's independent check shows the key absent before and present after for an add, or the reverse for a delete |
| T5 | No `admin` rows and no `# admin:` line; at least one `fee` row; NEAR `OK` |

### Results

All runs on 2026-12-08.

| Test | Input | Result |
|---|---|---|
| Endpoint check | | Passed. `EXPERIMENTAL_tx_status` on `CAfbZDpXuUR7zf9AdhRFFzfHvKJkEqnpR6k6hkrAq7FQ` at height 179199135, the first minutes of 2026 (8 receipt outcomes). `EXPERIMENTAL_receipt` returned its first receipt. `data_changes` on USDT returned no error but 0 changes in the ~297 blocks it read; the finder then found 3 changes at height 228175328, where a USDT transfer ran, so the empty key prefix works |
| T1 | `near`, `usdt.tether-token.near`, 2026-11-30 to 2026-12-07 (heights 226832283 to 227885871) | Passed. The window started at `2026-11-30T00:00:00.149` and ended at `2026-12-06T23:59:59.529`. NEAR supply 1,313,059,786.869438 at height 226832282 and 1,313,670,207.683285 at height 227885871: a rise of 610,420.813847 NEAR from inflation. USDT supply 525,944,120.793709 at both ends, no change |
| T2 | `wallet1_latency.near`, heights 228175177 to 228175377 | Passed. 2 blocks changed the wallet; it signed 1 transaction. NEAR `OK`: a change of -44,636,512,500,000,000,001 yoctoNEAR, all explained. Rows: 3 `transfer` (`transfer`, `gas_prepaid`, `gas_refund`), 1 `fee`, 1 `status`. The first finder found no T2 account because it accepted only `name.near` accounts; it now accepts any account with no contract |
| T3 | `tx-bench-buddy.near`, `--tokens usdt.tether-token.near`, heights 228175327 to 228175330 | Passed. Transaction `9gamdVzi15Q2ExsAKGg7hBAiXBW3JWG2sn679AKeCMnm` was included at 228175327 and ran on USDT at 228175328. 1 block changed the wallet; it signed nothing. One USDT `transfer` row: `in`, `ft_transfer`, 0.000001 USDT from `tx-bench.near`. USDT `OK` (+1 base unit), NEAR `OK` (no change). Rows: 1 `transfer`, 1 `status` |
| T4 | `48ba8bb91b3fbe17dbc415c06e2bd0411e0a5bf6a7e7e94158b82273c61aaf95`, heights 228179359 to 228179361 | Passed. 1 block changed the wallet; it signed nothing; NEAR `OK` (no change). One `admin` row: `full_access_key_added`, `ed25519:EyCwxevmgx9namevLpfwDi59nKA2bRgpjyMf53dYrUuA`, cause `receipt_processing` with receipt `Ad9Mg7wgY7hegh71NModBwxRdjKBuUHjknLEkzGtEHR1`, matching the finder's expected action, key, and count of 1. The first finder read only transactions and found 0 key changes in 600 blocks; reading receipts as well found this one in 2,000 |
| T5 | `astrostakers-mainnet.near`, heights 228179690 to 228179695 | Passed. The wallet signed `2UFH3CczSRKJFf18jG6SH85Qwqj2XmYzkW6hqJ4gGG5d` at 228179692 with a function-call key for `v1.signer`. 2 blocks changed the wallet; it signed 1 transaction. No `admin` rows. NEAR `OK`: a change of -865,787,985,507,900,000,000 yoctoNEAR, all explained. Rows: 2 `transfer`, 1 `fee`, 1 `status`. Writing this test found that the report compared keys with their `allowance`, which falls each time a function-call key pays for gas, so every use would have shown as a key deleted and added; the report now compares keys without it |
