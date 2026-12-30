// Copyright (c) 2026 The Bitcoin Knots developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <chainparams.h>
#include <chainparamsbase.h>
#include <common/args.h>
#include <consensus/consensus.h>
#include <consensus/params.h>
#include <consensus/tx_verify.h>
#include <consensus/validation.h>
#include <deploymentinfo.h>
#include <deploymentstatus.h>
#include <primitives/transaction.h>
#include <script/script.h>
#include <test/util/setup_common.h>
#include <util/chaintype.h>

#include <boost/test/unit_test.hpp>

#include <limits>
#include <vector>

namespace {

CScript MakeOpReturnScript(size_t total_size)
{
    assert(total_size >= 1);
    std::vector<unsigned char> raw(total_size, 0xaa);
    raw[0] = OP_RETURN;
    return CScript(raw.begin(), raw.end());
}

CScript MakeWitnessCommitmentScript(size_t total_size)
{
    assert(total_size >= 6);
    std::vector<unsigned char> raw(total_size, 0x00);
    raw[0] = OP_RETURN;
    raw[1] = 0x24;
    raw[2] = 0xaa;
    raw[3] = 0x21;
    raw[4] = 0xa9;
    raw[5] = 0xed;
    return CScript(raw.begin(), raw.end());
}

CMutableTransaction MakeBaseTx(bool coinbase)
{
    CMutableTransaction tx;
    tx.vin.resize(1);
    if (coinbase) {
        tx.vin[0].prevout.SetNull();
        tx.vin[0].scriptSig = CScript() << 100 << OP_0;
    } else {
        tx.vin[0].prevout = COutPoint(Txid::FromUint256(uint256::ONE), 0);
    }
    tx.vout.emplace_back(50 * COIN, CScript() << OP_TRUE);
    return tx;
}

} // namespace

BOOST_FIXTURE_TEST_SUITE(opreturn_cap_tests, BasicTestingSetup)

BOOST_AUTO_TEST_CASE(opreturn_cap_default_params)
{
    // Unscheduled (NEVER_ACTIVE) by default on all networks, including signet
    // (never deployed on signet due to BIP 325) and regtest.
    for (const ChainType chain : {ChainType::MAIN, ChainType::TESTNET, ChainType::TESTNET4, ChainType::SIGNET, ChainType::REGTEST}) {
        const auto params{CreateChainParams(ArgsManager{}, chain)};
        const Consensus::Params& c{params->GetConsensus()};
        BOOST_CHECK_EQUAL(c.OpReturnCapHeight, std::numeric_limits<int>::max());
        BOOST_CHECK_EQUAL(c.DeploymentHeight(Consensus::DEPLOYMENT_OPRETURN_CAP), std::numeric_limits<int>::max());
        BOOST_CHECK(!DeploymentEnabled(c, Consensus::DEPLOYMENT_OPRETURN_CAP));
    }

    // Regtest supports overriding via -testactivationheight=opreturn_cap@<height>.
    ArgsManager args;
    SetupChainParamsBaseOptions(args);
    std::string error;
    const char* argv[] = {"test", "-regtest", "-testactivationheight=opreturn_cap@250"};
    BOOST_REQUIRE(args.ParseParameters(3, argv, error));
    const auto regtest{CreateChainParams(args, ChainType::REGTEST)};
    const Consensus::Params& rc{regtest->GetConsensus()};
    BOOST_CHECK_EQUAL(rc.OpReturnCapHeight, 250);
    BOOST_CHECK(DeploymentEnabled(rc, Consensus::DEPLOYMENT_OPRETURN_CAP));
    BOOST_CHECK_EQUAL(DeploymentName(Consensus::DEPLOYMENT_OPRETURN_CAP), "opreturn_cap");
    BOOST_CHECK(GetBuriedDeployment("opreturn_cap") == Consensus::DEPLOYMENT_OPRETURN_CAP);
}

