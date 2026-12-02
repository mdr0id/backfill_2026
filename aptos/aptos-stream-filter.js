/* Aptos block_with_transactions filter for the wallet report.
   Emits the same transfer and fee rows as aptos-report.py, one message per block. */
const WALLETS = [
  /* The wallets to report on, one address string per line, for example "0x1234...abcd", */
].map(norm);
const FA_EVENTS = {"0x1::fungible_asset::Deposit": "in", "0x1::fungible_asset::Withdraw": "out"};
const COIN_EVENTS = {"0x1::coin::CoinDeposit": "in", "0x1::coin::CoinWithdraw": "out"};

function norm(addr) {
  return "0x" + addr.toLowerCase().replace(/^0x/, "").padStart(64, "0");
}

function main(stream) {
  const blocks = Array.isArray(stream.data) ? stream.data : [stream.data];
  const rows = [];
  for (const block of blocks) {
    for (const tx of block.transactions || []) rows.push(...parseTx(tx));
  }
  return rows.length ? {block_height: Number(blocks[0].block_height), rows} : null;
}

function parseTx(tx) {
  /* FA events name a store, not an owner. The owner and asset come from the ObjectCore and
     FungibleStore writes in the same transaction (both live in the store's resource group). */
  const owners = {}, metas = {};
  for (const c of tx.changes || []) {
    if (c.type !== "write_resource" || !c.data) continue;
    if (c.data.type === "0x1::object::ObjectCore") owners[norm(c.address)] = norm(c.data.data.owner);
    if (c.data.type === "0x1::fungible_asset::FungibleStore") metas[norm(c.address)] = norm(c.data.data.metadata.inner);
  }
  const legs = [];
  for (const ev of tx.events || []) {
    if (FA_EVENTS[ev.type]) {
      const store = norm(ev.data.store);
      legs.push({direction: FA_EVENTS[ev.type], owner: owners[store] || null, asset: metas[store] || null, amount: ev.data.amount});
    } else if (COIN_EVENTS[ev.type]) {
      legs.push({direction: COIN_EVENTS[ev.type], owner: norm(ev.data.account), asset: ev.data.coin_type, amount: ev.data.amount});
    }
  }
  const isUser = tx.type === "user_transaction";
  const sender = tx.sender ? norm(tx.sender) : null;
  const sig = tx.signature || {};
  const payer = isUser ? norm(sig.type === "fee_payer_signature" ? sig.fee_payer_address : tx.sender) : null;
  const hits = WALLETS.filter(w => w === sender || w === payer || legs.some(l => l.owner === w));
  if (!hits.length) return [];
  const base = {
    chain: "aptos", tx_hash: tx.hash, version: Number(tx.version),
    timestamp_utc: new Date(Number(BigInt(tx.timestamp) / 1000n)).toISOString(), success: tx.success,
    function: (tx.payload || {}).function || null, sender,
    replay_protection: tx.replay_protection_nonce ? "nonce" : "sequence_number",
    discovered_by: "stream", source: "Quicknode Streams",
  };
  const rows = [];
  for (const wallet of hits) {
    for (const leg of legs) {
      if (leg.owner !== wallet) continue;
      const others = [...new Set(legs.filter(l => l.asset === leg.asset && l.direction !== leg.direction
        && l.owner && l.owner !== wallet).map(l => l.owner))].sort();
      rows.push({record: "transfer", wallet, ...base, direction: leg.direction, asset: leg.asset,
        amount_base_units: leg.amount, counterparty: others.length === 1 ? others[0] : (others.length ? others : null)});
    }
    if (isUser) rows.push(feeRow(tx, wallet, base, payer));
  }
  return rows;
}

function feeRow(tx, wallet, base, payer) {
  const stmt = ((tx.events || []).find(e => e.type === "0x1::transaction_fee::FeeStatement") || {}).data || {};
  const refund = BigInt(stmt.storage_fee_refund_octas || 0);
  const net = BigInt(tx.gas_used) * BigInt(tx.gas_unit_price) - refund;
  return {record: "fee", wallet, ...base, payer, fee_octas: net.toString(),
    fee_detail: {gas_used: tx.gas_used, gas_unit_price: tx.gas_unit_price, storage_fee_refund_octas: refund.toString(),
      execution_gas_units: stmt.execution_gas_units, io_gas_units: stmt.io_gas_units, storage_fee_octas: stmt.storage_fee_octas}};
}
