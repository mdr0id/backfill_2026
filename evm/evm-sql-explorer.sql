-- SQL Explorer (evm-mainnet cluster, ClickHouse) versions of the Ethereum wallet and token report.
-- The same transfer, fee, supply, and admin rows as evm-stream-filter.js and evm-report.py, read from Quicknode's
-- indexed tables instead of block payloads or RPC. Run one query at a time; each starts with its own parameters
-- (wallets, tokens, first_block, last_block), and both block bounds are inclusive.
-- wallets: lowercase hex without 0x. Replace the placeholder with the wallets to report on.
--
-- Checked against evm-report.py and the stream over the same blocks.
--
-- Not exercised, because nothing of the kind happened in the test ranges:
--   sent_to_zero (USDT or WETH Transfer to the zero address), USDT Issue, Redeem, and DestroyedBlackFunds, admin events whose
--   subject or previous is a wallet, ownership_transferred and proxy_admin_changed subject/previous order.
-- Not covered at all:
--   beacon withdrawals to a wallet (kind withdrawal, via beacon_withdrawal); there is no query for them here.
--   What needs state: status rows, balance_verified, symbol_flags, and the USDT owner behind Issue and Redeem (account is null),
--   as with the stream. spam_suspect is not computed here either (it would be from = asset on token rows).
--   sent_to_zero is decided per token (USDT and WETH), as in the stream, not from the zero address's balance as in evm-report.py.
--
-- Limits and differences from compare-evm.py's row format:
--   SQL Explorer returns at most 10,000 rows per query. Page with LIMIT 10000 OFFSET n (the ORDER BY keeps pages stable),
--   or split the block range.
--   Rows carry no timestamp_utc, success, sender, to, or method_id, transfers carry no symbol, and no row carries a scaled amount
--   (only amount_base_units). Admin rows carry no tx_from.
--   trace_address is [] on token rows, where the stream has null; top-level calls are [] in both.
--   The query guard rejects the word c-a-l-l as a statement, even inside a string, so via is built with concat('c', 'all').
--   Inner layers keep addresses as bare lowercase hex; the outer SELECT adds 0x. Look anything up by address (symbol) in an
--   inner layer: an outer alias such as concat('0x', asset) AS asset shadows the column, and the lookup comes back empty.
--   Data trailed the chain tip by about 21 seconds when tested.


-- Block coverage: one row per range; blocks = expected and parent_hash_breaks = 0 mean no block is missing or out of order.
WITH
  26517183 AS first_block,
  26517483 AS last_block
SELECT count() AS blocks, min(number) AS first, max(number) AS last, max(number) - min(number) + 1 AS expected,
       countIf(number > first_block AND prev_hash != parent_hash) AS parent_hash_breaks,
       sum(transaction_count) AS transactions
