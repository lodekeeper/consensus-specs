"""
Fork choice at the Gloas fork for a pre-Gloas block, whose execution payload is
part of the block.

pyspec has no fork choice store upgrade from Fulu, so these tests set
``GLOAS_FORK_EPOCH = 1``, which makes the genesis anchor and the blocks of epoch 0
pre-Gloas blocks. Like a block imported before the fork, these blocks have no
envelope and no payload timeliness or data availability votes in the store.

These blocks use Gloas types and are built by the Gloas state transition, which
treats the genesis anchor as an empty parent while fork choice now treats it as a
full pre-Gloas parent. The tests therefore check the fork choice view through the
spec functions directly, rather than emit fork choice vectors.
"""

from eth_consensus_specs.test.context import (
    spec_configured_state_test,
    with_phases,
)
from eth_consensus_specs.test.helpers.attestations import get_valid_attestation
from eth_consensus_specs.test.helpers.block import (
    build_empty_block_for_next_slot,
    sign_block,
)
from eth_consensus_specs.test.helpers.constants import GLOAS
from eth_consensus_specs.test.helpers.execution_payload import (
    commit_bid_to_execution_payload,
)
from eth_consensus_specs.test.helpers.fork_choice import (
    get_genesis_forkchoice_store_and_block,
    run_on_attestation,
    run_on_block,
)
from eth_consensus_specs.test.helpers.gossip import (
    get_seen,
    run_validate_gossip,
)
from eth_consensus_specs.test.helpers.state import (
    state_transition_and_sign_block,
    transition_to,
)

SAMPLE_PAYLOAD_ID = b"\x12" * 8


class CaptureEngine:
    def __init__(self):
        self.head_block_hash = None

    def notify_forkchoice_updated(
        self,
        head_block_hash,
        safe_block_hash,
        finalized_block_hash,
        payload_attributes,
        custody_columns,
    ):
        self.head_block_hash = head_block_hash
        return SAMPLE_PAYLOAD_ID


def first_gloas_slot(spec):
    return spec.compute_start_slot_at_epoch(spec.config.GLOAS_FORK_EPOCH)


def tick_to_slot(spec, store, slot):
    spec.on_tick(store, spec.compute_time_at_slot_ms(store.genesis_time_ms, slot))


def add_block(spec, store, state, block):
    signed_block = state_transition_and_sign_block(spec, state, block)
    tick_to_slot(spec, store, signed_block.message.slot)
    run_on_block(spec, store, signed_block)
    return signed_block.message.hash_tree_root(), signed_block.message


def setup_last_pre_gloas_block(spec, state):
    """
    Return a store whose head is a block at the last pre-Gloas slot, and the
    block's post-state.
    """
    store, _ = get_genesis_forkchoice_store_and_block(spec, state)
    tick_to_slot(spec, store, state.slot)

    transition_to(spec, state, first_gloas_slot(spec) - 2)
    block = build_empty_block_for_next_slot(spec, state)
    commit_bid_to_execution_payload(spec, state, block)
    block_root, _ = add_block(spec, store, state, block)

    for root, stored_block in store.blocks.items():
        if spec.compute_epoch_at_slot(stored_block.slot) < spec.config.GLOAS_FORK_EPOCH:
            store.payload_timeliness_vote.pop(root, None)
            store.payload_data_availability_vote.pop(root, None)
    return store, block_root, state


def build_vote_from_first_gloas_slot(spec, block_state, block_root, payload_index):
    state = block_state.copy()
    transition_to(spec, state, first_gloas_slot(spec))
    attestation = get_valid_attestation(
        spec, state, slot=state.slot, payload_index=payload_index, signed=True
    )
    assert attestation.data.beacon_block_root == block_root
    assert attestation.data.index == payload_index
    return attestation


def build_first_gloas_block(spec, state):
    """
    Build the first Gloas block on the payload of its pre-Gloas parent, which
    ``process_execution_payload_bid`` requires at the fork.
    """
    block = build_empty_block_for_next_slot(spec, state)
    assert block.slot == first_gloas_slot(spec)
    bid = block.body.signed_execution_payload_bid.message
    bid.parent_block_hash = state.latest_execution_payload_bid.block_hash
    block.body.parent_execution_requests = spec.ExecutionRequests()
    commit_bid_to_execution_payload(spec, state, block)
    return block


@with_phases([GLOAS])
@spec_configured_state_test({"GLOAS_FORK_EPOCH": 1}, activate_at_genesis=True)
def test_pre_gloas_head_has_only_full_variant(spec, state):
    """
    At the first Gloas slot, a pre-Gloas head's payload counts as verified, its
    only payload variant is full, and the proposer builds on it.
    """
    store, block_root, _ = setup_last_pre_gloas_block(spec, state)
    tick_to_slot(spec, store, first_gloas_slot(spec))

    assert spec.is_payload_verified(store, block_root)
    pending = spec.ForkChoiceNode(root=block_root, payload_status=spec.PAYLOAD_STATUS_PENDING)
    full = spec.ForkChoiceNode(root=block_root, payload_status=spec.PAYLOAD_STATUS_FULL)
    assert spec.get_node_children(store, pending) == [full]

    head = spec.get_head(store)
    assert head == full
    assert spec.should_build_on_full(store, head, first_gloas_slot(spec))
    assert spec.is_pre_gloas_block(store, block_root)


