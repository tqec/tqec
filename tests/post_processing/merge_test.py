import stim

from tqec.post_processing.merge import merge_adjacent_moments


def test_empty() -> None:
    assert merge_adjacent_moments(stim.Circuit()) == stim.Circuit()


def test_no_merge_possible() -> None:
    assert merge_adjacent_moments(stim.Circuit("H 0")) == stim.Circuit("H 0")
    assert merge_adjacent_moments(stim.Circuit("H 0\nTICK\nH 0")) == stim.Circuit("H 0\nTICK\nH 0")
    assert merge_adjacent_moments(stim.Circuit("H 0\nTICK\nCX 0 1\nTICK\nH 1")) == stim.Circuit(
        "H 0\nTICK\nCX 0 1\nTICK\nH 1"
    )


def test_merge_possible() -> None:
    assert merge_adjacent_moments(stim.Circuit("H 0\nTICK\nH 1")) == stim.Circuit("H 0 1")
    assert merge_adjacent_moments(stim.Circuit("CX 0 1\nTICK\nH 3\nTICK\nCX 2 4")) == stim.Circuit(
        "CX 0 1 2 4\nH 3"
    )


def test_merge_repeat_simple() -> None:
    assert merge_adjacent_moments(
        stim.Circuit(
            """\
REPEAT 3 {
    TICK
    H 0
    TICK
    CX 0 1
    TICK
    H 1
}"""
        )
    ) == stim.Circuit(
        """\
H 0
TICK
CX 0 1
REPEAT 2 {
    TICK
    H 0 1
    TICK
    CX 0 1
}
TICK
H 1
"""
    )


def test_merge_adjacent_moments_preserves_measurement_record_order() -> None:
    c = stim.Circuit(
        "R 0 2\nTICK\nX_ERROR(0.01) 2\nM 2\nTICK\nX_ERROR(0.02) 0\nM 0\n"
        "DETECTOR rec[-1]\nOBSERVABLE_INCLUDE(0) rec[-2]"
    )
    out = merge_adjacent_moments(c)
    assert out.detector_error_model() == c.detector_error_model()
    assert out.num_ticks < c.num_ticks

    interleaved = stim.Circuit(
        "R 0 2\nTICK\nX_ERROR(0.01) 2\nM 2\nDETECTOR rec[-1]\nTICK\n"
        "X_ERROR(0.02) 0\nM 0\nOBSERVABLE_INCLUDE(0) rec[-1]"
    )
    out_interleaved = merge_adjacent_moments(interleaved)
    assert out_interleaved.detector_error_model() == interleaved.detector_error_model()
    assert out_interleaved.num_ticks < interleaved.num_ticks


def test_merge_adjacent_moments_preserves_noise_order() -> None:
    c = stim.Circuit(
        "RX 0 1\nTICK\nH 0\nX_ERROR(0.01) 0\nTICK\nZ_ERROR(0.02) 1\nH 1\n"
        "TICK\nM 0 1\nDETECTOR rec[-2]\nOBSERVABLE_INCLUDE(0) rec[-1]"
    )
    out = merge_adjacent_moments(c)
    assert out.detector_error_model() == c.detector_error_model()


def test_merge_adjacent_moments_keeps_classical_feedback_after_measurement() -> None:
    c = stim.Circuit("R 0 1\nTICK\nM 0\nTICK\nCX rec[-1] 1")
    assert merge_adjacent_moments(c) == c


def test_merge_adjacent_moments_repeat_edge_cases() -> None:
    rep = stim.Circuit("REPEAT 2 {\nH 0\nTICK\nX 0\n}\nTICK\nH 1")
    out_rep = merge_adjacent_moments(rep)
    assert [i for i in out_rep.flattened() if i.name != "TICK"] == [
        i for i in rep.flattened() if i.name != "TICK"
    ]

    adjacent_reps = stim.Circuit(
        "REPEAT 2 {\nH 0\nTICK\nX 0\n}\nTICK\nREPEAT 2 {\nH 1\nTICK\nX 1\n}"
    )
    out_adj = merge_adjacent_moments(adjacent_reps)
    assert [i for i in out_adj.flattened() if i.name != "TICK"] == [
        i for i in adjacent_reps.flattened() if i.name != "TICK"
    ]

    single_m = stim.Circuit("H 1\nTICK\nREPEAT 2 {\nH 0\n}")
    assert merge_adjacent_moments(single_m) == stim.Circuit("H 1\nREPEAT 2 {\n    TICK\n    H 0\n}")


def test_merge_adjacent_moments_repeat_boundary_classical_feedback() -> None:
    c = stim.Circuit(
        "R 0 1\nTICK\nM 0\n"
        "REPEAT 2 {\n"
        "    TICK\n"
        "    CX rec[-1] 1\n"
        "    TICK\n"
        "    H 0 1\n"
        "    TICK\n"
        "    M 0\n"
        "}"
    )
    assert merge_adjacent_moments(c) == c