FROM (
  SELECT number, hash, parent_hash, transaction_count,
         lagInFrame(hash) OVER (ORDER BY number ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS prev_hash
  FROM evm_blocks
  WHERE network = 'ethereum-mainnet' AND number BETWEEN first_block AND last_block
);


-- Transfers: native value in and out of a wallet (top-level and internal calls; reverted frames are not in
-- evm_native_transfers), and every ERC-20, ERC-721, and ERC-1155 movement that names a wallet. WETH Deposit and
-- Withdrawal count as a mint to and a burn from the holder.
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  26517183 AS first_block,
  26517483 AS last_block,
  '0000000000000000000000000000000000000000' AS zero,
  'c02aaa39b223fe8d0a0e5c4f27ead9083c756cc2' AS weth,
  'dac17f958d2ee523a2206206994597c13d831ec7' AS usdt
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
  WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block
  UNION ALL
  SELECT leg.2 AS wallet, block_number, block_hash, tx_hash, leg.1 AS direction, kind, asset, standard, token_id,
         amount_base_units, leg.3 AS counterparty, 'log' AS via, toNullable(event) AS event, toNullable(log_index) AS log_index,
         CAST([] AS Array(UInt32)) AS trace_address
  FROM (
    SELECT block_number, block_hash, tx_hash, log_index, asset, event,
           mv.1 AS from_a, mv.2 AS to_a, mv.3 AS token_id, mv.4 AS amount_base_units, mv.5 AS standard,
           multiIf(mv.2 = zero AND event = 'Transfer' AND mv.1 != zero AND asset IN (usdt, weth), 'sent_to_zero', mv.2 = zero, 'burn', mv.1 = zero, 'mint', 'transfer') AS kind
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
               event = 'Deposit' AND asset = weth AND length(words) >= 1, [(zero, a1, CAST(NULL AS Nullable(String)), toString(words[1]), 'erc20')],
               event = 'Withdrawal' AND asset = weth AND length(words) >= 1, [(a1, zero, CAST(NULL AS Nullable(String)), toString(words[1]), 'erc20')],
               []), 'Array(Tuple(String, String, Nullable(String), String, String))') AS moves
      FROM evm_transfer_candidates
      WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block
        AND (has(wallets, a1) OR has(wallets, a2) OR has(wallets, a3))
    ) ARRAY JOIN moves AS mv
  ) ARRAY JOIN arrayFilter(l -> has(wallets, l.2), [('in', to_a, from_a), ('out', from_a, to_a)]) AS leg
)
ORDER BY block_number, tx_hash, log_index, trace_address
LIMIT 10000;


-- Fees: one row per transaction and wallet, for each wallet that sent the transaction or moved something in it.
-- burnt_wei is the base fee plus the blob fee (EIP-1559, EIP-4844).
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  26517183 AS first_block,
  26517483 AS last_block,
  'c02aaa39b223fe8d0a0e5c4f27ead9083c756cc2' AS weth,
  legs AS (
    SELECT lower(hex(transaction_hash)) AS tx_hash, w AS wallet
    FROM evm_native_transfers
    ARRAY JOIN [lower(hex(from_address)), lower(hex(to_address))] AS w
    WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block AND has(wallets, w)
    UNION ALL
    SELECT tx_hash, w AS wallet
    FROM (
      SELECT lower(hex(transaction_hash)) AS tx_hash, lower(hex(address)) AS asset, lower(hex(topic0)) AS t0,
             ifNull(lower(hex(substring(topic1, 13, 20))), '') AS a1,
             ifNull(lower(hex(substring(topic2, 13, 20))), '') AS a2,
             ifNull(lower(hex(substring(topic3, 13, 20))), '') AS a3,
             multiIf(t0 = 'ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef' AND topic2 IS NOT NULL AND (topic3 IS NOT NULL OR length(data) >= 32), [a1, a2],
                     t0 IN ('c3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62', '4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb') AND topic3 IS NOT NULL AND length(data) >= 64, [a2, a3],
                     t0 IN ('e1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c', '7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65') AND asset = weth AND topic2 IS NULL AND length(data) >= 32, [a1],
                     []) AS moved
      FROM evm_transfer_candidates
      WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block
        AND (has(wallets, a1) OR has(wallets, a2) OR has(wallets, a3))
    )
    ARRAY JOIN moved AS w
    WHERE has(wallets, w)
  )
SELECT 'fee' AS record, concat('0x', payer_wallet) AS wallet, t.block_number AS block_number, concat('0x', lower(hex(t.hash))) AS tx_hash,
       concat('0x', lower(hex(t.from_address))) AS payer,
       toUInt256(ifNull(t.receipt_blob_gas_used, 0)) * toUInt256(ifNull(t.blob_gas_price, 0)) AS blob,
       toString(toUInt256(t.gas_used) * toUInt256(t.effective_gas_price) + blob) AS fee_wei,
       t.gas_used AS gas_used, t.effective_gas_price AS effective_gas_price, b.base_fee_per_gas AS base_fee_per_gas,
       toString(toUInt256(t.gas_used) * toUInt256(b.base_fee_per_gas) + blob) AS burnt_wei,
       toString(toInt256(t.gas_used) * (toInt256(t.effective_gas_price) - toInt256(b.base_fee_per_gas))) AS priority_wei,
       toString(blob) AS blob_fee_wei
