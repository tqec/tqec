from collections import Counter

import pytest

from tqec.compile.blocks.cultivation.cultivation_circuit import CultivationCircuit
from tqec.plaquette.rpng import PauliBasis
from tqec.utils.enums import Orientation

# (orientation, mirrored): mirroring only applies to HORIZONTAL patches.
PLACEMENTS = [
    (Orientation.VERTICAL, False),
    (Orientation.HORIZONTAL, False),
    (Orientation.HORIZONTAL, True),
]


@pytest.mark.parametrize("orientation, mirrored", PLACEMENTS)
def test_observable_frame(orientation: Orientation, mirrored: bool) -> None:
    """Check the frame observable in the CultivationCircuit."""
    circuit = CultivationCircuit(orientation, mirrored, schedule_size=7)

    # The Pauli-frame is split between the corrections of the X and Z parts of the observable.
    assert circuit.observable_frame.keys() == {PauliBasis.X, PauliBasis.Z}
    for frame in circuit.observable_frame.values():
        assert frame
        for layer, measurements in frame.items():
            # Every measurement belongs to an existing layer, on a qubit used by that layer.
            assert measurements
            qubits = circuit.plaquettes[layer].circuit.qubits
            assert all(m.qubit in qubits and m.offset < 0 for m in measurements)


@pytest.mark.parametrize("orientation, mirrored", PLACEMENTS)
def test_observable_representative(orientation: Orientation, mirrored: bool) -> None:
    """Check the observable representative in the CultivationCircuit."""
    circuit = CultivationCircuit(orientation, mirrored, schedule_size=7)
    representative = circuit.observable_representative
    arm = CultivationCircuit.SOURCE_DISTANCE - 1

    # The number of components in the observable representative should be
    # X-components : SOURCE_DISTANCE - 1
    # Y-components : 1
    # Z-components : SOURCE_DISTANCE - 1
    assert Counter(representative.values()) == {
        PauliBasis.X: arm,
        PauliBasis.Y: 1,
        PauliBasis.Z: arm,
    }

    # Check how the X/Z-arm line up along the x/y-axis depending on the orientation.
    corner = next(q for q, basis in representative.items() if basis == PauliBasis.Y)
    for qubit, basis in representative.items():
        if (basis == PauliBasis.X) == (orientation == Orientation.HORIZONTAL):
            assert qubit.x == corner.x
        elif basis != PauliBasis.Y:
            assert qubit.y == corner.y
