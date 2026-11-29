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
