/* TRON "Block with Receipts + Native Block" filter for the wallet and token report.
   Emits the transfer, fee, admin, and supply rows tron/tron-report.py writes, in its forms (base58 addresses,
   transaction and block hashes without 0x), one message per block, so the two can be compared row for row. The
   receipts give the TRC-20 movements, mints, burns, and admin events. The native block gives each transaction's
   contract type and parameters: the sender, the TRX its own contract moves, stakes, and permission updates. It also
   tells TRC-10 transfers from TRX ones, which the EVM block does not: it shows a TRC-10 amount as the transaction's
   value. What the payload does not carry stays with tron-report.py: TRX moved by contracts (internal transfers), the
   TRX unstaking and withdrawals release, the fee, symbols and decimals of tokens not listed below, blacklist and
   pause flags read from state, and the status rows. Each transaction missing one of these gets an rpc_needed row
   naming what to fetch. Every block gets a message, rows or not, with its hash, parent hash, and payload counts, so
   Postgres can show that no block was skipped and that each block's payload was complete. */
const CHAIN = "tron";
const NATIVE = "TRX";
const WALLETS = new Set([
  /* The wallets to report on, as base58check TRON addresses, one string per line, for example "T...", */
]);
/* Tokens whose every mint, burn, and admin event to report (tron-report.py's --supply-tokens), by base58 address.
   symbol and decimals are what the contract's symbol() and decimals() return, which tron-report.py reads with
   eth_call; a wallet's movement of a token not listed gets a null symbol and amount. */
const TOKENS = {
  "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t": {symbol: "USDT", decimals: 6},
};

const SOURCE = "Quicknode Streams";
const TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef";
const ISSUE = "0xcb8241adb0c3fdb35b70c24ce35c5eb0c17af7431c99f827d44a445ca624176a";
const REDEEM = "0x702d5967f45f6513a38ffc42d6ba9bf230bd40e8f53b16363c7eb4fd2deb9a44";
const DESTROYED = "0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6";
/* Admin events: [event name, action]; see tron-report.py for each signature. */
const ADMIN_EVENTS = {
  "0x8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0": ["OwnershipTransferred", "ownership_transferred"],
  "0x62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258": ["Paused", "paused"],
  "0x5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa": ["Unpaused", "unpaused"],
  "0x6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625": ["Pause", "paused"],
  "0x7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33": ["Unpause", "unpaused"],
  "0xffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855": ["Blacklisted", "blacklisted"],
  "0x117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e": ["UnBlacklisted", "unblacklisted"],
  "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc": ["AddedBlackList", "blacklisted"],
  "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c": ["RemovedBlackList", "unblacklisted"],
  [DESTROYED]: ["DestroyedBlackFunds", "blacklisted_funds_destroyed"],
};
/* TRX movements by contract type, as tron-report.py names them. */
const KINDS = {TransferContract: "transfer", TriggerSmartContract: "contract_call",
  FreezeBalanceContract: "stake", FreezeBalanceV2Contract: "stake",
  UnfreezeBalanceContract: "unstake", UnfreezeBalanceV2Contract: "unstake",
  WithdrawExpireUnfreezeContract: "unstake_withdraw", WithdrawBalanceContract: "reward_withdraw",
  CancelAllUnfreezeV2Contract: "unstake_cancel"};
/* Contract types that move no TRX but the fee. TRC-10 transfers are here because tron-report.py lists none. Any
   type not here or in trxMove moves an amount the payload does not hold. */
const FEE_ONLY = new Set(["TransferAssetContract", "VoteWitnessContract", "AccountUpdateContract",
  "AccountPermissionUpdateContract", "AccountCreateContract", "DelegateResourceContract",
  "UnDelegateResourceContract", "SetAccountIdContract", "UpdateSettingContract", "UpdateEnergyLimitContract",
  "ClearABIContract"]);
const B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
const H0 = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
const K = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];
const NAMES = new Map();  /* hex address to base58, so each address is hashed once */
let ZERO = null;

function big(v) {
  return v && v !== "0x" ? BigInt(v) : 0n;
}

function num(v) {
  return Number(big(v));
}

function lower(a) {
  return (a || "").toLowerCase();
}

function bare(h) {
  return lower(h).replace(/^0x/, "");
}

function iso(ts) {
  /* Same form as tron-report.py's datetime.isoformat(). */
  return new Date(num(ts) * 1000).toISOString().replace(".000Z", "+00:00");
}

