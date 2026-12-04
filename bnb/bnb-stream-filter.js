/* BNB Smart Chain "Block with Receipts + debug_trace" filter for the wallet and token report.
   Emits the same transfer, fee, supply, admin, and staking rows as bnb-report.py, one message per delivery, so
   the two can be compared row for row in Postgres, and call rows: the calls into the listed tokens that are not
   routine transfers, approvals, or reads, and any call whose only argument is a listed wallet, such as
   freeze(wallet). A freeze, blacklisting, pause, or owner change made through a function that logs no event shows
   up there, which is how compare-bnb.py checks the changes bnb-report.py and bnb-admin-state.py find from state.
   What needs state reads stays with bnb-report.py: status and stake_status rows, balance_verified,
   symbol_flags, the StakeCredit contract on staking rows (credit_contract is null), and sent_to_zero for
   tokens outside TOKENS.
   Every block gets an entry, rows or not, with its hash, parent hash, and payload counts, so Postgres can
   show that no block was skipped and that each block's payload was complete. */
const CHAIN = "bsc";
const NATIVE = "BNB";
const SOURCE = "Quicknode Streams";
const ZERO = "0x" + "0".repeat(40);
/* The wallets to report on, lowercase, one address string per line. These are the public test wallets from the
   README; replace them with the wallets to report on. */
const WALLETS = new Set([
  "0x41831c533cbd2cc63e6c3b7866faa5a18721c9ba",  /* EIP-7702 wallet; claimed unbonded BNB (stream test S1) */
  "0x5227f603c1ee34ce3c06efe6477003bdfccb2f8c",  /* frozen by USD1 and FDUSD (stream test S2) */
]);
/* Tokens whose every mint, burn, admin event, and non-routine call to report. symbol must match the contract's
   symbol(). zeroIsHolder: the token credits the zero address on a Transfer to it instead of burning, so those
   Transfers are sent_to_zero (bnb-report.py judges this from the zero address's balance). wrapped: Deposit
   and Withdrawal mint and burn it. */
const TOKENS = {
  "0x55d398326f99059ff775485246999027b3197955": {symbol: "USDT", decimals: 18},   /* Binance-Peg BSC-USD */
  "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d": {symbol: "USDC", decimals: 18},   /* Binance-Peg USDC */
  "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c": {symbol: "WBNB", decimals: 18, zeroIsHolder: true, wrapped: true},
  "0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d": {symbol: "USD1", decimals: 18},
  "0xc5f0f7b66764f6ec8c8dff7ba683102295e16409": {symbol: "FDUSD", decimals: 18},
};

const TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef";
const TRANSFER_SINGLE = "0xc3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62";
const TRANSFER_BATCH = "0x4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb";
const DEPOSIT = "0xe1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c";
const WITHDRAWAL = "0x7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65";
const EVENTS = {[TRANSFER]: "Transfer", [TRANSFER_SINGLE]: "TransferSingle", [TRANSFER_BATCH]: "TransferBatch",
  [DEPOSIT]: "Deposit", [WITHDRAWAL]: "Withdrawal"};
