from collections import Counter

import pytest
import stim

from tests.compile.blocks.cultivation.cultivation_block_test import (
    CONVENTIONS,
    _capped_tower_graph,
)
from tqec.compile.blocks.cultivation.cultivation_circuit import CultivationCircuit
from tqec.compile.compile import compile_block_graph
from tqec.compile.convention import Convention
from tqec.computation.block_graph import BlockGraph
from tqec.utils.enums import Orientation
from tqec.utils.noise_model import NoiseModel
from tqec.utils.position import Direction3D, Position3D


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
def test_noiseless_detectors(convention: Convention, kind: str) -> None:
    """Check that the detectors are deterministic and all equal to 0 in the noiseless case."""
    compiled = compile_block_graph(_capped_tower_graph(kind), convention, observables=None)
    circuit = compiled.generate_stim_circuit(k=3, database_path=None)

    # Stim raises an error if any detector or observable is not deterministic.
    circuit.detector_error_model()

    # All detectors must be 0 in every shot.
    measurements = circuit.compile_sampler().sample(1_000)
    converter = circuit.compile_m2d_converter(skip_reference_sample=True)
    detectors, _ = converter.convert(measurements=measurements, separate_observables=True)
    assert not detectors.any()


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
@pytest.mark.parametrize("k", [3, 4])
def test_observable_of_tower(convention: Convention, kind: str, k: int) -> None:
    """Check that the observable cultivated by the tower always measures as 0."""
    compiled = compile_block_graph(_capped_tower_graph(kind), convention, observables=None)
    circuit = compiled.generate_stim_circuit(k=k, manhattan_radius=0).flattened()

    # Locate the observable inside the tower (incl. the Paulis of its representative)
    final_index, targets = next(
        (index, instruction.targets_copy())
        for index, instruction in ((i, circuit[i]) for i in range(len(circuit)))
        if isinstance(instruction, stim.CircuitInstruction)
        and instruction.name == "OBSERVABLE_INCLUDE"
        and any(not target.is_measurement_record_target for target in instruction.targets_copy())
    )
    records = [target for target in targets if target.is_measurement_record_target]
    paulis = [target for target in targets if not target.is_measurement_record_target]

    # Keep the lower part of the tower (excl. its final moment), append an MPP observable.
    lower_part = circuit[:final_index]
    lower_part.append("OBSERVABLE_INCLUDE", records, 0)
    lower_part.append("MPP", stim.target_combined_paulis(paulis))
    lower_part.append("OBSERVABLE_INCLUDE", [stim.target_rec(-1)], 0)

    # Sample the lower part of the tower
    measurements = lower_part.compile_sampler().sample(1_000)
    converter = lower_part.compile_m2d_converter(skip_reference_sample=True)
    _, observables = converter.convert(measurements=measurements, separate_observables=True)
    assert observables.shape[1] == 1
    assert not observables.any()


@pytest.mark.slow
@pytest.mark.timeout(120)
def test_fault_distance_of_double_s_gate() -> None:
    """Check that the shortest graphlike logical error consists of 3 faults."""
    graph = BlockGraph("double S gate")

    # Prepare a logical qubit in the X-basis and measure it in the X-basis.
    for z, basis in enumerate("XZX", start=2):
        graph.add_cube(Position3D(0, 0, z), "XZ" + basis)
    for z in (2, 3):
        graph.add_pipe(Position3D(0, 0, z), Position3D(0, 0, z + 1))

    # Perform lattice surgery between the logical qubit and the two cultivated qubits.
    previous = Position3D(0, 0, 3)
    for x in (1, 2):
        tower, cap = Position3D(x, 0, 2), Position3D(x, 0, 3)
        graph.add_cube(tower, "XZT")
        graph.add_cube(cap, "XZX")
        graph.add_pipe(tower, cap)
        graph.add_pipe(previous, cap, "OZX")
        previous = cap

    compiled = compile_block_graph(graph, observables="auto")
    circuit = compiled.generate_stim_circuit(
        k=3, noise_model=NoiseModel.uniform_depolarizing(1e-3), database_path=None
    )

    # Ignore the observables cultivated in the towers: being annotated in the middle of the circuit,
    # a fault right before and another right after are enough to flip them undetected.
    main = stim.Circuit()
    for instruction in circuit.flattened():
        if instruction.name != "OBSERVABLE_INCLUDE" or not instruction.tag.startswith("msc:"):
            main.append(instruction)
    assert main.num_observables == 1

    errors = main.shortest_graphlike_error(ignore_ungraphlike_errors=True)
    assert len(errors) == 3


@pytest.mark.parametrize(
    "towers",
    [
        pytest.param({Position3D(2, 0, 2): "XZT", Position3D(0, 0, 2): "XZT"}, id="side by side"),
        pytest.param({Position3D(0, 0, 6): "XZT", Position3D(0, 0, 2): "XZT"}, id="same spot"),
        pytest.param(
            {Position3D(0, 0, 6): "ZXT", Position3D(0, 0, 2): "XZT"},
            id="same spot, other orientation",
        ),
    ],
)
def test_tags_of_towers(towers: dict[Position3D, str]) -> None:
    """Check that the detectors and observables of each cultivation tower have their own tag."""
    # Two separate cultivation towers, added in the reverse order of their positions.
    graph = BlockGraph("two towers")
    for tower, kind in towers.items():
        cap = tower.shift_in_direction(Direction3D.Z, 1)
        graph.add_cube(tower, kind)
        graph.add_cube(cap, kind[:2] + "X")
        graph.add_pipe(tower, cap)
    compiled = compile_block_graph(graph, observables=None)
    circuit = compiled.generate_stim_circuit(k=3, database_path=None).flattened()

    instructions = [i for i in circuit if isinstance(i, stim.CircuitInstruction)]
    detectors = Counter(i.tag for i in instructions if i.name == "DETECTOR")
    observables = {
        (i.tag, *i.gate_args_copy()) for i in instructions if i.name == "OBSERVABLE_INCLUDE"
    }

    # The CultivationTower are numbered from 1.
    # Without a main observable, the cultivated observables are numbered from 0.
    assert observables == {("msc:1", 0), ("msc:2", 1)}

    # The two towers include all the detectors from the static circuit and some for the gap.
    static = Counter(tag for _, tag in CultivationCircuit(Orientation.VERTICAL, False, 7).detectors)
    for tower_tag in ("msc:1", "msc:2"):
        assert all(detectors[f"{tower_tag},{tag}"] == count for tag, count in static.items())
        assert detectors[f"{tower_tag},complementary-gap"] > 0
