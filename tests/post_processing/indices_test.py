import stim

from tqec.post_processing.indices import remap_qubit_indices


def test_remap_qubit_indices_preserves_inversion_paulis_tags_and_records() -> None:
    c_inv = stim.Circuit("QUBIT_COORDS(1, 0) 0\nQUBIT_COORDS(0, 0) 1\nM[ro] !0")
    assert remap_qubit_indices(c_inv) == stim.Circuit(
        "QUBIT_COORDS(1, 0) 1\nQUBIT_COORDS(0, 0) 0\nM[ro] !1"
    )

    c_mpp = stim.Circuit("QUBIT_COORDS(1, 0) 0\nQUBIT_COORDS(0, 0) 1\nMPP X0*!Z1\nDETECTOR rec[-1]")
    assert remap_qubit_indices(c_mpp) == stim.Circuit(
        "QUBIT_COORDS(1, 0) 1\nQUBIT_COORDS(0, 0) 0\nMPP X1*!Z0\nDETECTOR rec[-1]"
    )


def test_remap_qubit_indices_preserves_repeat_block_tag() -> None:
    circuit = stim.Circuit(
        "QUBIT_COORDS(1, 0) 0\nQUBIT_COORDS(0, 0) 1\nREPEAT[batch] 2 {\n    M[ro] !0\n}"
    )
    remapped = remap_qubit_indices(circuit)
    block = remapped[-1]
    assert isinstance(block, stim.CircuitRepeatBlock)
    # Circuit equality does not compare REPEAT block tags, so check the tag explicitly.
    assert block.tag == "batch"
    assert block.repeat_count == 2
    assert block.body_copy() == stim.Circuit("M[ro] !1")
