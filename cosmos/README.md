# Cosmos Hub wallet report

The wallet report for the Cosmos Hub (`cosmoshub-4`), in the same row format as the Aptos, Ethereum, and BNB Smart Chain reports:
- **Wallet report:** for one wallet and a time window, every coin movement in or out of the wallet (ATOM and IBC tokens), the fee of each transaction, and every authz grant, fee grant, and withdraw address change involving it.
- **Supply report:** each denom's total supply at both ends of the window.

| File | Approach |
|---|---|
| `cosmos-report.py` | Quicknode RPC: CometBFT JSON-RPC (`tx_search`, `block_search`, `block_results`) and Cosmos REST at past heights. Finds one wallet's activity without scanning blocks. |

Quicknode has no Cosmos Streams, so this report is the Quicknode route for the Cosmos Hub.

Status: all three tests passed on 2026-12-08; the Results section below has the details. Not yet tested: a `reward` row (the T2 wallet sends its rewards to a separate withdraw address), an authz or fee grant, and a withdraw address change, since none reached the test wallets in their windows.

## Requirements

- Python 3 with `requests` (`pip install requests`)
- A Quicknode Cosmos Hub endpoint. Quicknode serves the archive from height 5200791, the start of `cosmoshub-4`, with transaction indexing for `tx_search` and block event indexing for `block_search`. The same URL serves CometBFT JSON-RPC and Cosmos REST.

## Run

```
export QN_COSMOS_URL=https://<name>.cosmos-mainnet.quiknode.pro/<token>/
python cosmos/cosmos-report.py --address cosmos1... [--start ISO] [--end ISO] > cosmos_wallet.jsonl 2> cosmos_wallet.log
python cosmos/cosmos-report.py --supply-denoms uatom [--start ISO] [--end ISO] > cosmos_supply.jsonl 2> cosmos_supply.log
```

- `--start` defaults to `2026-01-01T00:00:00Z`. Without `--end`, the window runs to the latest block.
- `--start-height` and `--end-height` set the window by height instead.
- The address must be bech32 with the `cosmos` prefix and a valid checksum. Anything else stops the run before any request.

## How the wallet report finds activity

1. **Transactions:** `tx_search` on four queries over the window's heights, merged by hash:
   - `coin_spent.spender`: coins left the wallet
   - `coin_received.receiver`: coins reached the wallet
   - `message.sender`: the wallet signed a message, even one that moved nothing
   - `cosmos.authz.v1beta1.EventGrant.grantee`: another address granted the wallet permissions
2. **Block events:** `block_search` on the same coin events finds blocks where coins moved outside a transaction, such as unbonding completing at the end of the unbonding period. `block_results` gives those events.
3. **Rows from events:** each transaction's `coin_spent` and `coin_received` events give the movements. The `message` events name the message that moved them.

Every query is keyed to the wallet's address, so the node only walks that wallet's own history. A query on a message type alone, such as every `MsgDelegate`, makes the node walk every match since 2019 and times out; the wallet finder in Tests reads `block_results` instead.

## Fees

Most Cosmos SDK chains name the fee and its payer in the transaction's `tx` event. The Cosmos Hub runs the feemarket module, which does not:
- The `tx` events hold only `acc_seq` and `signature`.
- The fee is the payer's `coin_spent` outside any message (no `msg_index`), sent to the feemarket module account `cosmos13pxn9n3qw79e03844rdadagmg0nshmwf7qvuye`.
- `fee_pay` gives the base fee and `tip_pay` the tip and the address it went to. The two add up to the fee.

The report reads the `tx` event where it names the fee, and otherwise takes the payer's spend outside any message. The `fee` row's `fee_detail` carries `signer`, `base_fee`, `tip`, and `tip_payee`.

## Rows

| `record` | One row per |
|---|---|
| `transfer` | Coin movement in or out of the wallet, one per denom. `kind` comes from the message: `transfer`, `delegate`, `undelegate`, `redelegate`, `reward`, `commission`, `ibc_transfer`, `ibc_receive`, `ibc_refund`, `gov_deposit`, `authz_exec`, or `unbonding_completed`. `counterparty_module` names module accounts (`bonded_tokens_pool`, `not_bonded_tokens_pool`, `distribution`, `gov`, `feemarket_fee_collector`, and others) |
| `fee` | Transaction the wallet paid for or moved coins in: `fee_base_units` in uatom, `fee_coins`, `payer` (with a fee grant, or for a transfer someone else sent, the payer is another address), gas wanted and used, and the base fee and tip (see Fees) |
| `admin` | Authz grant or revoke (`authz_granted`, `authz_revoked`), fee grant or revoke, or withdraw address change, involving the wallet |
| `unexplained` | Block where the wallet's balance of a denom changed that no row accounts for. Searched only for a denom that does not reconcile |
| `status` | At the window's last block: balances, delegations, unbonding delegations, unclaimed rewards, withdraw address, and authz and fee grants by and to the wallet |

## Reconciliation

