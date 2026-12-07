import stim

from tqec.circuit.qubit import GridQubit
from tqec.circuit.qubit_map import QubitMap
from tqec.compile.observables.builder import Observable
from tqec.compile.tree.annotations import DetectorAnnotation
from tqec.plaquette.rpng import PauliBasis
from tqec.utils.coordinates import StimCoordinates


def test_observable_with_paulis_and_tag() -> None:
    q0, q1 = GridQubit(0, 0), GridQubit(2, 4)
    observable = Observable(1, [q0], [-3], {q0: PauliBasis.X, q1: PauliBasis.Y}, "msc:1")

    # Qubits are converted to their indices in the circuit.
    instruction = observable.to_instruction(QubitMap({5: q0, 8: q1}))
    assert stim.Circuit(str(instruction)) == stim.Circuit(
        "OBSERVABLE_INCLUDE[msc:1](1) rec[-3] X5 Y8"
    )


def test_detector_annotation_with_tag() -> None:
    annotation = DetectorAnnotation(StimCoordinates(1, 2, 0), [-2, -1], "msc:1,postselected")
    assert stim.Circuit(str(annotation.to_instruction())) == stim.Circuit(
        "DETECTOR[msc:1,postselected](1, 2, 0) rec[-2] rec[-1]"
    )