BOOST_AUTO_TEST_CASE(opreturn_cap_non_coinbase)
{
    // 0 OP_RETURN outputs -> valid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/false)};
        TxValidationState state;
        BOOST_CHECK(Consensus::CheckOpReturnCap(CTransaction(tx), state));
    }

    // Empty scriptPubKey and non-OP_RETURN outputs > 42B are ignored
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/false)};
        tx.vout.emplace_back(0, CScript{});
        tx.vout.emplace_back(1000, [] { CScript s; s.assign(60, OP_NOP); return s; }());
        TxValidationState state;
        BOOST_CHECK(Consensus::CheckOpReturnCap(CTransaction(tx), state));
    }

    // 1B, 34B, 42B OP_RETURN -> valid
    for (const size_t sz : {size_t{1}, size_t{34}, size_t{42}}) {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/false)};
        tx.vout.emplace_back(0, MakeOpReturnScript(sz));
        TxValidationState state;
        BOOST_CHECK(Consensus::CheckOpReturnCap(CTransaction(tx), state));
    }

    // 43B OP_RETURN -> invalid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/false)};
        tx.vout.emplace_back(0, MakeOpReturnScript(43));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK(state.GetResult() == TxValidationResult::TX_CONSENSUS);
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-txns-opreturn-toolarge");
    }

    // 2x 1B OP_RETURN -> invalid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/false)};
        tx.vout.emplace_back(0, MakeOpReturnScript(1));
        tx.vout.emplace_back(0, MakeOpReturnScript(1));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK(state.GetResult() == TxValidationResult::TX_CONSENSUS);
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-txns-opreturn-count");
    }
}

BOOST_AUTO_TEST_CASE(opreturn_cap_coinbase)
{
    // 38B zero-value WC + 0/1/2 extra OP_RETURN (3B, 22B, 42B) -> valid
    for (const std::vector<size_t>& extras : std::vector<std::vector<size_t>>{{}, {3}, {22}, {42}, {3, 42}, {22, 42}}) {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/true)};
        tx.vout.emplace_back(0, MakeWitnessCommitmentScript(38));
        for (const size_t sz : extras) {
            tx.vout.emplace_back(0, MakeOpReturnScript(sz));
        }
        TxValidationState state;
        BOOST_CHECK(Consensus::CheckOpReturnCap(CTransaction(tx), state));
    }

    // 38B WC + 3 extra OP_RETURN -> invalid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/true)};
        tx.vout.emplace_back(0, MakeWitnessCommitmentScript(38));
        tx.vout.emplace_back(0, MakeOpReturnScript(3));
        tx.vout.emplace_back(0, MakeOpReturnScript(3));
        tx.vout.emplace_back(0, MakeOpReturnScript(3));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-txns-opreturn-count");
    }

    // 38B WC + 43B extra OP_RETURN -> invalid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/true)};
        tx.vout.emplace_back(0, MakeWitnessCommitmentScript(38));
        tx.vout.emplace_back(0, MakeOpReturnScript(43));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-txns-opreturn-toolarge");
    }

    // Padded / truncated WC (6B, 37B, 39B, 42B) -> must fail as invalid WC size!
    for (const size_t sz : {size_t{6}, size_t{37}, size_t{39}, size_t{42}}) {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/true)};
        tx.vout.emplace_back(0, MakeWitnessCommitmentScript(sz));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK(state.GetResult() == TxValidationResult::TX_CONSENSUS);
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-cb-witness-commitment-size");
    }

    // Non-zero value 38B WC -> invalid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/true)};
        tx.vout.emplace_back(1, MakeWitnessCommitmentScript(38));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-cb-witness-commitment-nonzero");
    }

    // Duplicate 38B WC -> invalid
    {
        CMutableTransaction tx{MakeBaseTx(/*coinbase=*/true)};
        tx.vout.emplace_back(0, MakeWitnessCommitmentScript(38));
        tx.vout.emplace_back(0, MakeWitnessCommitmentScript(38));
        TxValidationState state;
        BOOST_CHECK(!Consensus::CheckOpReturnCap(CTransaction(tx), state));
        BOOST_CHECK_EQUAL(state.GetRejectReason(), "bad-cb-witness-commitment-duplicate");
    }
}

BOOST_AUTO_TEST_SUITE_END()