/* Admin events: [event name, action]; see bnb-report.py for each signature. */
const ADMIN_EVENTS = {
  "0x8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0": ["OwnershipTransferred", "ownership_transferred"],
  "0x7e644d79422f17c01e4894b5f4f588d331ebfa28653d42ae832dc59e38c9798f": ["AdminChanged", "proxy_admin_changed"],
  "0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b": ["Upgraded", "implementation_upgraded"],
  "0x62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258": ["Paused", "paused"],
  "0x5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa": ["Unpaused", "unpaused"],
  "0x6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625": ["Pause", "paused"],
  "0x7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33": ["Unpause", "unpaused"],
  "0xffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855": ["Blacklisted", "blacklisted"],
  "0x117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e": ["UnBlacklisted", "unblacklisted"],
  "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc": ["AddedBlackList", "blacklisted"],
  "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c": ["RemovedBlackList", "unblacklisted"],
  "0x90811a8edd3b3c17eeaefffc17f639cc69145d41a359c9843994dc2538203690": ["AddressFrozen", "frozen"],
  "0xc3776b472ebf54114339eec9e4dc924e7ce307a97f5c1ee72b6d474e6e5e8b7c": ["AddressUnfrozen", "unfrozen"],
  "0x1aa660498c83ea285bc55e4cfc00afcaa7120798db87b74f3c0d7c6e001bc392": ["FreezeAddress", "frozen"],
  "0x150465b020dfc06a59269da94ed66db9b65a516cf4fdd5f583b0f12752339bbe": ["UnfreezeAddress", "unfrozen"],
  "0xfc5960f1c5a5d2b60f031bf534af053b1bf7d9881989afaeb8b1d164db23aede": ["FrozenAddressWiped", "frozen_funds_wiped"],
  "0x7fd26be6fc92aff63f1f4409b2b2ddeb272a888031d7f55ec830485ec6194186": ["BlackListed", "blacklisted"],      /* StakeHub */
  "0xe0db3499b7fdc3da4cddff5f45d694549c19835e7f719fb5606d3ad1a5de4011": ["UnBlackListed", "unblacklisted"],  /* StakeHub */
};
/* The admin actions bnb-report.py reports about a wallet from any contract: holder events naming it, and
   ownership moving to or from it. */
const WALLET_ACTIONS = new Set(["blacklisted", "unblacklisted", "frozen", "unfrozen", "frozen_funds_wiped",
  "ownership_transferred"]);
/* StakeHub staking events: [event name, action]. The delegator is topic 2, or topic 3 for Redelegated. */
const STAKE_HUB = "0x0000000000000000000000000000000000002002";
const REDELEGATED = "0xfdac6e81913996d95abcc289e90f2d8bd235487ce6fe6f821e7d21002a1915b4";
const CLAIMED = "0xf7a40077ff7a04c7e61f6f26fb13774259ddf1b6bce9ecf26a8276cdd3992683";
const STAKING_EVENTS = {
  "0x24d7bda8602b916d64417f0dbfe2e2e88ec9b1157bd9f596dfdb91ba26624e04": ["Delegated", "delegate"],
  "0x3aace7340547de7b9156593a7652dc07ee900cea3fd8f82cb6c9d38b40829802": ["Undelegated", "undelegate"],
  [REDELEGATED]: ["Redelegated", "redelegate"],
  [CLAIMED]: ["Claimed", "claim"],
};
/* Calls that cannot change admin state, left out of the call rows:
   - moves and approvals: transfer, transferFrom, approve, increaseAllowance, decreaseAllowance, permit,
     transferWithAuthorization, receiveWithAuthorization, and WBNB deposit and withdraw
   - reads made with CALL rather than STATICCALL, as routers and older contracts do: balanceOf, allowance,
     decimals, symbol, name, totalSupply, nonces, owner, paused, isBlacklisted, isBlackListed, and isFrozen.
     balanceOf(wallet) would otherwise make a call row for every balance check of a listed wallet. frozen(address)
     is not listed, since its selector needs keccak; a read of it shows as a call row with watched true */
const ROUTINE = new Set(["0xa9059cbb", "0x23b872dd", "0x095ea7b3", "0x39509351", "0xa457c2d7", "0xd505accf",
  "0xe3ee160e", "0xef55bec6", "0xd0e30db0", "0x2e1a7d4d",
  "0x70a08231", "0xdd62ed3e", "0x313ce567", "0x95d89b41", "0x06fdde03", "0x18160ddd", "0x7ecebe00", "0x8da5cb5b",
  "0x5c975abb", "0xfe575a87", "0xe47d6060", "0xe5839836"]);
const CALL_TYPES = new Set(["CALL", "CREATE", "CREATE2", "SELFDESTRUCT"]);
const MAX_INPUT = 2000;  /* characters of call input kept on a call row */

function big(v) {
  return v && v !== "0x" ? BigInt(v) : 0n;
}

function num(v) {
  return Number(big(v));
}

function lower(a) {
  return (a || "").toLowerCase();
}

