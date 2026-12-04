/* Aptos "Block with Transactions" filter for the wallet and asset report.
   Emits the same transfer, fee, and supply rows as aptos-report.py, so the two can be compared row for row
   in Postgres, and state rows: the writes in a transaction that can carry an admin change, such as an
   object's new owner, a wallet's store freeze flag, an issuer resource holding a role, a pause, or a freeze
   list (with the listed wallets it names), or a table item naming a wallet. Turning a write into an admin row
   needs the value before it, which a filter does not have, so admin and status rows stay with
   aptos-report.py; compare-aptos.py checks that each admin row it finds has a state write in the same
   transaction.
   Every delivery gets a message, rows or not, with each block's height, hash, version range, and
   transaction count, so Postgres can show that no block and no transaction was skipped. */
const CHAIN = "aptos";
const SOURCE = "Quicknode Streams";
/* The wallets to report on, one address string per line. These are the public test wallets from the
   README; replace them with the wallets to report on. */
const WALLETS = new Set([
  "0x4863b09914a2dd14580336ebd6d355e2dacfd38ab83f19cc52efcfce36c689ce",  /* frozen by Tether (USDt) */
  "0xd7b5cb2f635477f81a12a471c7feb4e169ba01184fbba27ccc7e0c5b9bc989b8",  /* submitted Tether's freeze */
  "0xac192bddf63854e9575d0383386bcbaac18f3dc0604d20b1779444d9c92bed98",  /* frozen by USD1 */
  "0x15f94a93b75f52b57fdff907d5998e0098a565ebfbe156046b3089ee4e62aeec",  /* USD1's freezer */
].map(norm));
/* Fungible assets whose mints and burns to report and whose controls to watch, by metadata address.
   control lists the addresses where an asset's controls live: its package, the objects on its owner chain,
   and the addresses holding its role resources. compare-aptos.py --print-config prints this list from an
   aptos-report.py run's status rows. */
const ASSETS = normAssets({
  "0x357b0b74bc833e95a115ad22604854d6b0fca151cecd94111770e5d6ffc9dc2b": {symbol: "USDt", decimals: 6,
    control: ["0xf73e887a8754f540ee6e1a93bdc6dde2af69fc7ca5de32013e89dd44244473cb"]},
  "0xbae207659db88bea0cbead6da0ed00aac12edcdda169e591cd41c94180b46f3b": {symbol: "USDC", decimals: 6,
    control: ["0xe5c5befe31ce06bc1f2fd31210988aac08af6d821b039935557a6f14c03471be"]},
  "0x05fabd1b12e39967a3c24e91b7b8f67719a6dacee74f3c8b9fb7d93e855437d2": {symbol: "USD1", decimals: 6,
    control: ["0x6febdb5695dab42c3edf6baaebf7b49b4ae32fbb1411a5c33917f442ebe77daa",
              "0x48594932b6f62752ab34723809485954eba3e20e5f079fac0523a7380c7562ed"]},
});

const APT = norm("0xa");
const FA_EVENTS = {"0x1::fungible_asset::Deposit": "in", "0x1::fungible_asset::Withdraw": "out"};
const COIN_EVENTS = {"0x1::coin::CoinDeposit": "in", "0x1::coin::CoinWithdraw": "out"};
const OBJECT_CORE = "0x1::object::ObjectCore";
const STORE = "0x1::fungible_asset::FungibleStore";
const SUPPLY_TYPES = new Set(["0x1::fungible_asset::ConcurrentSupply", "0x1::fungible_asset::Supply"]);
const COIN_INFO = "0x1::coin::CoinInfo<";
const PACKAGES = "0x1::code::PackageRegistry";
/* Resources at a control address that change with ordinary use and hold no control. */
const ROUTINE = new Set([STORE, ...SUPPLY_TYPES, "0x1::account::Account", "0x1::fungible_asset::Metadata",
  "0x1::fungible_asset::ConcurrentFungibleBalance", "0x1::primary_fungible_store::DeriveRefPod"]);
