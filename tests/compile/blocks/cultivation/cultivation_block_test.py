import re

import pytest
import stim

from tqec.compile.compile import compile_block_graph
from tqec.compile.convention import (
    FIXED_BOUNDARY_CONVENTION,
    FIXED_BULK_CONVENTION,
    Convention,
    fixed_boundary_convention,
)
from tqec.compile.observables.abstract_observable import AbstractObservable
from tqec.computation.block_graph import BlockGraph
from tqec.utils.exceptions import TQECError
from tqec.utils.position import Position3D
from tqec.utils.scale import LinearFunction

CONVENTIONS = (
    FIXED_BULK_CONVENTION,
    FIXED_BOUNDARY_CONVENTION,
    fixed_boundary_convention(flipping=True),
)


def _capped_tower_graph(kind: str) -> BlockGraph:
    graph = BlockGraph("cultivation")
    tower, cap = Position3D(0, 0, 2), Position3D(0, 0, 3)
    graph.add_cube(tower, kind)
    graph.add_cube(cap, kind[:2] + "X")
    graph.add_pipe(tower, cap)
    return graph


def _generate(kind: str, convention: Convention, k: int) -> stim.Circuit:
    compiled = compile_block_graph(_capped_tower_graph(kind), convention, observables=None)
    return compiled.generate_stim_circuit(k=k, manhattan_radius=0)


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
def test_rejects_too_small_k(convention: Convention) -> None:
    with pytest.raises(TQECError, match="strictly larger target distance"):
        _generate("XZT", convention, k=2)


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
def test_shorter_blocks(convention: Convention) -> None:
    """Check that the cultivation is split according to the temporal height of the blocks."""
    compiled = compile_block_graph(
        _capped_tower_graph("XZT"),
        convention,
        observables=None,
        block_temporal_height=LinearFunction(2, -3),
    )
    assert compiled.generate_stim_circuit(k=4, manhattan_radius=0)


def test_layer_tree_requires_k() -> None:
    compiled = compile_block_graph(_capped_tower_graph("XZT"), observables=None)
    with pytest.raises(TQECError, match="A value of k is required"):
        compiled.to_layer_tree()


def _qubits(circuit: stim.Circuit, *names: str) -> set[int]:
    """Return the qubits targeted by the instructions with the given names."""
    return {
        target.value
        for instruction in circuit
        if isinstance(instruction, stim.CircuitInstruction) and instruction.name in names
        for target in instruction.targets_copy()
    }