function scaled(amount, decimals) {
  /* Same form as tron-report.py's Decimal(amount).scaleb(-decimals): trailing zeros kept. */
  if (decimals === null || decimals === undefined) return null;
  if (!decimals) return amount.toString();
  const s = amount.toString().padStart(decimals + 1, "0");
  return s.slice(0, -decimals) + "." + s.slice(-decimals);
}

function logWords(data) {
  const words = [];
  for (let i = 2; i + 64 <= data.length; i += 64) words.push(BigInt("0x" + data.slice(i, i + 64)));
  return words;
}

function wordHex(w) {
  return w.toString(16).padStart(64, "0");
}

function shape(obj) {
  /* Each key of obj with its type, and the length of arrays. */
  const out = {};
  for (const [k, v] of Object.entries(obj || {})) {
    out[k] = Array.isArray(v) ? `array(${v.length})` : v === null ? "null" : typeof v;
  }
  return out;
}

/* ---------- base58check addresses, which need SHA-256 ---------- */

function rotr(x, n) {
  return (x >>> n) | (x << (32 - n));
}

function sha256(msg) {
  const p = new Uint8Array(((msg.length + 72) >> 6) << 6), bits = msg.length * 8;
  p.set(msg);
  p[msg.length] = 0x80;
  for (let i = 0; i < 4; i++) p[p.length - 1 - i] = bits >>> (8 * i);
  const h = H0.slice(), w = new Uint32Array(64);
  for (let off = 0; off < p.length; off += 64) {
    for (let i = 0; i < 16; i++) {
      const j = off + 4 * i;
      w[i] = (p[j] << 24) | (p[j + 1] << 16) | (p[j + 2] << 8) | p[j + 3];
    }
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i++) {
      const t1 = hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
      const t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
      hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    [a, b, c, d, e, f, g, hh].forEach((v, i) => { h[i] = (h[i] + v) >>> 0; });
  }
  const out = new Uint8Array(32);
  h.forEach((v, i) => { for (let k = 0; k < 4; k++) out[4 * i + k] = v >>> (24 - 8 * k); });
  return out;
}

function bytesOf(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(2 * i, 2), 16);
  return out;
}

function hexStr(bytes) {
  return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
}

function tronAddr(hex) {
  /* A hex address (0x, 41, or 32-byte topic form) as base58check, as tron-report.py writes it. */
  const h = lower(hex).slice(-40);
  let name = NAMES.get(h);
  if (!name) {
    const payload = bytesOf("41" + h), sum = hexStr(sha256(sha256(payload)).slice(0, 4));
    let n = BigInt("0x41" + h + sum);
    name = "";
    while (n > 0n) { name = B58[Number(n % 58n)] + name; n /= 58n; }
    NAMES.set(h, name);
  }
  return name;
}

function addr(hex) {
  return hex ? tronAddr(hex) : null;
}

function hexOf(address) {
  /* The 20-byte hex of a base58 TRON address, or null; tronAddr(hexOf(a)) === a checks its checksum. */
  let n = 0n;
  for (const c of address) {
    const d = B58.indexOf(c);
    if (d < 0) return null;
    n = n * 58n + BigInt(d);
  }
  const hex = n.toString(16);
  return hex.length === 50 && hex.startsWith("41") ? hex.slice(2, 42) : null;
}

function setup() {
  /* Each configured address must come back unchanged from its hex form. That checks its checksum, and with USDT
     listed, this runtime's SHA-256 against a known address. */
  ZERO = ZERO || tronAddr("0".repeat(40));
  for (const a of [...WALLETS, ...Object.keys(TOKENS)]) {
    const hex = hexOf(a);
    if (!hex || tronAddr(hex) !== a) {
      throw new Error(`${a} fails its base58check round trip: check the address, and if it is right, the SHA-256`);
    }
  }
}

/* ---------- rows ---------- */