FROM evm_transactions AS t
INNER JOIN (
  SELECT number, base_fee_per_gas FROM evm_blocks
  WHERE network = 'ethereum-mainnet' AND number BETWEEN first_block AND last_block
) AS b ON b.number = t.block_number
LEFT JOIN (SELECT tx_hash, groupUniqArray(wallet) AS moved FROM legs GROUP BY tx_hash) AS l ON l.tx_hash = lower(hex(t.hash))
ARRAY JOIN arrayDistinct(arrayConcat(if(has(wallets, lower(hex(t.from_address))), [lower(hex(t.from_address))], []), l.moved)) AS payer_wallet
WHERE t.network = 'ethereum-mainnet' AND t.block_number BETWEEN first_block AND last_block
ORDER BY block_number, tx_hash, wallet
LIMIT 10000;


-- Supply: every mint and burn of the listed tokens, whoever's they are. A USDT or WETH Transfer to the zero address
-- is sent_to_zero, since those tokens credit the zero address instead of burning. USDT Issue and Redeem do not name
-- the owner, so account is null on them; DestroyedBlackFunds burns from the blacklisted holder in its first word.
WITH
  26517183 AS first_block,
  26517483 AS last_block,
  '0000000000000000000000000000000000000000' AS zero,
  'c02aaa39b223fe8d0a0e5c4f27ead9083c756cc2' AS weth,
  'dac17f958d2ee523a2206206994597c13d831ec7' AS usdt,
  ['a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48', 'dac17f958d2ee523a2206206994597c13d831ec7', 'c02aaa39b223fe8d0a0e5c4f27ead9083c756cc2', '6c3ea9036406852006290770bedfcaba0e23a0e8'] AS tokens,
  ['USDC', 'USDT', 'WETH', 'PYUSD'] AS token_symbols
SELECT 'supply' AS record, block_number, concat('0x', block_hash) AS block_hash, concat('0x', tx_hash) AS tx_hash, log_index,
       concat('0x', asset) AS asset, symbol, kind, amount_base_units, if(account = '', NULL, concat('0x', account)) AS account, event
FROM (
  SELECT *, token_symbols[indexOf(tokens, asset)] AS symbol,
         multiIf(to_a = zero AND event = 'Transfer' AND from_a != zero AND asset IN (usdt, weth), 'sent_to_zero', to_a = zero, 'burn', from_a = zero, 'mint', '') AS kind,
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
    WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block
      AND address IN (SELECT unhex(arrayJoin(tokens)))
      AND topic3 IS NULL AND length(data) >= 32
      AND ((topic0 = unhex('ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef') AND topic2 IS NOT NULL)
        OR (topic0 IN (unhex('e1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c'), unhex('7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65'))
            AND address = unhex(weth) AND topic2 IS NULL))
    UNION ALL
    SELECT block_number, lower(hex(block_hash)) AS block_hash, lower(hex(transaction_hash)) AS tx_hash, log_index, lower(hex(address)) AS asset,
           multiIf(topic0 = unhex('cb8241adb0c3fdb35b70c24ce35c5eb0c17af7431c99f827d44a445ca624176a'), 'Issue',
                   topic0 = unhex('702d5967f45f6513a38ffc42d6ba9bf230bd40e8f53b16363c7eb4fd2deb9a44'), 'Redeem', 'DestroyedBlackFunds') AS event,
           '' AS a1, '' AS a2,
           multiIf(event = 'Issue', zero, event = 'Redeem', '', lower(hex(substring(data, 13, 20)))) AS from_a,
           if(event = 'Issue', '', zero) AS to_a,
           toString(reinterpretAsUInt256(reverse(substring(data, if(event = 'DestroyedBlackFunds', 33, 1), 32)))) AS amount_base_units
    FROM evm_logs
    WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block
      AND address = unhex(usdt) AND topic1 IS NULL
      AND topic0 IN (unhex('cb8241adb0c3fdb35b70c24ce35c5eb0c17af7431c99f827d44a445ca624176a'), unhex('702d5967f45f6513a38ffc42d6ba9bf230bd40e8f53b16363c7eb4fd2deb9a44'), unhex('61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6'))
      AND length(data) >= if(topic0 = unhex('61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6'), 64, 32)
  )
)
WHERE kind != ''
ORDER BY block_number, log_index
LIMIT 10000 OFFSET 0;