function iso(ts) {
  /* Same form as bnb-report.py's datetime.isoformat(). */
  return new Date(num(ts) * 1000).toISOString().replace(".000Z", "+00:00");
}

function scaled(amount, decimals) {
  /* Same form as bnb-report.py's Decimal(amount).scaleb(-decimals): trailing zeros kept. */
  if (decimals === null || decimals === undefined) return null;
  if (!decimals) return amount.toString();
  const s = amount.toString().padStart(decimals + 1, "0");
  return s.slice(0, -decimals) + "." + s.slice(-decimals);
}

function topicAddr(t) {
  return "0x" + t.slice(-40).toLowerCase();
}

function wordAddr(w) {
  return "0x" + w.toString(16).padStart(64, "0").slice(-40);
}

function logWords(data) {
  const words = [];
  for (let i = 2; i + 64 <= data.length; i += 64) words.push(BigInt("0x" + data.slice(i, i + 64)));
  return words;
}

function shape(obj) {
  /* Each key of obj with its type, and the length of arrays. */
  const out = {};
  for (const [k, v] of Object.entries(obj || {})) {
    out[k] = Array.isArray(v) ? `array(${v.length})` : v === null ? "null" : typeof v;
  }
  return out;
}

function main(stream) {
  const items = Array.isArray(stream.data) ? stream.data : [stream.data];
  if (!items.length) return null;
  const blocks = [], rows = [];
  for (const item of items) {
    /* The payload holds the debug_traceBlock results under "trace"; "traces" is accepted too. */
    const block = item.block, txs = block.transactions || [], receipts = item.receipts || [];
    const traces = item.trace || item.traces || [];
    const receiptOf = {}, frameOf = {};
    for (const r of receipts) receiptOf[r.transactionHash] = r;
    traces.forEach((t, i) => {
      const hash = t.txHash || (txs[i] || {}).hash;
      if (t.result) frameOf[hash] = t.result;
    });
    let untraced = 0, missingReceipts = 0;
    for (const tx of txs) {
      if (!receiptOf[tx.hash]) { missingReceipts++; continue; }
      if (!frameOf[tx.hash]) untraced++;
      rows.push(...parseTx(tx, receiptOf[tx.hash], frameOf[tx.hash], block));
    }
    const entry = {block_number: num(block.number), block_hash: block.hash, parent_hash: block.parentHash,
      timestamp_utc: iso(block.timestamp), transactions: txs.length, receipts: receipts.length,
      traces: traces.length, untraced, missing_receipts: missingReceipts};
    /* Where traces did not arrive, record what the payload held instead, so the cause shows in the table. */
    if (untraced) {
      entry.payload_keys = shape(item);
      if (traces.length) entry.trace_sample = JSON.stringify(traces[0]).slice(0, 800);
    }
    blocks.push(entry);
  }
  return {from_block_number: blocks[0].block_number, to_block_number: blocks[blocks.length - 1].block_number, blocks, rows};
}