/* Resource fields that can hold a control: a role, a pause, or a freeze or block list. */
const CONTROL_FIELD = /owner|admin|manager|paus|minter|burner|freez|frozen|block|black|deny|updater|operator|govern|guardian|master|issuer|agent|exchange|whitelist|delegate/;

function norm(addr) {
  return "0x" + addr.toLowerCase().replace(/^0x/, "").padStart(64, "0");
}

function normAssets(assets) {
  const out = {};
  for (const [addr, a] of Object.entries(assets)) out[norm(addr)] = {...a, control: (a.control || []).map(norm)};
  return out;
}

/* Which asset each watched address belongs to: the metadata address itself and its control addresses. */
const CONTROL_OF = {};
for (const [asset, a] of Object.entries(ASSETS)) {
  CONTROL_OF[asset] = asset;
  for (const c of a.control) CONTROL_OF[c] = asset;
}

function iso(micros) {
  /* Same form as aptos-report.py: whole seconds, +00:00. */
  return new Date(Number(BigInt(micros) / 1000000n) * 1000).toISOString().replace(".000Z", "+00:00");
}

function scaled(amount, decimals) {
  /* Same form as aptos-report.py's Decimal(amount).scaleb(-decimals): trailing zeros kept. */
  if (decimals === null || decimals === undefined) return null;
  const s = BigInt(amount).toString();
  if (!decimals) return s;
  const p = s.padStart(decimals + 1, "0");
  return p.slice(0, -decimals) + "." + p.slice(-decimals);
}

function assetInfo(asset) {
  if (asset === APT) return {symbol: "APT", decimals: 8};
  const a = ASSETS[asset];
  return a ? {symbol: a.symbol, decimals: a.decimals} : {symbol: null, decimals: null};
}

function main(stream) {
  const items = Array.isArray(stream.data) ? stream.data : [stream.data];
  if (!items.length) return null;
  const blocks = [], rows = [];
  for (const block of items) {
    const txs = block.transactions || [];
    for (const tx of txs) rows.push(...parseTx(tx));
    blocks.push({block_height: Number(block.block_height), block_hash: block.block_hash,
      timestamp_utc: iso(block.block_timestamp), first_version: Number(block.first_version),
      last_version: Number(block.last_version), transactions: txs.length,
      user_transactions: txs.filter(t => t.type === "user_transaction").length});
  }
  return {from_block_height: blocks[0].block_height, to_block_height: blocks[blocks.length - 1].block_height,
    blocks, rows};
}

function txBase(tx) {
  /* A multisig transaction is submitted by one of the owners (sender) and executes, as the multisig
     account, the function it wraps. */
  const p = tx.payload || {}, inner = p.transaction_payload || {};
  return {chain: CHAIN, tx_hash: tx.hash, version: Number(tx.version), timestamp_utc: iso(tx.timestamp),
    success: tx.success, function: p.function || inner.function || null, payload_type: p.type || null,
    sender: tx.sender ? norm(tx.sender) : null, multisig_address: p.multisig_address ? norm(p.multisig_address) : null,
    replay_protection: tx.replay_protection_nonce ? "nonce" : "sequence_number", discovered_by: "stream", source: SOURCE};
}