function main(stream) {
  const items = Array.isArray(stream.data) ? stream.data : [stream.data];
  if (!items.length) return null;
  setup();
  const blocks = [], rows = [];
  for (const item of items) {
    const block = item.block, txs = block.transactions || [], receipts = item.receipts || [];
    const natives = (item.native_block || {}).transactions || [];
    const receiptOf = {}, nativeOf = {};
    for (const r of receipts) receiptOf[bare(r.transactionHash)] = r;
    for (const t of natives) nativeOf[lower(t.txID)] = t;
    const at = {number: num(block.number), hash: item.native_block ? lower(item.native_block.blockID) : bare(block.hash),
      timestamp_utc: iso(block.timestamp)};
    let missingReceipts = 0, missingNative = 0;
    for (const tx of txs) {
      const id = bare(tx.hash), receipt = receiptOf[id], native = nativeOf[id];
      if (!receipt) { missingReceipts++; continue; }
      if (!native) missingNative++;
      rows.push(...parseTx(id, tx, receipt, native, at));
    }
    const entry = {block_number: at.number, block_hash: at.hash, parent_hash: bare(block.parentHash),
      timestamp_utc: at.timestamp_utc, transactions: txs.length, receipts: receipts.length,
      native_transactions: natives.length, missing_receipts: missingReceipts, missing_native: missingNative};
    /* Where the native block did not arrive (the plain Block with Receipts dataset), record what the payload held. */
    if (missingNative) entry.payload_keys = shape(item);
    blocks.push(entry);
  }
  return {from_block_number: blocks[0].block_number, to_block_number: blocks[blocks.length - 1].block_number, blocks, rows};
}

function parseTx(id, tx, receipt, native, at) {
  const contract = native ? ((native.raw_data || {}).contract || [{}])[0] || {} : {};
  const type = contract.type || null, value = (contract.parameter || {}).value || {};
  const ret = native ? ((native.ret || [{}])[0] || {}).contractRet : undefined;
  const sender = tronAddr(value.owner_address || tx.from), to = addr(tx.to);
  const base = {chain: CHAIN, tx_hash: id, block_number: at.number, block_hash: at.hash,
    timestamp_utc: at.timestamp_utc, success: native ? ret === undefined || ret === "SUCCESS" : num(receipt.status) === 1,
    sender, contract_type: type, discovered_by: "stream", source: SOURCE};
  const rows = [], needs = new Set(), wallets = new Set();
  /* The TRX the transaction's own contract moved. Without the native block TRX cannot be told from TRC-10. */
  const move = native ? trxMove(type, value) : undefined;
  if (move && move[2] > 0n && base.success && move[0] !== move[1]) {
    const [from, dest, amount] = move;
    for (const [direction, wallet, counterparty] of [["out", from, dest], ["in", dest, from]]) {
      if (!WALLETS.has(wallet)) continue;
      wallets.add(wallet);
      rows.push({record: "transfer", wallet, ...base, direction, kind: KINDS[type], asset: "native",
        standard: "native", symbol: NATIVE, amount_base_units: amount.toString(), amount: scaled(amount, 6),
        counterparty, event: null, log_index: null});
    }
  }
  if (!native && (WALLETS.has(sender) || WALLETS.has(to))) needs.add("native_block");
  else if (native && move === undefined && base.success && WALLETS.has(sender)) needs.add("trx_amount");
  /* The fee is the TRX burnt for energy and bandwidth that staked resources did not cover, which the payload does
     not hold: the receipt's gasUsed is energy, not TRX. */
  if (WALLETS.has(sender)) {
    wallets.add(sender);
    needs.add("fee");
    rows.push({record: "fee", wallet: sender, ...base, payer: sender, fee_sun: null, fee: null, fee_symbol: NATIVE,
      fee_detail: null, receipt_gas_used: num(receipt.gasUsed), fee_limit: (native && native.raw_data.fee_limit) || null});
  }
  if (type === "AccountPermissionUpdateContract" && WALLETS.has(sender)) {
    rows.push({record: "admin", wallet: sender, ...base, contract: null, symbol: null, event: null,
      action: "permissions_updated", subject: sender, previous: null, owner_permission: visible(value.owner),
      active_permissions: visible(value.actives), tx_from: sender});
  }
  for (const log of receipt.logs || []) {
    if (log.removed) continue;
    const asset = tronAddr(log.address), token = TOKENS[asset];
    const logBase = {chain: CHAIN, tx_hash: id, block_number: at.number, block_hash: at.hash,
      timestamp_utc: at.timestamp_utc, log_index: num(log.logIndex), discovered_by: "stream", source: SOURCE};
    const [event, from, dest, amount] = tokenMove(log);
    if (event) {
      const kind = moveKind(from, dest);
      const moved = {asset, standard: "trc20", symbol: token ? token.symbol : null,
        amount_base_units: amount.toString(), amount: token ? scaled(amount, token.decimals) : null};
      for (const [direction, wallet, counterparty] of [["out", from, dest], ["in", dest, from]]) {
        if (!WALLETS.has(wallet)) continue;
        wallets.add(wallet);
        if (!token) needs.add("token_info");
        rows.push({record: "transfer", wallet, ...logBase, direction, kind, ...moved, counterparty, event});
      }
      if (token && kind !== "transfer") {
        rows.push({record: "supply", ...logBase, kind, ...moved, account: kind === "mint" ? dest : from, event});
      }
    }
    /* Admin events of the listed tokens, and events about a wallet from any contract. Pauses of other tokens a
       wallet moved are left to tron-report.py, since which tokens those are is only known over the window. */
    const a = adminEvent(log);
    const wallet = a && ([a.subject, a.previous].find(x => WALLETS.has(x)) || null);
    if (a && (token || wallet)) {
      rows.push({record: "admin", wallet, ...logBase, contract: asset, symbol: token ? token.symbol : null,
        event: a.event, action: a.action, subject: a.subject, previous: a.previous, tx_from: sender});
    }
  }
  if (needs.size) {
    rows.push({record: "rpc_needed", wallets: [...wallets].sort(), chain: CHAIN, tx_hash: id, block_number: at.number,
      block_hash: at.hash, contract_type: type, needs: [...needs].sort(), source: SOURCE});
  }
  return rows;
}

