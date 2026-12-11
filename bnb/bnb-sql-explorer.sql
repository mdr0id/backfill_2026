-- SQL Explorer (evm-mainnet cluster, network 'bsc', ClickHouse) versions of the BNB Smart Chain wallet and token report.
-- The same transfer, fee, supply, admin, and staking rows as bnb-stream-filter.js and bnb-report.py, read from Quicknode's
-- indexed tables instead of block payloads or RPC. Run one query at a time; each starts with its own parameters
-- (wallets, tokens, first_block, last_block), and both block bounds are inclusive.
-- wallets: lowercase hex without 0x. Replace the placeholder with the wallets to report on.
-- tokens: BSC-USD (its symbol() is USDT), USDC, WBNB, USD1, and FDUSD, as in bnb-stream-filter.js.
--
-- Checked on December 10, 2026 over the stream tests in README.md, whose stream and RPC rows matched each other:
--   S1, blocks 137203448 to 137203948, wallets 0x41831c…c9ba and 0x5227f6…2f8c: 501 of 501 blocks, no parent-hash breaks;
--   3 transfer rows (the claim's internal_call of 1.009497720283155699 BNB at trace_address [0,0,1], and two sends);
--   5 fee rows (the claim's 3578850000000 wei among them); 7,134 supply rows (2,679 WBNB mints and 4,455 WBNB burns);
--   and 1 staking row (the claim at log_index 405). The same counts as the stream and RPC runs, and the same values where
--   README.md gives them.
--   S3, blocks 90772842 to 90773342: 1 admin row, USD1 Upgraded at log_index 243 with subject 0x694a…1f08, as in both.
--
-- Not exercised, because nothing of the kind happened in the test ranges:
--   token transfer rows for a wallet (the token part is the Ethereum query with WBNB in place of WETH), sent_to_zero
--   (WBNB Transfer to the zero address), mints and burns of BSC-USD, USDC, USD1, and FDUSD, admin events whose subject or
--   previous is a wallet, StakeHub BlackListed and UnBlackListed, and Delegated, Undelegated, and Redelegated.
-- Not covered at all:
--   What needs state: status and stake_status rows, balance_verified, symbol_flags, unexplained rows, and staking rewards.
--   Admin changes with no event the queries know, such as USD1's freeze: bnb-report.py and bnb-admin-state.py find them
--   from state, and the stream from its call rows; these queries see neither.
--   credit_contract and credit_contract_to on staking rows are null, as in the stream. spam_suspect is not computed (it
--   would be from = asset on token rows). sent_to_zero is decided per token (WBNB), as in the stream, not from the zero
--   address's balance as in bnb-report.py.
--
-- How these differ from evm/evm-sql-explorer.sql:
--   network 'bsc'; WBNB in place of WETH, and sent_to_zero for WBNB only.
--   No USDT Issue, Redeem, or DestroyedBlackFunds: BSC-USD is a Binance-Peg token and changes supply through Transfer events.
--   Fees: nothing is burnt per transaction on BNB Smart Chain, so burnt_wei is null and, with a base fee of 0, the whole fee
--   is priority_wei. Fee rows also cover transactions in which a wallet's own code emitted an event (contract and
--   EIP-7702 wallets), as in bnb-stream-filter.js.
--   Admin adds the StakeHub's BlackListed and UnBlackListed. A staking query is added.
--
-- Limits and differences from compare-bnb.py's row format:
--   SQL Explorer returns at most 10,000 rows per query. Page with LIMIT 10000 OFFSET n (the ORDER BY keeps pages stable),
--   or split the block range. The supply query returned 7,134 WBNB rows for 501 blocks, so a busy hour needs many pages.
--   The admin query reads every log with an admin topic across the range: 10.5 seconds for S3's 501 blocks. Split long
--   ranges.
--   Rows carry no timestamp_utc, success, sender, to, or method_id, transfers carry no symbol, and no row carries a scaled
--   amount (only amount_base_units). Admin rows carry no tx_from.
--   trace_address is [] on token rows, where the stream has null; top-level calls are [] in both.
--   The query guard rejects the word c-a-l-l as a statement, even inside a string, so via is built with concat('c', 'all').
--   Inner layers keep addresses as bare lowercase hex; the outer SELECT adds 0x. Filter and look anything up by address in an
--   inner layer, under a name the outer SELECT does not reuse: an outer alias such as concat('0x', delegator) AS delegator
--   shadows the column, and a filter on it comes back empty.


-- Block coverage: one row per range; blocks = expected and parent_hash_breaks = 0 mean no block is missing or out of order.
WITH
  137203448 AS first_block,
  137203948 AS last_block
SELECT count() AS blocks, min(number) AS first, max(number) AS last, max(number) - min(number) + 1 AS expected,
       countIf(number > first_block AND prev_hash != parent_hash) AS parent_hash_breaks,
       sum(transaction_count) AS transactions
FROM (
  SELECT number, hash, parent_hash, transaction_count,
         lagInFrame(hash) OVER (ORDER BY number ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS prev_hash
  FROM evm_blocks
  WHERE network = 'bsc' AND number BETWEEN first_block AND last_block
);


-- Transfers: BNB in and out of a wallet (top-level and internal calls; reverted frames are not in evm_native_transfers),
-- and every BEP-20, ERC-721, and ERC-1155 movement that names a wallet. WBNB Deposit and Withdrawal count as a mint to and
-- a burn from the holder. Staking claims pay out as internal calls from the validator's StakeCredit contract.
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  137203448 AS first_block,
  137203948 AS last_block,
  '0000000000000000000000000000000000000000' AS zero,
  'bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c' AS wbnb
SELECT 'transfer' AS record, concat('0x', wallet) AS wallet, block_number, concat('0x', block_hash) AS block_hash,
       concat('0x', tx_hash) AS tx_hash, direction, kind, if(asset = 'native', asset, concat('0x', asset)) AS asset, standard, token_id,
       amount_base_units, concat('0x', counterparty) AS counterparty, via, event, log_index, trace_address
FROM (
  SELECT leg.2 AS wallet, block_number, lower(hex(block_hash)) AS block_hash, lower(hex(transaction_hash)) AS tx_hash,
         leg.1 AS direction, 'transfer' AS kind, 'native' AS asset, 'native' AS standard, CAST(NULL AS Nullable(String)) AS token_id,
         toString(amount) AS amount_base_units, leg.3 AS counterparty,
         if(is_internal, 'internal_call', concat('c', 'all')) AS via,
         CAST(NULL AS Nullable(String)) AS event, CAST(NULL AS Nullable(UInt32)) AS log_index, trace_address
  FROM evm_native_transfers
  ARRAY JOIN arrayFilter(l -> has(wallets, l.2), [('in', lower(hex(to_address)), lower(hex(from_address))), ('out', lower(hex(from_address)), lower(hex(to_address)))]) AS leg
  WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
  UNION ALL
  SELECT leg.2 AS wallet, block_number, block_hash, tx_hash, leg.1 AS direction, kind, asset, standard, token_id,
         amount_base_units, leg.3 AS counterparty, 'log' AS via, toNullable(event) AS event, toNullable(log_index) AS log_index,
         CAST([] AS Array(UInt32)) AS trace_address
  FROM (
    SELECT block_number, block_hash, tx_hash, log_index, asset, event,
           mv.1 AS from_a, mv.2 AS to_a, mv.3 AS token_id, mv.4 AS amount_base_units, mv.5 AS standard,
           multiIf(mv.2 = zero AND event = 'Transfer' AND mv.1 != zero AND asset = wbnb, 'sent_to_zero', mv.2 = zero, 'burn', mv.1 = zero, 'mint', 'transfer') AS kind
    FROM (
      SELECT block_number, lower(hex(block_hash)) AS block_hash, lower(hex(transaction_hash)) AS tx_hash, log_index,
             lower(hex(address)) AS asset, lower(hex(topic0)) AS t0,
             ifNull(lower(hex(substring(topic1, 13, 20))), '') AS a1,
             ifNull(lower(hex(substring(topic2, 13, 20))), '') AS a2,
             ifNull(lower(hex(substring(topic3, 13, 20))), '') AS a3,
             arrayMap(i -> reinterpretAsUInt256(reverse(substring(data, i * 32 + 1, 32))), range(intDiv(length(data), 32))) AS words,
             toUInt32(intDiv(words[1], 32)) AS ids_at, toUInt32(intDiv(words[2], 32)) AS vals_at,
             arraySlice(words, ids_at + 2, toUInt32(words[ids_at + 1])) AS batch_ids,
             arraySlice(words, vals_at + 2, toUInt32(words[vals_at + 1])) AS batch_vals,
             multiIf(t0 = 'ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef', 'Transfer',
                     t0 = 'c3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62', 'TransferSingle',
                     t0 = '4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb', 'TransferBatch',
                     t0 = 'e1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c', 'Deposit',
                     t0 = '7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65', 'Withdrawal', '') AS event,
             -- (from, to, token_id, amount, standard) for each movement the log records
             CAST(multiIf(
               event = 'Transfer' AND topic3 IS NULL AND length(words) >= 1, [(a1, a2, CAST(NULL AS Nullable(String)), toString(words[1]), 'erc20')],
               event = 'Transfer' AND topic3 IS NOT NULL, [(a1, a2, toNullable(toString(reinterpretAsUInt256(reverse(assumeNotNull(topic3))))), '1', 'erc721')],
               event = 'TransferSingle' AND length(words) >= 2, [(a2, a3, toNullable(toString(words[1])), toString(words[2]), 'erc1155')],
               event = 'TransferBatch' AND length(words) >= 2, arrayMap((i, v) -> (a2, a3, toNullable(toString(i)), toString(v), 'erc1155'), arraySlice(batch_ids, 1, least(length(batch_ids), length(batch_vals))), arraySlice(batch_vals, 1, least(length(batch_ids), length(batch_vals)))),
               event = 'Deposit' AND asset = wbnb AND length(words) >= 1, [(zero, a1, CAST(NULL AS Nullable(String)), toString(words[1]), 'erc20')],
               event = 'Withdrawal' AND asset = wbnb AND length(words) >= 1, [(a1, zero, CAST(NULL AS Nullable(String)), toString(words[1]), 'erc20')],
               []), 'Array(Tuple(String, String, Nullable(String), String, String))') AS moves
      FROM evm_transfer_candidates
      WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
        AND (has(wallets, a1) OR has(wallets, a2) OR has(wallets, a3))
    ) ARRAY JOIN moves AS mv
  ) ARRAY JOIN arrayFilter(l -> has(wallets, l.2), [('in', to_a, from_a), ('out', from_a, to_a)]) AS leg
)
ORDER BY block_number, tx_hash, log_index, trace_address
LIMIT 10000;


-- Fees: one row per transaction and wallet, for each wallet that sent the transaction, moved something in it, or emitted
-- an event in it (a contract or EIP-7702 wallet). burnt_wei is null: BNB Smart Chain burns a share of each block's fees
-- through the ValidatorSet contract (BEP-95), not per transaction. Transactions with a zero gas price show a fee of 0.
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  137203448 AS first_block,
  137203948 AS last_block,
  'bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c' AS wbnb,
  legs AS (
    SELECT lower(hex(transaction_hash)) AS tx_hash, w AS wallet
    FROM evm_native_transfers
    ARRAY JOIN [lower(hex(from_address)), lower(hex(to_address))] AS w
    WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block AND has(wallets, w)
    UNION ALL
    SELECT tx_hash, w AS wallet
    FROM (
      SELECT lower(hex(transaction_hash)) AS tx_hash, lower(hex(address)) AS asset, lower(hex(topic0)) AS t0,
             ifNull(lower(hex(substring(topic1, 13, 20))), '') AS a1,
             ifNull(lower(hex(substring(topic2, 13, 20))), '') AS a2,
             ifNull(lower(hex(substring(topic3, 13, 20))), '') AS a3,
             multiIf(t0 = 'ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef' AND topic2 IS NOT NULL AND (topic3 IS NOT NULL OR length(data) >= 32), [a1, a2],
                     t0 IN ('c3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62', '4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb') AND topic3 IS NOT NULL AND length(data) >= 64, [a2, a3],
                     t0 IN ('e1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c', '7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65') AND asset = wbnb AND topic2 IS NULL AND length(data) >= 32, [a1],
                     []) AS moved
      FROM evm_transfer_candidates
      WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
        AND (has(wallets, a1) OR has(wallets, a2) OR has(wallets, a3))
    )
    ARRAY JOIN moved AS w
    WHERE has(wallets, w)
    UNION ALL
    -- transactions in which a wallet's own code emitted an event
    SELECT lower(hex(transaction_hash)) AS tx_hash, lower(hex(address)) AS wallet
    FROM evm_logs
    WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
      AND address IN (SELECT unhex(arrayJoin(wallets)))
  )
SELECT 'fee' AS record, concat('0x', payer_wallet) AS wallet, t.block_number AS block_number, concat('0x', lower(hex(t.hash))) AS tx_hash,
       concat('0x', lower(hex(t.from_address))) AS payer,
       toUInt256(ifNull(t.receipt_blob_gas_used, 0)) * toUInt256(ifNull(t.blob_gas_price, 0)) AS blob,
       toString(toUInt256(t.gas_used) * toUInt256(t.effective_gas_price) + blob) AS fee_wei,
       t.gas_used AS gas_used, t.effective_gas_price AS effective_gas_price, b.base_fee_per_gas AS base_fee_per_gas,
       CAST(NULL AS Nullable(String)) AS burnt_wei,
       toString(toInt256(t.gas_used) * (toInt256(t.effective_gas_price) - toInt256(b.base_fee_per_gas))) AS priority_wei,
       toString(blob) AS blob_fee_wei
FROM evm_transactions AS t
INNER JOIN (
  SELECT number, base_fee_per_gas FROM evm_blocks
  WHERE network = 'bsc' AND number BETWEEN first_block AND last_block
) AS b ON b.number = t.block_number
LEFT JOIN (SELECT tx_hash, groupUniqArray(wallet) AS moved FROM legs GROUP BY tx_hash) AS l ON l.tx_hash = lower(hex(t.hash))
ARRAY JOIN arrayDistinct(arrayConcat(if(has(wallets, lower(hex(t.from_address))), [lower(hex(t.from_address))], []), l.moved)) AS payer_wallet
WHERE t.network = 'bsc' AND t.block_number BETWEEN first_block AND last_block
ORDER BY block_number, tx_hash, wallet
LIMIT 10000;


-- Supply: every mint and burn of the listed tokens, whoever's they are. A WBNB Transfer to the zero address is
-- sent_to_zero, since WBNB credits the zero address instead of burning. Binance-Peg tokens (BSC-USD, USDC) mint and burn
-- through Transfer events from and to the zero address.
WITH
  137203448 AS first_block,
  137203948 AS last_block,
  '0000000000000000000000000000000000000000' AS zero,
  'bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c' AS wbnb,
  ['55d398326f99059ff775485246999027b3197955', '8ac76a51cc950d9822d68b83fe1ad97b32cd580d', 'bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c', '8d0d000ee44948fc98c9b98a4fa4921476f08b0d', 'c5f0f7b66764f6ec8c8dff7ba683102295e16409'] AS tokens,
  ['USDT', 'USDC', 'WBNB', 'USD1', 'FDUSD'] AS token_symbols
SELECT 'supply' AS record, block_number, concat('0x', block_hash) AS block_hash, concat('0x', tx_hash) AS tx_hash, log_index,
       concat('0x', asset) AS asset, symbol, kind, amount_base_units, concat('0x', account) AS account, event
FROM (
  SELECT *, token_symbols[indexOf(tokens, asset)] AS symbol,
         multiIf(to_a = zero AND event = 'Transfer' AND from_a != zero AND asset = wbnb, 'sent_to_zero', to_a = zero, 'burn', from_a = zero, 'mint', '') AS kind,
         if(kind = 'mint', to_a, from_a) AS account
  FROM (
    SELECT block_number, lower(hex(block_hash)) AS block_hash, lower(hex(transaction_hash)) AS tx_hash, log_index, lower(hex(address)) AS asset,
           multiIf(topic0 = unhex('ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'), 'Transfer',
                   topic0 = unhex('e1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c'), 'Deposit', 'Withdrawal') AS event,
           ifNull(lower(hex(substring(topic1, 13, 20))), '') AS a1,
           ifNull(lower(hex(substring(topic2, 13, 20))), '') AS a2,
           multiIf(event = 'Transfer', a1, event = 'Deposit', zero, a1) AS from_a,
           multiIf(event = 'Transfer', a2, event = 'Deposit', a1, zero) AS to_a,
           toString(reinterpretAsUInt256(reverse(substring(data, 1, 32)))) AS amount_base_units
    FROM evm_transfer_candidates
    WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
      AND address IN (SELECT unhex(arrayJoin(tokens)))
      AND topic3 IS NULL AND length(data) >= 32
      AND ((topic0 = unhex('ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef') AND topic2 IS NOT NULL)
        OR (topic0 IN (unhex('e1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c'), unhex('7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65'))
            AND address = unhex(wbnb) AND topic2 IS NULL))
  )
)
WHERE kind != ''
ORDER BY block_number, log_index
LIMIT 10000 OFFSET 0;


-- Admin: the 18 admin events bnb-report.py lists (ownership, proxy, pause, blacklist, freeze, and the StakeHub's
-- blacklist), from the listed tokens, and from any contract when the subject or previous owner is a wallet. subject is the
-- account acted on or the new owner, admin, or implementation; previous is the old owner or admin. Paused and Unpaused
-- have neither. USD1's freeze logs none of these events, so it is not here (see the header).
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  90772842 AS first_block,
  90773342 AS last_block,
  ['55d398326f99059ff775485246999027b3197955', '8ac76a51cc950d9822d68b83fe1ad97b32cd580d', 'bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c', '8d0d000ee44948fc98c9b98a4fa4921476f08b0d', 'c5f0f7b66764f6ec8c8dff7ba683102295e16409'] AS tokens,
  ['USDT', 'USDC', 'WBNB', 'USD1', 'FDUSD'] AS token_symbols,
  ['8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0', '7e644d79422f17c01e4894b5f4f588d331ebfa28653d42ae832dc59e38c9798f',
   'bc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b', '62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258',
   '5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa', '6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625',
   '7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33', 'ffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855',
   '117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e', '42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc',
   'd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c', '90811a8edd3b3c17eeaefffc17f639cc69145d41a359c9843994dc2538203690',
   'c3776b472ebf54114339eec9e4dc924e7ce307a97f5c1ee72b6d474e6e5e8b7c', '1aa660498c83ea285bc55e4cfc00afcaa7120798db87b74f3c0d7c6e001bc392',
   '150465b020dfc06a59269da94ed66db9b65a516cf4fdd5f583b0f12752339bbe', 'fc5960f1c5a5d2b60f031bf534af053b1bf7d9881989afaeb8b1d164db23aede',
   '7fd26be6fc92aff63f1f4409b2b2ddeb272a888031d7f55ec830485ec6194186', 'e0db3499b7fdc3da4cddff5f45d694549c19835e7f719fb5606d3ad1a5de4011'] AS admin_topics,
  ['OwnershipTransferred', 'AdminChanged', 'Upgraded', 'Paused', 'Unpaused', 'Pause', 'Unpause', 'Blacklisted', 'UnBlacklisted',
   'AddedBlackList', 'RemovedBlackList', 'AddressFrozen', 'AddressUnfrozen', 'FreezeAddress', 'UnfreezeAddress', 'FrozenAddressWiped',
   'BlackListed', 'UnBlackListed'] AS admin_events,
  ['ownership_transferred', 'proxy_admin_changed', 'implementation_upgraded', 'paused', 'unpaused', 'paused', 'unpaused', 'blacklisted', 'unblacklisted',
   'blacklisted', 'unblacklisted', 'frozen', 'unfrozen', 'frozen', 'unfrozen', 'frozen_funds_wiped', 'blacklisted', 'unblacklisted'] AS admin_actions
SELECT 'admin' AS record, if(wallet = '', NULL, concat('0x', wallet)) AS wallet, block_number, concat('0x', block_hash) AS block_hash,
       concat('0x', tx_hash) AS tx_hash, log_index, concat('0x', contract) AS contract, nullIf(symbol, '') AS symbol, event, action,
       if(subject = '', NULL, concat('0x', subject)) AS subject, if(previous = '', NULL, concat('0x', previous)) AS previous
FROM (
  SELECT *, token_symbols[indexOf(tokens, contract)] AS symbol,
         multiIf(has(wallets, subject), subject, has(wallets, previous), previous, '') AS wallet
  FROM (
    SELECT block_number, lower(hex(block_hash)) AS block_hash, lower(hex(transaction_hash)) AS tx_hash, log_index,
           lower(hex(address)) AS contract, lower(hex(topic0)) AS t0,
           transform(t0, admin_topics, admin_events, '') AS event,
           transform(t0, admin_topics, admin_actions, '') AS action,
           -- addresses in the indexed topics, then in the data words, whichever the contract used
           arrayConcat(arrayMap(t -> lower(hex(substring(assumeNotNull(t), 13, 20))), arrayFilter(t -> isNotNull(t), [topic1, topic2, topic3])),
                       arrayMap(i -> lower(hex(substring(data, i * 32 + 13, 20))), range(intDiv(length(data), 32)))) AS addrs,
           multiIf(action IN ('paused', 'unpaused'), '', action IN ('ownership_transferred', 'proxy_admin_changed'), addrs[2], addrs[1]) AS subject,
           if(action IN ('ownership_transferred', 'proxy_admin_changed'), addrs[1], '') AS previous
    FROM evm_logs
    WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
      AND topic0 IN (SELECT unhex(arrayJoin(admin_topics)))
  )
  WHERE has(tokens, contract) OR has(wallets, subject) OR has(wallets, previous)
)
ORDER BY block_number, log_index
LIMIT 10000;


-- Staking: every StakeHub Delegated, Undelegated, Redelegated, and Claimed event with a wallet as delegator (topic 2, or
-- topic 3 for Redelegated). bnb_amount_wei is after the redelegation fee on Redelegated. credit_contract needs state, so
-- it is null, as in the stream. Rewards and positions (stake_status) need state too and are not here.
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  137203448 AS first_block,
  137203948 AS last_block,
  ['24d7bda8602b916d64417f0dbfe2e2e88ec9b1157bd9f596dfdb91ba26624e04', '3aace7340547de7b9156593a7652dc07ee900cea3fd8f82cb6c9d38b40829802',
   'fdac6e81913996d95abcc289e90f2d8bd235487ce6fe6f821e7d21002a1915b4', 'f7a40077ff7a04c7e61f6f26fb13774259ddf1b6bce9ecf26a8276cdd3992683'] AS staking_topics,
  ['Delegated', 'Undelegated', 'Redelegated', 'Claimed'] AS staking_events,
  ['delegate', 'undelegate', 'redelegate', 'claim'] AS staking_actions
SELECT 'staking' AS record, block_number, concat('0x', block_hash) AS block_hash, concat('0x', tx_hash) AS tx_hash, log_index,
       action, concat('0x', d) AS delegator, concat('0x', v) AS validator,
       CAST(NULL AS Nullable(String)) AS credit_contract,
       if(v_to = '', NULL, concat('0x', v_to)) AS validator_to,
       CAST(NULL AS Nullable(String)) AS credit_contract_to,
       shares, shares_to, bnb_amount_wei, event
FROM (
  SELECT block_number, lower(hex(block_hash)) AS block_hash, lower(hex(transaction_hash)) AS tx_hash, log_index,
         ifNull(lower(hex(topic0)), '') AS t0,
         transform(t0, staking_topics, staking_events, '') AS event,
         transform(t0, staking_topics, staking_actions, '') AS action,
         arrayMap(i -> reinterpretAsUInt256(reverse(substring(data, i * 32 + 1, 32))), range(intDiv(length(data), 32))) AS words,
         -- v, v_to, and d are bare hex; the outer SELECT names them validator, validator_to, and delegator with 0x
         ifNull(lower(hex(substring(topic1, 13, 20))), '') AS v,
         if(event = 'Redelegated', ifNull(lower(hex(substring(topic2, 13, 20))), ''), '') AS v_to,
         ifNull(lower(hex(substring(if(event = 'Redelegated', topic3, topic2), 13, 20))), '') AS d,
         if(event = 'Claimed', CAST(NULL AS Nullable(String)), toNullable(toString(words[1]))) AS shares,
         if(event = 'Redelegated', toNullable(toString(words[2])), CAST(NULL AS Nullable(String))) AS shares_to,
         toString(multiIf(event = 'Redelegated', words[3], event = 'Claimed', words[1], words[2])) AS bnb_amount_wei
  FROM evm_logs
  WHERE network = 'bsc' AND block_number BETWEEN first_block AND last_block
    AND address = unhex('0000000000000000000000000000000000002002')
    AND topic0 IN (SELECT unhex(arrayJoin(staking_topics)))
)
WHERE has(wallets, d)
ORDER BY block_number, log_index
LIMIT 10000;