function parseTx(tx) {
  /* FA events name a store, not an owner. The owner and asset come from the ObjectCore and
     FungibleStore writes in the same transaction (both live in the store's resource group). */
  const owners = {}, metas = {}, frozen = {}, supplies = {}, supplied = new Set();
  for (const c of tx.changes || []) {
    if (c.type !== "write_resource" || !c.data) continue;
    const addr = norm(c.address), type = c.data.type, d = c.data.data || {};
    if (type === OBJECT_CORE) owners[addr] = norm(d.owner);
    else if (type === STORE) { metas[addr] = norm(d.metadata.inner); frozen[addr] = d.frozen; }
    else if (SUPPLY_TYPES.has(type)) { supplies[addr] = supplyValue(d); supplied.add(addr); }
    else if (type.startsWith(COIN_INFO) && type.endsWith(">")) supplied.add(type.slice(COIN_INFO.length, -1));
  }
  const legs = [];
  (tx.events || []).forEach((ev, index) => {
    if (FA_EVENTS[ev.type]) {
      const store = norm(ev.data.store);
      legs.push({direction: FA_EVENTS[ev.type], owner: owners[store] || null, asset: metas[store] || null,
        amount: BigInt(ev.data.amount), index});
    } else if (COIN_EVENTS[ev.type]) {
      legs.push({direction: COIN_EVENTS[ev.type], owner: norm(ev.data.account), asset: ev.data.coin_type,
        amount: BigInt(ev.data.amount), index});
    }
  });
  const base = txBase(tx);
  return [...walletRows(tx, base, legs, supplied), ...supplyRows(base, legs, supplies),
    ...stateRows(tx, base, owners, metas, frozen)];
}

function walletRows(tx, base, legs, supplied) {
  const isUser = tx.type === "user_transaction";
  const sig = tx.signature || {};
  const payer = isUser ? norm(sig.type === "fee_payer_signature" ? sig.fee_payer_address : tx.sender) : null;
  const hits = [...WALLETS].filter(w => w === base.sender || w === payer || legs.some(l => l.owner === w));
  const rows = [];
  for (const wallet of hits) {
    for (const leg of legs) {
      if (leg.owner !== wallet) continue;
      const others = [...new Set(legs.filter(l => l.asset === leg.asset && l.direction !== leg.direction
        && l.owner && l.owner !== wallet).map(l => l.owner))].sort();
      const info = assetInfo(leg.asset);
      rows.push({record: "transfer", wallet, ...base, direction: leg.direction,
        kind: legKind(legs, leg, supplied), asset: leg.asset, symbol: info.symbol,
        amount_base_units: leg.amount.toString(), amount: scaled(leg.amount, info.decimals),
        counterparty: others.length === 1 ? others[0] : (others.length ? others : null), event_index: leg.index});
    }
    if (isUser) rows.push(feeRow(tx, wallet, base, payer));
  }
  return rows;
}

function legKind(legs, leg, supplied) {
  /* mint or burn where the transaction wrote the asset's supply and no leg of the asset runs the other way. */
  if (!supplied.has(leg.asset)) return "transfer";
  if (legs.some(l => l.asset === leg.asset && l.direction !== leg.direction)) return "transfer";
  return leg.direction === "in" ? "mint" : "burn";
}

function feeRow(tx, wallet, base, payer) {
  const stmt = ((tx.events || []).find(e => e.type === "0x1::transaction_fee::FeeStatement") || {}).data || {};
  const refund = BigInt(stmt.storage_fee_refund_octas || 0);
  const net = BigInt(tx.gas_used) * BigInt(tx.gas_unit_price) - refund;
  const detail = {gas_used: tx.gas_used, gas_unit_price: tx.gas_unit_price, storage_fee_refund_octas: refund.toString()};
  for (const k of ["execution_gas_units", "io_gas_units", "storage_fee_octas"]) if (k in stmt) detail[k] = stmt[k];
  return {record: "fee", wallet, ...base, payer, fee_octas: net.toString(), fee_apt: scaled(net, 8), fee_detail: detail};
}

function supplyValue(d) {
  /* ConcurrentSupply holds an aggregator, {current: {value, max_value}}; Supply holds {current, maximum}. */
  const current = d.current;
  return current && typeof current === "object" ? String(current.value) : String(current);
}