function trxMove(type, v) {
  /* [from, to, sun] the transaction's own contract moved; null where it moves no TRX but the fee; undefined where
     the amount is not in the payload (unstaking, withdrawals, reward claims, and any type not listed). */
  if (type === "TransferContract") return [addr(v.owner_address), addr(v.to_address), BigInt(v.amount || 0)];
  if (type === "TriggerSmartContract") return [addr(v.owner_address), addr(v.contract_address), BigInt(v.call_value || 0)];
  if (type === "FreezeBalanceV2Contract" || type === "FreezeBalanceContract") {
    return [addr(v.owner_address), null, BigInt(v.frozen_balance || 0)];
  }
  return FEE_ONLY.has(type) ? null : undefined;
}

function tokenMove(log) {
  /* tron-report.py's token_moves: [event, from, to, amount] for a TRC-20 movement log, or []. USDT Issue and Redeem
     name no holder, so that side is null. */
  const t = (log.topics || []).map(lower), w = logWords(log.data || "0x");
  if (!t.length) return [];
  if (t[0] === TRANSFER && t.length === 3 && w.length) return ["Transfer", tronAddr(t[1]), tronAddr(t[2]), w[0]];
  if ((t[0] === ISSUE || t[0] === REDEEM) && t.length === 1 && w.length) {
    return t[0] === ISSUE ? ["Issue", ZERO, null, w[0]] : ["Redeem", null, ZERO, w[0]];
  }
  /* TRON USDT indexes the blacklisted holder, so the data holds only the amount; Ethereum USDT puts both in the data. */
  if (t[0] === DESTROYED && t.length === 2 && w.length) return ["DestroyedBlackFunds", tronAddr(t[1]), ZERO, w[0]];
  if (t[0] === DESTROYED && t.length === 1 && w.length >= 2) {
    return ["DestroyedBlackFunds", tronAddr(wordHex(w[0])), ZERO, w[1]];
  }
  return [];
}

function moveKind(from, to) {
  return to === ZERO ? "burn" : from === ZERO ? "mint" : "transfer";
}

function adminEvent(log) {
  /* subject is the address the action applies to, or the new owner; previous is the old owner. Either can sit in the
     topics or the data, depending on whether the contract indexed it. */
  const t = (log.topics || []).map(lower);
  const known = t.length ? ADMIN_EVENTS[t[0]] : null;
  if (!known) return null;
  const [event, action] = known;
  const addrs = [...t.slice(1).map(tronAddr), ...logWords(log.data || "0x").map(w => tronAddr(wordHex(w)))];
  if (action === "paused" || action === "unpaused") return {event, action, subject: null, previous: null};
  if (action === "ownership_transferred") return {event, action, subject: addrs[1] || null, previous: addrs[0] || null};
  return {event, action, subject: addrs[0] || null, previous: null};
}

function visible(permission) {
  /* A permission from the native block with its key addresses in base58, as tron-report.py reads it with visible=true. */
  if (Array.isArray(permission)) return permission.map(visible);
  if (!permission || !permission.keys) return permission || null;
  return {...permission, keys: permission.keys.map(k => ({...k, address: addr(k.address)}))};
}