@with_phases([GLOAS])
@spec_configured_state_test({"GLOAS_FORK_EPOCH": 1}, activate_at_genesis=True)
def test_on_attestation_pre_gloas_block_full_vote(spec, state):
    """
    A vote from a Gloas slot with ``index = 1`` for a pre-Gloas block is valid
    and supports the block's full variant.
    """
    store, block_root, block_state = setup_last_pre_gloas_block(spec, state)
    attestation = build_vote_from_first_gloas_slot(spec, block_state, block_root, 1)
    tick_to_slot(spec, store, attestation.data.slot + 1)
    run_on_attestation(spec, store, attestation)

    full = spec.ForkChoiceNode(root=block_root, payload_status=spec.PAYLOAD_STATUS_FULL)
    attesting_indices = spec.get_attesting_indices(block_state, attestation)
    assert len(attesting_indices) > 0
    for index in attesting_indices:
        assert spec.get_supported_node(store, store.latest_messages[index]) == full


@with_phases([GLOAS])
@spec_configured_state_test({"GLOAS_FORK_EPOCH": 1}, activate_at_genesis=True)
def test_on_attestation_pre_gloas_block_empty_vote(spec, state):
    """
    A vote from a Gloas slot with ``index = 0`` for a pre-Gloas block is valid
    and supports the block's full variant, the only variant it has.
    """
    store, block_root, block_state = setup_last_pre_gloas_block(spec, state)
    attestation = build_vote_from_first_gloas_slot(spec, block_state, block_root, 0)
    tick_to_slot(spec, store, attestation.data.slot + 1)
    run_on_attestation(spec, store, attestation)

    full = spec.ForkChoiceNode(root=block_root, payload_status=spec.PAYLOAD_STATUS_FULL)
    attesting_indices = spec.get_attesting_indices(block_state, attestation)
    assert len(attesting_indices) > 0
    for index in attesting_indices:
        assert spec.get_supported_node(store, store.latest_messages[index]) == full


@with_phases([GLOAS])
@spec_configured_state_test({"GLOAS_FORK_EPOCH": 1}, activate_at_genesis=True)
def test_first_gloas_block_on_pre_gloas_parent(spec, state):
    """
    The first Gloas block builds on the full variant of its pre-Gloas parent and
    becomes the head.
    """
    store, _, block_state = setup_last_pre_gloas_block(spec, state)
    child_root, child = add_block(
        spec, store, block_state, build_first_gloas_block(spec, block_state)
    )

    assert spec.get_parent_payload_status(store, child) == spec.PAYLOAD_STATUS_FULL
    # The pre-Gloas parent's payload is not in the store, so the bid bounds the gas limit
    bid = child.body.signed_execution_payload_bid.message
    assert spec.get_max_payload_gas_limit(store, child) == bid.gas_limit
    assert spec.get_head(store).root == child_root


@with_phases([GLOAS])
@spec_configured_state_test({"GLOAS_FORK_EPOCH": 1}, activate_at_genesis=True)
def test_prepare_execution_payload_on_pre_gloas_head(spec, state):
    """
    The proposer of the first Gloas block builds on its pre-Gloas head's payload,
    with no parent execution requests.
    """
    store, _, block_state = setup_last_pre_gloas_block(spec, state)
    tick_to_slot(spec, store, first_gloas_slot(spec))
    proposal_state = block_state.copy()
    spec.process_slots(proposal_state, first_gloas_slot(spec))

    engine = CaptureEngine()
    payload_id = spec.prepare_execution_payload(
        store=store,
        head=spec.get_head(store),
        state=proposal_state,
        safe_block_hash=spec.Hash32(),
        finalized_block_hash=spec.Hash32(),
        suggested_fee_recipient=spec.ExecutionAddress(),
        target_gas_limit=spec.Uint64(60_000_000),
        execution_engine=engine,
    )

    assert payload_id == SAMPLE_PAYLOAD_ID
    assert engine.head_block_hash == proposal_state.latest_execution_payload_bid.block_hash


@with_phases([GLOAS])
@spec_configured_state_test({"GLOAS_FORK_EPOCH": 1}, activate_at_genesis=True)
def test_gossip_first_gloas_block_wrong_parent_block_hash(spec, state):
    """
    Block gossip rejects a first Gloas block whose bid does not build on the
    execution head of its pre-Gloas parent, even though the parent counts as full.
    """
    store, block_root, block_state = setup_last_pre_gloas_block(spec, state)

    block = build_empty_block_for_next_slot(spec, block_state.copy())
    assert block.parent_root == block_root
    block.body.signed_execution_payload_bid.message.parent_block_hash = spec.Hash32(b"\x55" * 32)
    signed_block = sign_block(spec, block_state.copy(), block, proposer_index=block.proposer_index)
    assert spec.is_parent_node_full(store, block)

    current_time_ms = spec.compute_time_at_slot_ms(store.genesis_time_ms, block.slot) + 500
    tick_to_slot(spec, store, block.slot)
    result, reason = run_validate_gossip(
        spec,
        seen=get_seen(spec),
        store=store,
        signed_beacon_block=signed_block,
        current_time_ms=current_time_ms,
    )
    assert result == "reject"
    assert reason == "bid does not build on the parent's execution head"
