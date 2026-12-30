from decimal import Decimal
#!/usr/bin/env python3
# Copyright (c) 2026 The Bitcoin Knots developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test the permanent 42-byte OP_RETURN cap flag-day soft fork.

Verifies:
1. getdeploymentinfo and getblocktemplate reporting before, at, and after
   activation height H (configured via -testactivationheight=opreturn_cap@H),
   and omission when unscheduled on default regtest.
2. All non-coinbase and coinbase boundary test vectors from
   data/opreturn_42_cap_vectors.json before height H (all valid) and at/after
   height H (compliant valid, non-compliant rejected with exact reason).
3. Mempool admission rejection at tip H-1 (next block height H).
4. Automatic recursive mempool eviction (including descendants) upon connecting
   block H-1.
5. Chain reorganization back below height H re-enabling pre-activation mempool
   and block acceptance, followed by re-enforcement when crossing H again.
"""

import json
import os

from test_framework.blocktools import (
    NORMAL_GBT_REQUEST_PARAMS,
    add_witness_commitment,
    create_block,
    create_coinbase,
    get_witness_script,
)
from test_framework.messages import (
    CTxInWitness,
    CTxOut,
    ser_uint256,
)
from test_framework.script import CScript
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import (
    assert_equal,
    assert_raises_rpc_error,
)
from test_framework.wallet import MiniWallet


ACTIVATION_HEIGHT = 170
VECTORS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "data",
    "opreturn_42_cap_vectors.json",
)


class OpReturn42CapTest(BitcoinTestFramework):
    def set_test_params(self):
        self.num_nodes = 2
        self.setup_clean_chain = True
        self.extra_args = [
            [
                f"-testactivationheight=opreturn_cap@{ACTIVATION_HEIGHT}",
                "-acceptnonstdtxn=1",
            ],
            [
                # Node 1 uses default regtest params (unscheduled / NEVER_ACTIVE)
                "-acceptnonstdtxn=1",
            ],
        ]

    def load_vectors(self):
        with open(VECTORS_PATH, "r", encoding="utf-8") as f:
            vectors = json.load(f)
        for v in vectors["non_coinbase"]:
            for out in v["op_return_outputs"]:
                assert_equal(len(bytes.fromhex(out["script_hex"])), out["expected_size"])
        for v in vectors["coinbase"]:
            for out in v["extra_op_return_outputs"]:
                assert_equal(len(bytes.fromhex(out["script_hex"])), out["expected_size"])
        return vectors

    def assert_deployment_info(self, node, *, active):
        info = node.getdeploymentinfo()
        assert "opreturn_cap" in info["deployments"]
        assert_equal(
            info["deployments"]["opreturn_cap"],
            {
                "type": "flagday",
                "height": ACTIVATION_HEIGHT,
                "active": active,
            },
        )
        gbt_rules = node.getblocktemplate(NORMAL_GBT_REQUEST_PARAMS)["rules"]
        assert_equal("opreturn_cap" in gbt_rules, active)

    def make_non_coinbase_tx(self, op_return_outputs, *, utxo_to_spend=None):
        """Build a signed non-coinbase transaction with the given OP_RETURN outputs."""
        tx_info = self.wallet.create_self_transfer(utxo_to_spend=utxo_to_spend)
        tx = tx_info["tx"]
        for out in op_return_outputs:
            script = CScript(bytes.fromhex(out["script_hex"]))
            tx.vout.append(CTxOut(out["value"], script))
            if out["value"] > 0:
                tx.vout[0].nValue -= out["value"]
        tx.rehash()
        tx_info["new_utxo"]["txid"] = tx.hash
        tx_info["new_utxo"]["value"] = tx.vout[0].nValue / Decimal(10**8)
        return tx, tx_info["new_utxo"]

    def make_block_with_txs(self, node, txlist=None, *, ntime=None):
        tip_hash = node.getbestblockhash()
        tip_info = node.getblockheader(tip_hash)
        height = tip_info["height"] + 1
        if ntime is None:
            ntime = tip_info["time"] + 1
        coinbase = create_coinbase(height)
        block = create_block(int(tip_hash, 16), coinbase, ntime, txlist=txlist, height=height)
        add_witness_commitment(block)
        block.solve()
        return block

    def make_coinbase_vector_block(self, node, vector, *, ntime=None):
        """Build a block whose coinbase matches a coinbase test vector."""
        tip_hash = node.getbestblockhash()
        tip_info = node.getblockheader(tip_hash)
        height = tip_info["height"] + 1
        if ntime is None:
            ntime = tip_info["time"] + 1

        coinbase = create_coinbase(height)
        block = create_block(int(tip_hash, 16), coinbase, ntime, height=height)

        witness_nonce = 0
        witness_root = block.calc_witness_merkle_root()
        base_wc_script = bytes(get_witness_script(witness_root, witness_nonce))
        assert_equal(len(base_wc_script), 38)

        total_extra_value = 0
        if vector["witness_commitments"]:
            block.vtx[0].wit.vtxinwit = [CTxInWitness()]
            block.vtx[0].wit.vtxinwit[0].scriptWitness.stack = [ser_uint256(witness_nonce)]

        for wc in vector["witness_commitments"]:
            padding = bytes.fromhex(wc["padding_hex"])
            wc_script = CScript(base_wc_script + padding)
            assert_equal(len(wc_script), wc["expected_size"])
            block.vtx[0].vout.append(CTxOut(wc["value"], wc_script))
            total_extra_value += wc["value"]

        for extra in vector["extra_op_return_outputs"]:
            script = CScript(bytes.fromhex(extra["script_hex"]))
            assert_equal(len(script), extra["expected_size"])
            block.vtx[0].vout.append(CTxOut(extra["value"], script))
            total_extra_value += extra["value"]

        if total_extra_value > 0:
            block.vtx[0].vout[0].nValue -= total_extra_value

        block.vtx[0].rehash()
        block.hashMerkleRoot = block.calc_merkle_root()
        block.rehash()
        block.solve()
        return block

    def submit_empty_blocks(self, node, count):
        for _ in range(count):
            block = self.make_block_with_txs(node)
            assert_equal(node.submitblock(block.serialize().hex()), None)

    def run_test(self):
        vectors = self.load_vectors()
        node = self.nodes[0]
        default_node = self.nodes[1]

        # Disconnect node 1 so it stays independent for checking default unscheduled regtest params.
        self.disconnect_nodes(0, 1)
        assert "opreturn_cap" not in default_node.getdeploymentinfo()["deployments"]
        assert "opreturn_cap" not in default_node.getblocktemplate(NORMAL_GBT_REQUEST_PARAMS)["rules"]

        # Warm up with 130 blocks (30 mature UTXOs, tip at height 130 < ACTIVATION_HEIGHT).
        self.wallet = MiniWallet(node)
        self.generate(self.wallet, 130, sync_fun=self.no_op)
        assert_equal(node.getblockcount(), 130)
        self.assert_deployment_info(node, active=False)

        # ------------------------------------------------------------------
        # Phase 1: Pre-activation (heights < ACTIVATION_HEIGHT)
        # Every vector (non-coinbase and coinbase) must be accepted.
        # ------------------------------------------------------------------
        self.log.info("Phase 1: Verify all test vectors are valid before activation height H")
        for vec in vectors["non_coinbase"]:
            assert_equal(vec["valid_before"], True)
            tx, _ = self.make_non_coinbase_tx(vec["op_return_outputs"])
            res = node.testmempoolaccept([tx.serialize().hex()])[0]
            assert_equal(res["allowed"], True)
            block = self.make_block_with_txs(node, txlist=[tx])
            assert_equal(node.submitblock(block.serialize().hex()), None)
            self.log.info(f"  [pre-H] non-coinbase {vec['name']}: accepted at height {node.getblockcount()}")

        for vec in vectors["coinbase"]:
            assert_equal(vec["valid_before"], True)
            block = self.make_coinbase_vector_block(node, vec)
            assert_equal(node.submitblock(block.serialize().hex()), None)
            self.log.info(f"  [pre-H] coinbase {vec['name']}: accepted at height {node.getblockcount()}")

        # Advance to height H - 2 so next block is H - 1 (last pre-activation block).
        current_height = node.getblockcount()
        assert current_height <= ACTIVATION_HEIGHT - 2
        self.submit_empty_blocks(node, (ACTIVATION_HEIGHT - 2) - current_height)
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 2)
        self.assert_deployment_info(node, active=False)

        # ------------------------------------------------------------------
        # Phase 2: Automatic recursive mempool eviction on connecting H - 1
        # ------------------------------------------------------------------
        self.log.info("Phase 2: Verify recursive mempool eviction (including descendants) on connecting block H - 1")
        tx_valid_42b, _ = self.make_non_coinbase_tx(
            [{"value": 0, "script_hex": "6a28" + "33" * 40}]
        )
        tx_invalid_43b, utxo_43b = self.make_non_coinbase_tx(
            [{"value": 0, "script_hex": "6a29" + "44" * 41}]
        )
        # Child and grandchild spend tx_invalid_43b's change output and have 0 OP_RETURN outputs.
        tx_child_of_43b, utxo_child_43b = self.make_non_coinbase_tx([], utxo_to_spend=utxo_43b)
        tx_grandchild_of_43b, _ = self.make_non_coinbase_tx([], utxo_to_spend=utxo_child_43b)

        tx_invalid_2x1b, utxo_2x1b = self.make_non_coinbase_tx(
            [{"value": 0, "script_hex": "6a"}, {"value": 0, "script_hex": "6a"}]
        )
        tx_child_of_2x1b, _ = self.make_non_coinbase_tx([], utxo_to_spend=utxo_2x1b)

        for tx in [
            tx_valid_42b,
            tx_invalid_43b,
            tx_child_of_43b,
            tx_grandchild_of_43b,
            tx_invalid_2x1b,
            tx_child_of_2x1b,
        ]:
            node.sendrawtransaction(tx.serialize().hex())

        mempool_before = set(node.getrawmempool())
        assert_equal(
            mempool_before,
            {
                tx_valid_42b.hash,
                tx_invalid_43b.hash,
                tx_child_of_43b.hash,
                tx_grandchild_of_43b.hash,
                tx_invalid_2x1b.hash,
                tx_child_of_2x1b.hash,
            },
        )

        # Connect an empty block at height H - 1 (transition block: next block is H).
        block_h_minus_1 = self.make_block_with_txs(node)
        assert_equal(node.submitblock(block_h_minus_1.serialize().hex()), None)
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 1)
        hash_h_minus_1 = node.getbestblockhash()
        self.assert_deployment_info(node, active=True)

        # Only the compliant 42B tx remains; both non-compliant txs and all their descendants are evicted.
        mempool_after = set(node.getrawmempool())
        assert_equal(mempool_after, {tx_valid_42b.hash})
        self.log.info("  Evicted non-compliant parents + child/grandchild descendants; compliant 42B tx retained")

        # ------------------------------------------------------------------
        # Phase 3: Mempool admission rejection at tip H - 1 (next block = H)
        # ------------------------------------------------------------------
        self.log.info("Phase 3: Verify mempool admission at tip H - 1 enforces OP_RETURN cap")
        # Save a fresh UTXO for each vector without mutating wallet tracking by using testmempoolaccept / re-using unspent UTXOs.
        mempool_utxo = self.wallet.get_utxo(mark_as_spent=False)
        for vec in vectors["non_coinbase"]:
            tx, _ = self.make_non_coinbase_tx(vec["op_return_outputs"], utxo_to_spend=mempool_utxo)
            res = node.testmempoolaccept([tx.serialize().hex()])[0]
            assert_equal(res["allowed"], vec["valid_after"])
            if not vec["valid_after"]:
                assert_equal(res["reject-reason"], vec["reject_reason"])
                assert_raises_rpc_error(-26, vec["reject_reason"], node.sendrawtransaction, tx.serialize().hex())
            self.log.info(f"  [mempool @ H-1] {vec['name']}: allowed={res['allowed']} reason={res.get('reject-reason')}")

        # ------------------------------------------------------------------
        # Phase 4: Consensus block validation at and after height H
        # ------------------------------------------------------------------
        self.log.info("Phase 4a: Verify invalid vectors are rejected at exact height H")
        for vec in vectors["non_coinbase"]:
            if vec["valid_after"]:
                continue
            tx, _ = self.make_non_coinbase_tx(vec["op_return_outputs"], utxo_to_spend=mempool_utxo)
            block = self.make_block_with_txs(node, txlist=[tx])
            reject = node.submitblock(block.serialize().hex())
            assert_equal(reject, vec["reject_reason"])
            assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 1)
            self.log.info(f"  [at H] non-coinbase {vec['name']}: rejected ({reject})")

        for vec in vectors["coinbase"]:
            if vec["valid_after"]:
                continue
            block = self.make_coinbase_vector_block(node, vec)
            reject = node.submitblock(block.serialize().hex())
            assert_equal(reject, vec["reject_reason"])
            assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 1)
            self.log.info(f"  [at H] coinbase {vec['name']}: rejected ({reject})")

        self.log.info("Phase 4b: Verify valid vectors are accepted at/after height H")
        # Mine the compliant 42B tx that survived eviction in block H.
        block_h = self.make_block_with_txs(node, txlist=[tx_valid_42b])
        assert_equal(node.submitblock(block_h.serialize().hex()), None)
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT)
        assert_equal(node.getrawmempool(), [])
        self.assert_deployment_info(node, active=True)

        for vec in vectors["non_coinbase"]:
            if not vec["valid_after"]:
                continue
            tx, _ = self.make_non_coinbase_tx(vec["op_return_outputs"])
            block = self.make_block_with_txs(node, txlist=[tx])
            assert_equal(node.submitblock(block.serialize().hex()), None)
            self.log.info(f"  [post-H] non-coinbase {vec['name']}: accepted at height {node.getblockcount()}")

        for vec in vectors["coinbase"]:
            if not vec["valid_after"]:
                continue
            block = self.make_coinbase_vector_block(node, vec)
            assert_equal(node.submitblock(block.serialize().hex()), None)
            self.log.info(f"  [post-H] coinbase {vec['name']}: accepted at height {node.getblockcount()}")

        # ------------------------------------------------------------------
        # Phase 5: Reorg below H re-enables pre-activation rules
        # ------------------------------------------------------------------
        self.log.info("Phase 5: Reorg below H and verify pre-activation rules are restored")
        node.invalidateblock(hash_h_minus_1)
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 2)
        self.assert_deployment_info(node, active=False)

        # Previously rejected 43B and 2x 1B txs are accepted into the mempool again at tip H - 2.
        node.sendrawtransaction(tx_invalid_43b.serialize().hex())
        node.sendrawtransaction(tx_invalid_2x1b.serialize().hex())
        assert tx_invalid_43b.hash in node.getrawmempool()
        assert tx_invalid_2x1b.hash in node.getrawmempool()

        # Mine an alternate block at height H - 1 containing both pre-activation txs AND a 42B padded WC.
        padded_wc_42b = next(v for v in vectors["coinbase"] if v["name"] == "coinbase_padded_wc_42b")
        tip_hash = node.getbestblockhash()
        tip_info = node.getblockheader(tip_hash)
        alt_h_minus_1 = create_block(
            int(tip_hash, 16),
            create_coinbase(ACTIVATION_HEIGHT - 1),
            tip_info["time"] + 2,
            txlist=[tx_invalid_43b, tx_invalid_2x1b],
            height=ACTIVATION_HEIGHT - 1,
        )
        witness_nonce = 0
        witness_root = alt_h_minus_1.calc_witness_merkle_root()
        alt_h_minus_1.vtx[0].wit.vtxinwit = [CTxInWitness()]
        alt_h_minus_1.vtx[0].wit.vtxinwit[0].scriptWitness.stack = [ser_uint256(witness_nonce)]
        padded_script = CScript(
            bytes(get_witness_script(witness_root, witness_nonce))
            + bytes.fromhex(padded_wc_42b["witness_commitments"][0]["padding_hex"])
        )
        assert_equal(len(padded_script), 42)
        alt_h_minus_1.vtx[0].vout.append(CTxOut(0, padded_script))
        alt_h_minus_1.vtx[0].rehash()
        alt_h_minus_1.hashMerkleRoot = alt_h_minus_1.calc_merkle_root()
        alt_h_minus_1.rehash()
        alt_h_minus_1.solve()

        assert_equal(node.submitblock(alt_h_minus_1.serialize().hex()), None)
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 1)
        self.assert_deployment_info(node, active=True)

        # On the new branch at height H, enforcement is active again.
        rejected_padded_h = self.make_coinbase_vector_block(node, padded_wc_42b)
        assert_equal(node.submitblock(rejected_padded_h.serialize().hex()), "bad-cb-witness-commitment-size")
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT - 1)

        valid_h = self.make_block_with_txs(node)
        assert_equal(node.submitblock(valid_h.serialize().hex()), None)
        assert_equal(node.getblockcount(), ACTIVATION_HEIGHT)
        self.log.info("All OP_RETURN 42-byte cap checks passed.")


if __name__ == "__main__":
    OpReturn42CapTest(__file__).main()