function parseTx(tx, receipt, frame, block) {
  const input = tx.input || "0x";
  const base = {chain: CHAIN, tx_hash: tx.hash, block_number: num(block.number), block_hash: block.hash,
    timestamp_utc: iso(block.timestamp), success: num(receipt.status) === 1, sender: lower(tx.from),
    to: tx.to ? lower(tx.to) : null, method_id: input.length >= 10 ? input.slice(0, 10) : null,
    discovered_by: "stream", source: SOURCE};
  /* Without a trace only the transaction's own value is seen; bnb-report.py falls back the same way. */
  const transfers = (frame ? callLegs(frame, [], []) : topLegs(tx, receipt)).map(leg => ({
    record: "transfer", wallet: leg.wallet, ...base, direction: leg.direction, kind: "transfer", asset: "native",
    standard: "native", symbol: NATIVE, token_id: null, amount_base_units: leg.value.toString(),
    amount: scaled(leg.value, 18), counterparty: leg.counterparty, via: leg.via, event: null, log_index: null,
    trace_address: leg.path, spam_suspect: false}));
  const supply = [], admin = [], staking = [], emitters = new Set();
  for (const log of receipt.logs || []) {
    if (log.removed) continue;
    const asset = lower(log.address), token = TOKENS[asset], logIndex = num(log.logIndex);
    if (WALLETS.has(asset)) emitters.add(asset);
    const [event, moves] = logMoves(log, asset);
    for (const m of moves) {
      let kind = moveKind(m.from, m.to);
      if (kind === "burn" && event === "Transfer" && m.from !== ZERO && token && token.zeroIsHolder) kind = "sent_to_zero";
      const decimals = m.standard === "erc20" ? (token ? token.decimals : null) : 0;
      const moved = {asset, standard: m.standard, symbol: token ? token.symbol : null,
        token_id: m.tokenId === null ? null : m.tokenId.toString(), amount_base_units: m.amount.toString(),
        amount: scaled(m.amount, decimals)};
      /* spam_suspect: the token contract names itself as the sender, as fake airdrops do when they emit
         Transfer events without moving balances. A token paying out of its own balance sets it too, so the
         row is flagged, not dropped; bnb-report.py's balance_verified is what confirms it. */
      const spamSuspect = m.from === asset;
      if (WALLETS.has(m.to)) {
        transfers.push({record: "transfer", wallet: m.to, ...base, direction: "in", kind: kind || "transfer", ...moved,
          counterparty: m.from, via: "log", event, log_index: logIndex, trace_address: null, spam_suspect: spamSuspect});
      }
      if (WALLETS.has(m.from)) {
        transfers.push({record: "transfer", wallet: m.from, ...base, direction: "out", kind: kind || "transfer", ...moved,
          counterparty: m.to, via: "log", event, log_index: logIndex, trace_address: null, spam_suspect: false});
      }
      if (token && kind) {
        supply.push({record: "supply", chain: CHAIN, tx_hash: tx.hash, block_number: base.block_number,
          block_hash: block.hash, log_index: logIndex, timestamp_utc: base.timestamp_utc, kind, ...moved,
          account: kind === "mint" ? m.to : m.from, event, source: SOURCE});
      }
    }
    /* Admin events of the listed tokens, and holder and ownership events about a wallet from any contract.
       Pauses of other tokens a wallet moved are left to bnb-report.py, since which tokens those are is only
       known over the whole window. */
    const a = adminEvent(log);
    const wallet = a && WALLET_ACTIONS.has(a.action) ? ([a.subject, a.previous].find(x => WALLETS.has(x)) || null) : null;
    if (a && (token || wallet)) {
      admin.push({record: "admin", wallet, chain: CHAIN, tx_hash: tx.hash, block_number: base.block_number,
        block_hash: block.hash, log_index: logIndex, timestamp_utc: base.timestamp_utc, contract: asset,
        symbol: token ? token.symbol : null, event: a.event, action: a.action, subject: a.subject,
        previous: a.previous, tx_from: base.sender, source: SOURCE});
    }
    const s = asset === STAKE_HUB ? stakingRow(log, tx, block, base) : null;
    if (s) staking.push(s);
  }
  /* A fee row for each wallet that sent the transaction, moved something in it, or emitted an event in it
     (a contract or EIP-7702 wallet, whose code runs in calls others make). */
  const payers = new Set([...transfers.map(r => r.wallet), ...emitters]);
  if (WALLETS.has(base.sender)) payers.add(base.sender);
  const fees = [...payers].map(wallet => feeRow(tx, receipt, block, base, wallet));
  const calls = frame ? callRows(frame, base, [], []) : [];
  return [...transfers, ...fees, ...supply, ...admin, ...staking, ...calls];
}

function callLegs(frame, path, out) {
  /* Native value moved to or from a wallet in a callTracer frame tree; a reverted frame moves nothing,
     and neither do the frames under it. path lists the child call indexes down to the frame. */
  if (frame.error) return out;
  const value = big(frame.value);
  if (value > 0n && CALL_TYPES.has(frame.type)) {
    const from = lower(frame.from), to = lower(frame.to), via = path.length ? "internal_call" : "call";
    if (WALLETS.has(to)) out.push({wallet: to, direction: "in", counterparty: from, value, via, path});
    if (WALLETS.has(from)) out.push({wallet: from, direction: "out", counterparty: to, value, via, path});
  }
  (frame.calls || []).forEach((child, i) => callLegs(child, [...path, i], out));
  return out;
}