function supplyRows(base, legs, supplies) {
  /* One row per listed asset whose supply the transaction wrote. The amount is the asset's deposits less its
     withdrawals in the transaction: a mint deposits without a withdrawal, a burn withdraws without a deposit. */
  const rows = [];
  for (const [asset, after] of Object.entries(supplies)) {
    if (!ASSETS[asset]) continue;
    let net = 0n;
    for (const l of legs) if (l.asset === asset) net += l.direction === "in" ? l.amount : -l.amount;
    if (net === 0n) continue;
    const direction = net > 0n ? "in" : "out", amount = net > 0n ? net : -net;
    const accounts = [...new Set(legs.filter(l => l.asset === asset && l.direction === direction && l.owner)
      .map(l => l.owner))].sort();
    rows.push({record: "supply", ...base, asset, symbol: ASSETS[asset].symbol, kind: net > 0n ? "mint" : "burn",
      amount_base_units: amount.toString(), amount: scaled(amount, ASSETS[asset].decimals), supply_after: after,
      accounts});
  }
  return rows;
}

function controlFields(data) {
  /* The fields of a resource that can hold a control, each cut to 300 characters. */
  const out = {};
  for (const [k, v] of Object.entries(data || {})) {
    if (!CONTROL_FIELD.test(k)) continue;
    const s = typeof v === "string" ? v : JSON.stringify(v);
    out[k] = s.length > 300 ? s.slice(0, 300) + "..." : v;
  }
  return out;
}

function walletsIn(data) {
  /* The listed wallets whose address appears anywhere in a resource's data, read before controlFields cuts
     it. A freeze or block list held inline, such as USD1's BPlusTreeMap in TokenState, then names the wallet
     it added; the write after an unfreeze no longer holds it. The address is matched in full and, for one
     with leading zeros, in the short form the API can return. */
  const s = JSON.stringify(data || {}).toLowerCase();
  return [...WALLETS].filter(w => s.includes(w.slice(2)) || s.includes(`"0x${w.slice(2).replace(/^0+/, "")}"`)).sort();
}

function stateRows(tx, base, owners, metas, frozen) {
  const rows = [];
  for (const c of tx.changes || []) {
    if (c.type === "write_resource" && c.data) {
      const addr = norm(c.address), type = c.data.type, asset = CONTROL_OF[addr] || null;
      if (type === STORE) {
        /* A wallet's store: its freeze flag, written with every deposit and withdrawal as well as a freeze. */
        const owner = owners[addr];
        if (owner && WALLETS.has(owner)) {
          rows.push({record: "state", ...base, state: "store_frozen", wallet: owner, asset: metas[addr],
            address: addr, frozen: frozen[addr]});
        }
        continue;
      }
      if (!asset) continue;
      if (type === OBJECT_CORE) {
        rows.push({record: "state", ...base, state: "object_owner", asset, address: addr, owner: owners[addr]});
      } else if (type === PACKAGES) {
        /* A package upgrade, or a new package published at the address. */
        const packages = (c.data.data.packages || []).map(p => `${p.name}@${p.upgrade_number}`);
        rows.push({record: "state", ...base, state: "package", asset, address: addr, packages});
      } else if (!ROUTINE.has(type)) {
        const fields = controlFields(c.data.data), wallets = walletsIn(c.data.data);
        if (Object.keys(fields).length || wallets.length) {
          rows.push({record: "state", ...base, state: "resource", asset, address: addr, type, fields, wallets});
        }
      }
    } else if (c.type === "write_table_item" || c.type === "delete_table_item") {
      /* Table items arrive as raw BCS. A freeze or block list keyed by address holds the wallet's 32 bytes in
         its key, or in its value where a SmartTable buckets its entries. */
      const key = (c.key || "").toLowerCase(), value = (c.value || "").toLowerCase();
      for (const wallet of WALLETS) {
        const bare = wallet.slice(2);
        if (key.includes(bare) || value.includes(bare)) {
          rows.push({record: "state", ...base, state: "table_item", wallet, handle: c.handle, key: c.key,
            deleted: c.type === "delete_table_item"});
        }
      }
    }
  }
  return rows;
}
