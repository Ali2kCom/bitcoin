# Permanent 42-Byte `OP_RETURN` Cap Soft Fork

## Overview

This document describes the consensus-level flag-day soft fork enforcing a
permanent 42-byte `scriptPubKey` cap and output-count limits on `OP_RETURN`
outputs, implemented in Bitcoin Knots 29.x under deployment name
`opreturn_cap`.

## Consensus Rules

The rules apply permanently (with no expiry) to every block at height
`h >= OpReturnCapHeight`:

- **Definition**: An output is an `OP_RETURN` output if and only if
  `!scriptPubKey.empty() && scriptPubKey[0] == OP_RETURN` (`0x6a`).
- **Witness commitment prefix**: The 6-byte prefix `0x6a24aa21a9ed`.

### Non-coinbase transactions

- At most **1** `OP_RETURN` output per transaction.
- `scriptPubKey.size() <= 42` bytes.

### Coinbase transactions

- Any output whose `scriptPubKey` begins with the 6-byte witness commitment
  prefix `0x6a24aa21a9ed` is handled exclusively as the SegWit witness
  commitment:
  - At most **1** such output.
  - `nValue == 0`.
  - `scriptPubKey.size() == 38` bytes (exactly the 6-byte prefix plus the
    32-byte commitment hash; padded 39..42-byte witness commitments are
    rejected and cannot slip through as extra `OP_RETURN` outputs).
- Excluding that single standard witness commitment output (if present), at
  most **2** additional `OP_RETURN` outputs, each with
  `scriptPubKey.size() <= 42` bytes.

### Rejection Reasons (`Consensus::CheckOpReturnCap`)

| Condition | Reject reason |
| --- | --- |
| Non-coinbase or coinbase extra `OP_RETURN` exceeds 42 bytes | `bad-txns-opreturn-toolarge` |
| Non-coinbase has `> 1` or coinbase has `> 2` extra `OP_RETURN` outputs | `bad-txns-opreturn-count` |
| Coinbase has `> 1` witness-commitment-prefixed output | `bad-cb-witness-commitment-duplicate` |
| Coinbase witness commitment has `nValue != 0` | `bad-cb-witness-commitment-nonzero` |
| Coinbase witness commitment has `scriptPubKey.size() != 38` | `bad-cb-witness-commitment-size` |

## Deployment Parameters

- Deployed as a height-based **flag-day** soft fork (`Consensus::DEPLOYMENT_OPRETURN_CAP`),
  without BIP 9 versionbits signaling.
- `Consensus::Params::OpReturnCapHeight` defaults to
  `std::numeric_limits<int>::max()` (unscheduled / never active) on `main`,
  `test` (testnet3), `testnet4`, `signet`, and `regtest`.
- **Signet**: Explicitly never deployed on signet because BIP 325 embeds the
  signet block signature inside the coinbase witness commitment output,
  exceeding the 38-byte standard witness commitment size.
- **Regtest override**: Pass `-testactivationheight=opreturn_cap@<height>` to
  schedule enforcement at `<height>`.
- **RPC reporting**: When scheduled, `getdeploymentinfo` reports `opreturn_cap`
  with `"type": "flagday"`, `"height": <H>`, and `"active": <bool>` (true once
  the next block height `h_tip + 1 >= H`). `getblocktemplate` includes
  `"opreturn_cap"` in `rules` when active for the template's block.

## Validation and Mempool Integration

- **`Chainstate::ConnectBlock`**: Enforces `Consensus::CheckOpReturnCap` on
  every transaction in the block (including the coinbase) when
  `DeploymentActiveAt(*pindex, m_chainman, Consensus::DEPLOYMENT_OPRETURN_CAP)`
  is true.
- **`MemPoolAccept::PreChecks`**: Rejects non-compliant transactions with
  `TxValidationResult::TX_CONSENSUS` once active for the next block
  (`DeploymentActiveAfter(tip, chainman, Consensus::DEPLOYMENT_OPRETURN_CAP)`).
- **`Chainstate::ConnectTip`**: On the exact activation transition block
  (`h == H - 1`, where `active_after && !active_at`), scans the mempool and
  recursively evicts non-compliant transactions and all of their descendants
  using `MemPoolRemovalReason::REORG`.

## Testing

- C++ unit tests: `src/test/opreturn_cap_tests.cpp`
- Test vectors: `test/functional/data/opreturn_42_cap_vectors.json`
- Functional test: `test/functional/feature_opreturn_42_cap.py`