Stderr prints, per denom, the wallet's balance change over the window against the rows found. The balances are read at the block before the window and at its last block, using the `x-cosmos-block-height` header. Stderr also counts the transactions found and how many the wallet paid for.

Where a denom does not match, the script halves the window to find each block where that balance changed, and writes an `unexplained` row for each one no row covers.

## What this covers

| Requirement | On the Cosmos Hub |
|---|---|
| R1, from 2026-01-01 | `--start` default |
| R2, all in and out transactions, no block scan | Event-indexed `tx_search` and `block_search`, keyed to the wallet |
| R3, fee per transaction | `fee` rows, from the `tx` event or the feemarket layout |
| R6 mint, R8 burn | The Hub's x/mint module mints ATOM every block in block events, and IBC vouchers mint and burn per transfer. The supply report gives each denom's supply change over the window, not itemized |
| R7 owner change | Authz grants, fee grants, and withdraw address changes, the ways another address gains control of a wallet's coins or rewards |
| R9 freeze, R10 blacklist | The Hub's tokens have no issuer, freeze, or blacklist. x/bank blocks sends only to module accounts. Stated, not searched |
| R11 "cosmos, kava" | Cosmos Hub covered here. Kava is not on Quicknode |

## Limits

- **Indexing:** `tx_search` and `block_search` depend on the endpoint indexing those events. A query the endpoint refuses is printed as a warning, and the reconciliation then shows what is missing. The test endpoint indexed both.
- **Balance searches:** the `unexplained` search halves the window, so a balance that changes and changes back between two reads is not seen.
- **Rewards:** staking rewards accrue without moving coins. They appear as `reward` rows only when withdrawn, which also happens automatically on delegate, undelegate, and redelegate. Unclaimed rewards are in `status`.
- **Withdraw addresses:** where a wallet has set a withdraw address, its rewards go there, so they are not movements of the wallet and have no rows in its report. The withdraw address is in `status`; run the report on it for those rewards.
- **Read timeouts:** the script retries rate limits and server errors, not read timeouts. A query that times out stops the run.

## Tests

Every test runs on public addresses. Run from the repository root.

```
export QN_COSMOS_URL=https://<name>.cosmos-mainnet.quiknode.pro/<token>/
mkdir -p out
```

**Endpoint check.** The script reads CometBFT JSON-RPC and Cosmos REST from the same URL. The first line should show `cosmoshub-4 tx_index on` and the second a uatom amount:

```
curl -s -X POST "$QN_COSMOS_URL" -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"status","params":{}}' | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(r["node_info"]["network"], "tx_index", r["node_info"]["other"]["tx_index"], "earliest", r["sync_info"]["earliest_block_height"], "latest", r["sync_info"]["latest_block_height"])'
curl -s "${QN_COSMOS_URL%/}/cosmos/bank/v1beta1/supply/by_denom?denom=uatom"
```

**T1: ATOM supply** over 7 days:

```
python cosmos/cosmos-report.py --supply-denoms uatom --start 2026-11-30T00:00:00Z --end 2026-12-07T00:00:00Z > out/cosmos_t1_supply.jsonl 2> out/cosmos_t1_supply.log
```

**Finding test wallets.** This reads `block_results` for 400 blocks at a time. It lists wallets that sent `MsgDelegate` themselves (not through authz) and unbondings that completed, with the height of each:

```
python3 - <<'EOF'
import collections, os, requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
url = os.environ["QN_COSMOS_URL"].rstrip("/")
session = requests.Session()

def rpc(method, **params):
    out = session.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60).json()
    if "error" in out:
        raise SystemExit(f"{method}: {out['error']}")
    return out["result"]

def unix(text):
    return datetime.fromisoformat(text[:19] + "+00:00").timestamp()

sync = rpc("status")["sync_info"]

def height_at(iso):
    lo, hi = int(sync["earliest_block_height"]), int(sync["latest_block_height"])
    while lo < hi:
        mid = (lo + hi) // 2
        if unix(rpc("header", height=str(mid))["header"]["time"]) < unix(iso):
            lo = mid + 1
        else:
            hi = mid
    return lo

def attrs(event):
    return {a["key"]: a["value"] for a in event.get("attributes") or []}

def scan(iso, blocks):
    start = height_at(iso)
    heights = range(start, start + blocks)
    with ThreadPoolExecutor(8) as pool:
        return list(zip(heights, pool.map(lambda h: rpc("block_results", height=str(h)), heights)))

stakers = collections.Counter()
for h, res in scan("2026-12-05T12:00:00", 400):
    for tx in res.get("txs_results") or []:
        evs = tx.get("events") or []
        messages = [attrs(e) for e in evs if e["type"] == "message"]
        if not any(m.get("action") == "/cosmos.staking.v1beta1.MsgDelegate" for m in messages):
            continue
        sender = next((m["sender"] for m in messages if m.get("sender")), None)
        for e in evs:
            if e["type"] == "delegate":
                stakers[attrs(e).get("delegator") or sender] += 1
print("== T2: wallets that sent MsgDelegate in 400 blocks from 2026-12-05 12:00 UTC")
for address, n in stakers.most_common(15):
    print(n, address)

print("== T3: unbondings completed in 400 blocks from 2026-12-04 12:00 UTC")
for h, res in scan("2026-12-04T12:00:00", 400):
    for e in res.get("finalize_block_events") or []:
        if e["type"] == "complete_unbonding":
            a = attrs(e)
            print(h, rpc("header", height=str(h))["header"]["time"][:19], a.get("delegator"), a.get("amount"))
EOF
```