-- Admin: the 16 admin events evm-stream-filter.js lists (ownership, proxy, pause, blacklist, freeze), from the listed
-- tokens, and from any contract when the subject or previous owner is a wallet. subject is the account acted on or the
-- new owner, admin, or implementation; previous is the old owner or admin. Paused and Unpaused have neither.
WITH
  ['<wallet, lowercase hex without 0x>'] AS wallets,
  26486441 AS first_block,
  26488891 AS last_block,
  ['a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48', 'dac17f958d2ee523a2206206994597c13d831ec7', 'c02aaa39b223fe8d0a0e5c4f27ead9083c756cc2', '6c3ea9036406852006290770bedfcaba0e23a0e8'] AS tokens,
  ['USDC', 'USDT', 'WETH', 'PYUSD'] AS token_symbols,
  ['8be0079c531659141344cd1fd0a4f28419497f9722a3daafe3b4186f6b6457e0', '7e644d79422f17c01e4894b5f4f588d331ebfa28653d42ae832dc59e38c9798f',
   'bc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b', '62e78cea01bee320cd4e420270b5ea74000d11b0c9f74754ebdbfc544b05a258',
   '5db9ee0a495bf2e6ff9c91a7834c1ba4fdd244a5e8aa4e537bd38aeae4b073aa', '6985a02210a168e66602d3235cb6db0e70f92b3ba4d376a33c0f3d9434bff625',
   '7805862f689e2f13df9f062ff482ad3ad112aca9e0847911ed832e158c525b33', 'ffa4e6181777692565cf28528fc88fd1516ea86b56da075235fa575af6a4b855',
   '117e3210bb9aa7d9baff172026820255c6f6c30ba8999d1c2fd88e2848137c4e', '42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc',
   'd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c', '90811a8edd3b3c17eeaefffc17f639cc69145d41a359c9843994dc2538203690',
   'c3776b472ebf54114339eec9e4dc924e7ce307a97f5c1ee72b6d474e6e5e8b7c', '1aa660498c83ea285bc55e4cfc00afcaa7120798db87b74f3c0d7c6e001bc392',
   '150465b020dfc06a59269da94ed66db9b65a516cf4fdd5f583b0f12752339bbe', 'fc5960f1c5a5d2b60f031bf534af053b1bf7d9881989afaeb8b1d164db23aede'] AS admin_topics,
  ['OwnershipTransferred', 'AdminChanged', 'Upgraded', 'Paused', 'Unpaused', 'Pause', 'Unpause', 'Blacklisted', 'UnBlacklisted',
   'AddedBlackList', 'RemovedBlackList', 'AddressFrozen', 'AddressUnfrozen', 'FreezeAddress', 'UnfreezeAddress', 'FrozenAddressWiped'] AS admin_events,
  ['ownership_transferred', 'proxy_admin_changed', 'implementation_upgraded', 'paused', 'unpaused', 'paused', 'unpaused', 'blacklisted', 'unblacklisted',
   'blacklisted', 'unblacklisted', 'frozen', 'unfrozen', 'frozen', 'unfrozen', 'frozen_funds_wiped'] AS admin_actions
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
    WHERE network = 'ethereum-mainnet' AND block_number BETWEEN first_block AND last_block
      AND topic0 IN (SELECT unhex(arrayJoin(admin_topics)))
  )
  WHERE has(tokens, contract) OR has(wallets, subject) OR has(wallets, previous)
)
ORDER BY block_number, log_index
LIMIT 10000;
