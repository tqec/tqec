import pytest
import stim

from tqec.compile.compile import compile_block_graph
from tqec.compile.convention import (
    FIXED_BOUNDARY_CONVENTION,
    FIXED_BULK_CONVENTION,
    Convention,
    fixed_boundary_convention,
)
from tqec.computation.block_graph import BlockGraph
from tqec.utils.exceptions import TQECError
from tqec.utils.position import Position3D
from tqec.utils.scale import LinearFunction

CONVENTIONS = (
    FIXED_BULK_CONVENTION,
    FIXED_BOUNDARY_CONVENTION,
    fixed_boundary_convention(flipping=True),
)


def _tower(kind: str) -> BlockGraph:
    graph = BlockGraph("cultivation")
    tower, cap = Position3D(0, 0, 2), Position3D(0, 0, 3)
    graph.add_cube(tower, kind)
    graph.add_cube(cap, kind[:2] + "X")
    graph.add_pipe(tower, cap)
    return graph


def _generate(kind: str, convention: Convention, k: int) -> stim.Circuit:
    compiled = compile_block_graph(_tower(kind), convention, observables=None)
    return compiled.generate_stim_circuit(k=k, manhattan_radius=0)


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
def test_rejects_too_small_k(convention: Convention) -> None:
    with pytest.raises(TQECError, match="two blocks only hold 10 at k=2"):
        _generate("XZT", convention, k=2)


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
def test_shorter_blocks(convention: Convention) -> None:
    """Check that the cultivation is split according to the temporal height of the blocks."""
    compiled = compile_block_graph(
        _tower("XZT"),
        convention,
        observables=None,
        block_temporal_height=LinearFunction(2, -3),
    )
    assert compiled.generate_stim_circuit(k=4, manhattan_radius=0)


def test_layer_tree_requires_k() -> None:
    compiled = compile_block_graph(_tower("XZT"), observables=None)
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


def _y_observable_expectation(circuit: stim.Circuit, kind: str, k: int) -> float:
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

    # Request Stim to simulate the circuit, ensuring we have an eigenstate of the logical-Y.
    simulator = stim.TableauSimulator()
    simulator.do(lower_rounds)
    return simulator.peek_observable_expectation(y_observable)


@pytest.mark.parametrize("convention", CONVENTIONS, ids=str)
@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
@pytest.mark.parametrize("k", [3, 4])
def test_logical_y_survives_expansion(convention: Convention, kind: str, k: int) -> None:
    """Check that the cultivation tower produces an eigenstate of logical-Y."""
    # Prepare a circuit with a single cultivation capped by a logical-X measurement.
    circuit = _generate(kind, convention, k).flattened()

    # Exact sign of the eigenstate depends on the byproducts of
    # - the lattice surgery inside the static cultivation circuit.
    # - the expansion layer in the top block of the tower.
    # (cfr. observable-tracking)
    assert abs(_y_observable_expectation(circuit, kind, k)) == 1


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

    assert abs(_y_observable_expectation(circuit, kind, k)) == 1


def test_generates_crumble_url() -> None:
    compiled = compile_block_graph(_tower("XZT"), observables=None)
    assert compiled.generate_crumble_url(k=3, manhattan_radius=0, add_polygons=True)