def _y_observable(circuit: stim.Circuit, kind: str, k: int) -> stim.PauliString:
    # Identify the indices of ticks
    ticks = [m for m in range(len(circuit)) if circuit[m].name == "TICK"]

    # Separate the final round (containing the destructive measurements in the cap)
    lower_rounds, final_round = circuit[: ticks[-7]], circuit[ticks[-7] :]

    # Identify the data qubits to construct the Y-observable
    used = _qubits(final_round, "CX", "CZ")
    measured = _qubits(lower_rounds[ticks[-8] :], "M", "MX")

    # Identify the x and y coordinates of the data qubits
    coordinates = circuit.get_final_qubit_coordinates()
    data_qubits = {tuple(coordinates[q]): q for q in used - measured}
    xs, ys = sorted({x for x, _ in data_qubits}), sorted({y for _, y in data_qubits})
    # Ensure we have a d^2 grid of data qubits (d = 2*k + 1)
    assert len(data_qubits) == len(xs) * len(ys) == (2 * k + 1) ** 2

    # The Y-observable is the product of X and Z observables, crossing in the center of the patch.
    x_axis_wall, y_axis_wall = ("X", "Z") if kind == "XZT" else ("Z", "X")
    y_observable = stim.PauliString(circuit.num_qubits)
    for x in xs:
        y_observable[data_qubits[x, ys[k]]] = x_axis_wall
    for y in ys:
        y_observable[data_qubits[xs[k], y]] = y_axis_wall
    y_observable[data_qubits[xs[k], ys[k]]] = "Y"

    return y_observable


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
@pytest.mark.parametrize("k", [3, 4])
def test_logical_y_survives_expansion(convention: Convention, kind: str, k: int) -> None:
    """Check that the cultivation tower produces an eigenstate of logical-Y."""
    # Prepare a circuit with a single cultivation capped by a logical-X measurement.
    circuit = _generate(kind, convention, k).flattened()
    y_observable = _y_observable(circuit, kind, k)

    # Identify the indices of ticks
    ticks = [m for m in range(len(circuit)) if circuit[m].name == "TICK"]
    # Separate the lower rounds (excl. the destructive measurements of the final round)
    lower_rounds = circuit[: ticks[-7]]
    # Request Stim to simulate the lower_rounds of the circuit (excl. the destructive final round),
    simulator = stim.TableauSimulator()
    simulator.do(lower_rounds)

    # Ensure we have an eigenstate of the logical-Y.
    # n.b. the exact sign of the eigenstate depends on the byproducts of
    # - the lattice surgery inside the static cultivation circuit.
    # - the expansion layer in the top block of the tower.
    # (cfr. test_cultivation_frame_fixes_sign_of_logical_y)
    assert abs(simulator.peek_observable_expectation(y_observable)) == 1


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
@pytest.mark.parametrize("k", [3, 4])
def test_lattice_surgery_with_tower(convention: Convention, kind: str, k: int) -> None:
    """Check the circuit generation when the cultivation tower is involved in a lattice surgery."""
    graph = BlockGraph("cultivation w/ teleportation surgery")

    # Identify the wall colors
    dx, dy, pipe = (1, 0, "OZX") if kind == "XZT" else (0, 1, "ZOX")
    walls = kind[:2]

    # Prepare a logical qubit in the X-basis and measure it in the X-basis.
    for z, basis in enumerate("XZZZX"):
        graph.add_cube(Position3D(0, 0, z), walls + basis)
    for z in range(4):
        graph.add_pipe(Position3D(0, 0, z), Position3D(0, 0, z + 1))

    # Perform lattice surgery between the logical qubit and the cultivated qubit.
    tower, cap = Position3D(dx, dy, 2), Position3D(dx, dy, 3)
    graph.add_cube(tower, kind)
    graph.add_cube(cap, walls + "X")
    graph.add_pipe(tower, cap)
    graph.add_pipe(Position3D(0, 0, 3), cap, pipe)

    graph.validate()

    circuit = (
        compile_block_graph(graph, convention, observables=None)
        .generate_stim_circuit(k=k, manhattan_radius=0)
        .flattened()
    )
    y_observable = _y_observable(circuit, kind, k)

    # Identify the indices of ticks
    ticks = [m for m in range(len(circuit)) if circuit[m].name == "TICK"]
    # Separate the lower rounds (excl. the destructive measurements of the final round)
    lower_rounds = circuit[: ticks[-7]]
    # Request Stim to simulate the lower_rounds of the circuit (excl. the destructive final round),
    simulator = stim.TableauSimulator()
    simulator.do(lower_rounds)

    assert abs(simulator.peek_observable_expectation(y_observable)) == 1