**T2: a staking wallet** over 30 days. The run below used `cosmos1ry07cxx74mqjhq7kcte4zml82pf7zc743qeref`, which delegated on Dec 5 and had an unbonding complete on Dec 4:

```
python cosmos/cosmos-report.py --address cosmos1ry07cxx74mqjhq7kcte4zml82pf7zc743qeref --start 2026-11-07T00:00:00Z --end 2026-12-07T00:00:00Z > out/cosmos_t2_staker.jsonl 2> out/cosmos_t2_staker.log
```

**T3: an unbonding completion.** A window of the single block where the unbonding completed. The run below used `cosmos1f445nsmkqynyyt5j5r0spw4r4y6eg9k8e7xnkk` at height 34172067:

```
python cosmos/cosmos-report.py --address cosmos1f445nsmkqynyyt5j5r0spw4r4y6eg9k8e7xnkk --start-height 34172067 --end-height 34172067 > out/cosmos_t3_unbonding.jsonl 2> out/cosmos_t3_unbonding.log
```

Checks:

```
grep -H -E "MISMATCH|warning|Traceback|error" out/cosmos_*.log
grep -H -E "\-> (OK|MISMATCH)|admin:|supply |paid for" out/cosmos_*.log
for f in out/cosmos_*.jsonl; do echo "== $f"; grep -o '"record": "[a-z_]*"' "$f" | sort | uniq -c; done
grep -o '"kind": "[a-z_]*"' out/cosmos_t2_staker.jsonl | sort | uniq -c
grep -o '"payer": "[a-z0-9]*"' out/cosmos_t2_staker.jsonl | sort | uniq -c
grep '"unbonding_completed"' out/cosmos_t3_unbonding.jsonl | grep -o '"amount_base_units": "[0-9]*"\|"counterparty_module": "[a-z_]*"\|"discovered_by": "[a-z_]*"'
```

The first `grep` prints nothing when every check passed.

| Test | Passes when |
|---|---|
| T1 | A `status` row with uatom's supply at both ends and a positive change (inflation) |
| T2 | ATOM `OK`; `delegate` rows, and `reward` rows unless the wallet sends its rewards to a withdraw address; a `fee` row with a non-zero fee for each transaction the wallet signed; no `transfer` rows with a null `action` |
| T3 | An `unbonding_completed` `transfer` row from `not_bonded_tokens_pool` with `discovered_by` `block_search`, and ATOM `OK` |

### Results

All runs on 2026-12-08. The endpoint served JSON-RPC and REST at one URL, with `tx_search` and `block_search` indexed.

| Test | Input | Result |
|---|---|---|
| T1 | uatom, 2026-11-30 to 2026-12-07 (heights 34110912 to 34210471) | Passed. Supply 544,779,452.267708 ATOM at height 34110911 and 546,024,359.151824 at height 34210471: a rise of 1,244,906.884116 ATOM from inflation. Rows: 1 `status` |
| T2 | `cosmos1ry07cxx74mqjhq7kcte4zml82pf7zc743qeref`, 2026-11-07 to 2026-12-07 (heights 33760385 to 34210471) | Passed after one fix. 60 transactions, 54 paid for by the wallet, and 9 blocks with coin events outside transactions. ATOM `OK` (a change of -40,000 uatom, all explained) and 4 IBC denoms `OK`. Rows: 28 `transfer` (4 `delegate`, 15 `transfer`, 9 `unbonding_completed`), 60 `fee`, 1 `status`. Every fee is 20,000 uatom; one splits into a 1,784 uatom base fee and an 18,216 uatom tip. The 6 fees not paid by the wallet are on transfers sent to it by `cosmos10497k06ws6zux3t7slx4303pfp8hqpdff4y2s3`. No `reward` rows: the wallet's withdraw address is `cosmos19xk7sqz6pmvrmurn52wmzk7sfyyqdap8nf6mqa`. The first run filed each fee as a `transfer` with a null `action` and showed 0 transactions paid for by the wallet, because the feemarket module does not name the fee in the `tx` event; the report now reads it as in Fees. A public Cosmos Hub REST node confirmed the 20,000 uatom fee with an empty payer and granter |
| T3 | `cosmos1f445nsmkqynyyt5j5r0spw4r4y6eg9k8e7xnkk`, height 34172067 | Passed. 0 transactions and 1 block with coin events outside transactions. One `unbonding_completed` row of 3,118,704 uatom from `not_bonded_tokens_pool`, `discovered_by` `block_search`. ATOM `OK`, and the wallet's 15 other denoms `OK` with no change |