function topLegs(tx, receipt) {
  const value = big(tx.value);
  if (value === 0n || num(receipt.status) !== 1) return [];
  const from = lower(tx.from), to = lower(tx.to || receipt.contractAddress), legs = [];
  if (WALLETS.has(to)) legs.push({wallet: to, direction: "in", counterparty: from, value, via: "call", path: []});
  if (WALLETS.has(from)) legs.push({wallet: from, direction: "out", counterparty: to, value, via: "call", path: []});
  return legs;
}

function walletsIn(input) {
  /* The listed wallets that fill a whole 32-byte argument of a call's input. */
  const named = new Set();
  for (let i = 10; i + 64 <= input.length; i += 64) {
    const word = input.slice(i, i + 64);
    if (word.startsWith("0".repeat(24)) && WALLETS.has("0x" + word.slice(24))) named.add("0x" + word.slice(24));
  }
  return [...named].sort();
}

function callRows(frame, base, path, out) {
  /* Calls that can carry an admin change: a non-routine call into a listed token, or a call whose only
     argument is a listed wallet. A reverted frame changed nothing, and neither did the frames under it. */
  if (frame.error) return out;
  const input = lower(frame.input || "0x"), method = input.slice(0, 10);
  if (frame.type === "CALL" && input.length >= 10 && !ROUTINE.has(method)) {
    const contract = lower(frame.to), watched = Boolean(TOKENS[contract]), wallets = walletsIn(input);
    if (watched || (input.length === 74 && wallets.length)) {
      out.push({record: "call", chain: CHAIN, tx_hash: base.tx_hash, block_number: base.block_number,
        block_hash: base.block_hash, timestamp_utc: base.timestamp_utc, success: base.success, contract,
        from: lower(frame.from), trace_address: path, method_id: method,
        input: input.length > MAX_INPUT ? input.slice(0, MAX_INPUT) + "..." : input, wallets, watched,
        discovered_by: "stream", source: SOURCE});
    }
  }
  (frame.calls || []).forEach((child, i) => callRows(child, base, [...path, i], out));
  return out;
}

function logMoves(log, asset) {
  /* The event name and {from, to, tokenId, amount, standard} for each movement a token log records. */
  const t = (log.topics || []).map(lower), w = logWords(log.data || "0x");
  if (!t.length) return [null, []];
  const token = TOKENS[asset] || {};
  let moves = [];
  if (t[0] === TRANSFER && t.length === 3 && w.length) {
    moves = [{from: topicAddr(t[1]), to: topicAddr(t[2]), tokenId: null, amount: w[0], standard: "erc20"}];
  } else if (t[0] === TRANSFER && t.length === 4) {
    moves = [{from: topicAddr(t[1]), to: topicAddr(t[2]), tokenId: BigInt(t[3]), amount: 1n, standard: "erc721"}];
  } else if (t[0] === TRANSFER_SINGLE && t.length === 4 && w.length >= 2) {
    moves = [{from: topicAddr(t[2]), to: topicAddr(t[3]), tokenId: w[0], amount: w[1], standard: "erc1155"}];
  } else if (t[0] === TRANSFER_BATCH && t.length === 4 && w.length >= 2) {
    const idsAt = Number(w[0] / 32n), valuesAt = Number(w[1] / 32n);
    if (w[idsAt] !== undefined && w[valuesAt] !== undefined) {
      const ids = w.slice(idsAt + 1, idsAt + 1 + Number(w[idsAt]));
      const values = w.slice(valuesAt + 1, valuesAt + 1 + Number(w[valuesAt]));
      for (let i = 0; i < Math.min(ids.length, values.length); i++) {
        moves.push({from: topicAddr(t[2]), to: topicAddr(t[3]), tokenId: ids[i], amount: values[i], standard: "erc1155"});
      }
    }
  } else if ((t[0] === DEPOSIT || t[0] === WITHDRAWAL) && t.length === 2 && token.wrapped && w.length) {
    /* Wrapping mints the token to the depositor and unwrapping burns it, with no Transfer event. */
    const holder = topicAddr(t[1]);
    moves = [t[0] === DEPOSIT ? {from: ZERO, to: holder, tokenId: null, amount: w[0], standard: "erc20"}
                              : {from: holder, to: ZERO, tokenId: null, amount: w[0], standard: "erc20"}];
  }
  return [EVENTS[t[0]] || null, moves];
}