def test_generates_crumble_url() -> None:
    compiled = compile_block_graph(_capped_tower_graph("XZT"), observables=None)
    assert compiled.generate_crumble_url(k=3, manhattan_radius=0, add_polygons=True)


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
@pytest.mark.parametrize("k", [3, 4])
def test_cultivation_frame_fixes_sign_of_logical_y(
    convention: Convention, kind: str, k: int
) -> None:
    """Check that the cultivation tower produces the +1 eigenstate of logical-Y, given its frame."""
    # Prepare a circuit with a single cultivation capped by a logical-X measurement.
    graph = _capped_tower_graph(kind)
    tower = next(cube for cube in graph.cubes if cube.is_cultivation_tower)
    compiled = compile_block_graph(graph, convention, observables=None)
    compiled._observables = [AbstractObservable(cultivation_towers=frozenset({tower}))]
    circuit = compiled.generate_stim_circuit(k=k, manhattan_radius=0).flattened()
    y_observable = _y_observable(circuit, kind, k)

    # Separate the final round (containing the destructive measurements in the cap)
    ticks = [m for m in range(len(circuit)) if circuit[m].name == "TICK"]
    lower_rounds = circuit[: ticks[-7]]

    # Append the Y-observable at the end of the cultivation (excl. final destructive round)
    lower_rounds.append("MPP", stim.target_combined_paulis(y_observable))
    lower_rounds.append("OBSERVABLE_INCLUDE", [stim.target_rec(-1)], 0)

    # Perform a sampling of the Y-observable with Stim.
    measurements = lower_rounds.compile_sampler().sample(1_000)
    converter = lower_rounds.compile_m2d_converter(skip_reference_sample=True)
    _, observables = converter.convert(measurements=measurements, separate_observables=True)

    # Exact sign of the eigenstate depends on the byproducts of
    # - the lattice surgery inside the static cultivation circuit.
    # - the expansion layer in the top block of the tower.
    # All eigenstates must be +1 with Pauli-frame correction included.
    assert not observables[:, 0].any()


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
def test_double_s_gate(convention: Convention, kind: str) -> None:
    """Check that a pair of cultivation towers acts like a logical-Z."""
    walls = kind[:2]
    dx, dy, pipe = (1, 0, "OZX") if kind == "XZT" else (0, 1, "ZOX")
    graph = BlockGraph("double S gate")

    # Prepare a logical qubit in the X-basis and measure it in the X-basis.
    for z, basis in enumerate("XZZZX"):
        graph.add_cube(Position3D(0, 0, z), walls + basis)
    for z in range(4):
        graph.add_pipe(Position3D(0, 0, z), Position3D(0, 0, z + 1))

    # Perform lattice surgery between the logical qubit and the two cultivated qubits.
    previous = Position3D(0, 0, 3)
    for i in (1, 2):
        tower, cap = Position3D(i * dx, i * dy, 2), Position3D(i * dx, i * dy, 3)
        graph.add_cube(tower, kind)
        graph.add_cube(cap, walls + "X")
        graph.add_pipe(tower, cap)
        graph.add_pipe(previous, cap, pipe)
        previous = cap

    graph.validate()

    compiled = compile_block_graph(graph, convention, observables="auto")
    circuit = compiled.generate_stim_circuit(k=3, manhattan_radius=0)

    # Generated circuit should contain the main X-observable, and one observable per tower.
    assert circuit.num_observables == 3

    # Perform a sampling of the main X-observable with Stim.
    measurements = circuit.compile_sampler().sample(1_000)
    converter = circuit.compile_m2d_converter(skip_reference_sample=True)
    _, observables = converter.convert(measurements=measurements, separate_observables=True)

    # Logical qubit prepared in the |+> state. Applying a pair of S-states gives Z|+> = |->.
    assert observables[:, 0].all()


@pytest.mark.parametrize("dz", [-2, 0, 3])
def test_observable_with_towers_at_the_bottom(dz: int) -> None:
    """Check the observable when the cultivation towers are the lowest part of the block graph."""
    graph = BlockGraph("double S gate")

    # Prepare a logical qubit in the X-basis at the same time as the top of the towers.
    for z, basis in enumerate("XZX"):
        graph.add_cube(Position3D(0, 0, z + dz), "XZ" + basis)
    for z in range(2):
        graph.add_pipe(Position3D(0, 0, z + dz), Position3D(0, 0, z + dz + 1))

    # Perform lattice surgery between the logical qubit and the two cultivated qubits.
    previous = Position3D(0, 0, dz + 1)
    for x in (1, 2):
        tower, cap = Position3D(x, 0, dz), Position3D(x, 0, dz + 1)
        graph.add_cube(tower, "XZT")
        graph.add_cube(cap, "XZX")
        graph.add_pipe(tower, cap)
        graph.add_pipe(previous, cap, "OZX")
        previous = cap

    compiled = compile_block_graph(graph, observables="auto")
    circuit = compiled.generate_stim_circuit(k=3, manhattan_radius=0)
    assert circuit.num_observables == 3

    measurements = circuit.compile_sampler().sample(1_000)
    converter = circuit.compile_m2d_converter(skip_reference_sample=True)
    _, observables = converter.convert(measurements=measurements, separate_observables=True)

    # The logical qubit goes from |+> to Z|+> = |->, hence an X-observable of 1 in every shot.
    assert observables[:, 0].all()


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
def test_crumble_url_tracks_observable(convention: Convention, kind: str) -> None:
    """Check that the Crumble URL contains the same observable as the generated circuit."""
    graph = _capped_tower_graph(kind)
    tower = next(cube for cube in graph.cubes if cube.is_cultivation_tower)
    compiled = compile_block_graph(graph, convention, observables=None)
    compiled._observables = [AbstractObservable(cultivation_towers=frozenset({tower}))]

    circuit = compiled.generate_stim_circuit(k=3, manhattan_radius=0)
    urls = (
        circuit.to_crumble_url(),
        compiled.generate_crumble_url(k=3, manhattan_radius=0, add_polygons=True),
    )

    # Extract the records of every OBSERVABLE_INCLUDE (abbreviated as OI by Crumble).
    expected, actual = (
        [sorted(re.findall(r"rec\[-\d+\]", oi)) for oi in re.findall(r"OI\(0\)[^;]*", url)]
        for url in urls
    )
    assert expected
    assert actual == expected
