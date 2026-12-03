import pytest
import stim

from tqec.post_processing.surface_code_layout import (
    StabilizerCheck,
    SurfaceCodeLayout,
    surface_code_memory_layout,
)
from tqec.utils.exceptions import TQECError

_D3_DATA_QUBITS = frozenset((float(x), float(y)) for x in (1, 3, 5) for y in (1, 3, 5))


def _check(basis: str, *support: tuple[int, int]) -> StabilizerCheck:
    return StabilizerCheck(basis, frozenset((float(x), float(y)) for x, y in support))


# Each check acts on its diagonal data neighbours. X measure qubits have an H before the first CX.
_D3_CHECKS = {
    (0.0, 4.0): _check("Z", (1, 3), (1, 5)),
    (2.0, 0.0): _check("X", (1, 1), (3, 1)),
    (2.0, 2.0): _check("Z", (1, 1), (1, 3), (3, 1), (3, 3)),
    (2.0, 4.0): _check("X", (1, 3), (1, 5), (3, 3), (3, 5)),
    (4.0, 2.0): _check("X", (3, 1), (3, 3), (5, 1), (5, 3)),
    (4.0, 4.0): _check("Z", (3, 3), (3, 5), (5, 3), (5, 5)),
    (4.0, 6.0): _check("X", (3, 5), (5, 5)),
    (6.0, 2.0): _check("Z", (5, 1), (5, 3)),
}


@pytest.mark.parametrize("basis", ["x", "z"])
def test_exact_layout_of_the_distance_three_stim_rotated_memory(basis: str) -> None:
    circuit = stim.Circuit.generated(f"surface_code:rotated_memory_{basis}", distance=3, rounds=2)
    layout = surface_code_memory_layout(circuit)
    assert layout == SurfaceCodeLayout(data_qubits=_D3_DATA_QUBITS, checks=_D3_CHECKS)
    data, checks = layout
    assert data == layout.data_qubits
    assert checks == layout.checks


@pytest.mark.parametrize("basis", ["x", "z"])
def test_layout_of_the_stim_rotated_memory(basis: str) -> None:
    circuit = stim.Circuit.generated(f"surface_code:rotated_memory_{basis}", distance=3, rounds=2)
    data, checks = surface_code_memory_layout(circuit)
    assert len(data) == 9
    assert len(checks) == 8
    assert {c.basis for c in checks.values()} == {"X", "Z"}
    assert all(len(c.support) in (2, 4) for c in checks.values())


_VALID = """
    QUBIT_COORDS(0, 0) 0
    QUBIT_COORDS(1, 0) 1
    R 0 1
    {first_round}
    MR 1
    MR 1
    M 0
"""


def _circuit(first_round: str = "CX 1 0", header: str = "") -> stim.Circuit:
    return stim.Circuit(header + _VALID.format(first_round=first_round))


@pytest.mark.parametrize(
    ("first_round", "basis"), [("CX 1 0", "X"), ("CX 0 1", "Z"), ("CZ 1 0", "Z"), ("CZ 0 1", "Z")]
)
def test_valid_minimal_circuit(first_round: str, basis: str) -> None:
    data, checks = surface_code_memory_layout(_circuit(first_round))
    assert data == {(0.0, 0.0)}
    assert checks == {(1.0, 0.0): StabilizerCheck(basis, frozenset({(0.0, 0.0)}))}


@pytest.mark.parametrize(
    ("circuit", "message"),
    [
        pytest.param(
            stim.Circuit("QUBIT_COORDS(0, 0) 0\nR 0 2\nCX 0 2\nMR 2\nMR 2\nM 0"),
            "have no QUBIT_COORDS",
            id="missing-coords",
        ),
        pytest.param(
            stim.Circuit("QUBIT_COORDS(0) 0\nQUBIT_COORDS(1, 0) 1\nCX 1 0\nMR 1\nMR 1\nM 0"),
            "fewer than two coordinates",
            id="one-coordinate",
        ),
        pytest.param(
            stim.Circuit(
                "QUBIT_COORDS(0, 0, 0) 0\nQUBIT_COORDS(0, 0, 1) 1\nCX 1 0\nMR 1\nMR 1\nM 0"
            ),
            "share the same",
            id="duplicate-xy",
        ),
        pytest.param(
            stim.Circuit("QUBIT_COORDS(0, 0) 0\nQUBIT_COORDS(1, 0) 1\nCX 1 0\nMR 1\nM 0"),
            "at least two rounds",
            id="single-round",
        ),
        pytest.param(_circuit("CY 1 0"), "only CX or CZ", id="other-gate"),
        pytest.param(_circuit("SWAP 1 0"), "only CX or CZ", id="swap"),
        pytest.param(
            stim.Circuit(
                "QUBIT_COORDS(0, 0) 0\nQUBIT_COORDS(1, 0) 1\nQUBIT_COORDS(2, 0) 2\n"
                "CX 1 0 0 2\nMR 1\nMR 1\nM 0 2"
            ),
            "one data qubit and one measure qubit",
            id="neither-is-measure-qubit",
        ),
        pytest.param(
            stim.Circuit("QUBIT_COORDS(0, 0) 0\nQUBIT_COORDS(1, 0) 1\nR 0 1\nCX 1 0\nMR 1\nMR 1"),
            "one data qubit and one measure qubit",
            id="unmeasured-data-qubit",
        ),
        pytest.param(_circuit("CX 1 0\nCX rec[-1] 0"), "non-qubit target", id="feedback-target"),
        pytest.param(_circuit("CX 1 0\nTICK\nCX 1 0"), "more than one", id="repeated-pair"),
        pytest.param(_circuit("CX 1 0\nCZ 0 1"), "more than one", id="repeated-pair-cz"),
    ],
)
def test_layout_errors(circuit: stim.Circuit, message: str) -> None:
    with pytest.raises(TQECError, match=message):
        surface_code_memory_layout(circuit)


def test_unused_qubits_are_ignored() -> None:
    header = "QUBIT_COORDS(5) 98\nQUBIT_COORDS(0, 0) 99\n"
    assert surface_code_memory_layout(_circuit(header=header)) == surface_code_memory_layout(
        _circuit()
    )


def _rotated_memory_x_with(inserted: str) -> stim.Circuit:
    """Return the d=3 rotated X memory with ``inserted`` placed before its first ``CX``."""
    text = str(stim.Circuit.generated("surface_code:rotated_memory_x", distance=3, rounds=2))
    first_cx = text.index("\nCX ") + 1
    return stim.Circuit(text[:first_cx] + inserted + text[first_cx:])


def test_repeated_pair_in_the_first_round_is_rejected() -> None:
    circuit = _rotated_memory_x_with("CX 1 14\nTICK\nCX 1 14\nTICK\n")
    with pytest.raises(TQECError, match="Measure qubit 14 and data qubit 1"):
        surface_code_memory_layout(circuit)


def test_single_inserted_gate_is_read() -> None:
    circuit = _rotated_memory_x_with("CX 1 14\nTICK\n")
    coords = circuit.get_final_qubit_coordinates()
    _, checks = surface_code_memory_layout(circuit)
    assert checks[(coords[14][0], coords[14][1])].support == {(1.0, 1.0), (1.0, 3.0), (1.0, 5.0)}