function moveKind(from, to) {
  return to === ZERO ? "burn" : from === ZERO ? "mint" : null;
}

function adminEvent(log) {
  /* subject is the address the action applies to (the account blacklisted or frozen, or the new owner,
     proxy admin, or implementation); previous is the old owner or proxy admin. Either can sit in the
     topics or the data, depending on whether the contract indexed it. */
  const t = (log.topics || []).map(lower);
  const known = t.length ? ADMIN_EVENTS[t[0]] : null;
  if (!known) return null;
  const [event, action] = known;
  const addrs = [...t.slice(1).map(topicAddr), ...logWords(log.data || "0x").map(wordAddr)];
  if (action === "paused" || action === "unpaused") return {event, action, subject: null, previous: null};
  if (action === "ownership_transferred" || action === "proxy_admin_changed") {
    return {event, action, subject: addrs[1] || null, previous: addrs[0] || null};
  }
  return {event, action, subject: addrs[0] || null, previous: null};
}

function stakingRow(log, tx, block, base) {
  /* A StakeHub staking event with a listed wallet as delegator. The validator's StakeCredit contract needs a
     state read, so credit_contract is null. */
  const t = (log.topics || []).map(lower), known = t.length ? STAKING_EVENTS[t[0]] : null;
  if (!known) return null;
  const delegator = topicAddr(t[0] === REDELEGATED ? t[3] : t[2]);
  if (!WALLETS.has(delegator)) return null;
  const [event, action] = known, w = logWords(log.data || "0x");
  const row = {record: "staking", wallet: delegator, chain: CHAIN, tx_hash: tx.hash, block_number: base.block_number,
    block_hash: block.hash, log_index: num(log.logIndex), timestamp_utc: base.timestamp_utc, action, delegator,
    validator: topicAddr(t[1]), credit_contract: null, validator_to: null, credit_contract_to: null, shares: null,
    shares_to: null};
  let amount;
  if (t[0] === REDELEGATED) {
    row.validator_to = topicAddr(t[2]);
    row.shares = w[0].toString();
    row.shares_to = w[1].toString();
    amount = w[2];  /* after the redelegation fee */
  } else if (t[0] === CLAIMED) {
    amount = w[0];
  } else {
    row.shares = w[0].toString();
    amount = w[1];
  }
  return {...row, bnb_amount_wei: amount.toString(), bnb_amount: scaled(amount, 18), event, source: SOURCE};
}

function feeRow(tx, receipt, block, base, wallet) {
  /* Nothing is burnt per transaction on BNB Smart Chain: fees go to the ValidatorSet contract, which burns a
     share of each block's total (BEP-95). With a base fee of 0 the whole fee shows as priority_wei. */
  const gasUsed = big(receipt.gasUsed), price = big(receipt.effectiveGasPrice || tx.gasPrice);
  const baseFee = big(block.baseFeePerGas), blob = big(receipt.blobGasUsed) * big(receipt.blobGasPrice);
  const fee = gasUsed * price + blob;
  return {record: "fee", wallet, ...base, payer: base.sender, fee_wei: fee.toString(), fee: scaled(fee, 18),
    fee_symbol: NATIVE, fee_detail: {gas_used: Number(gasUsed), effective_gas_price: Number(price),
      base_fee_per_gas: Number(baseFee), burnt_wei: null, priority_wei: (gasUsed * (price - baseFee)).toString(),
      blob_fee_wei: blob.toString(), tx_type: num(tx.type)}};
}
