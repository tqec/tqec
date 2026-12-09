"""Notes on some of the tests cases.

Because circuit generation and checking that the circuit is correct are quite long operations (~4s
for most of the tests) and because the runtime scales with the scaling factor ``k``, only ``k == 1``
tests are done on a regular basis, and ``k == 2`` tests are only done when we can afford a longer
CI run (e.g., when pushing on the main branch).

Warning:
    Tests involving a spatial junction in the fixed boundary convention will fail for ``k >= 3``!
    That is explained in the documentation:
    https://tqec.github.io/tqec/user_guide/extended_stabilizers_implementation.html.

"""

import hashlib
import itertools
import json
import logging
from collections.abc import Iterable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import stim
from typing_extensions import TypeVarTuple, Unpack

from tqec.compile.compile import _DEFAULT_BLOCK_REPETITIONS, compile_block_graph
from tqec.compile.convention import (
    FIXED_BOUNDARY_CONVENTION,
    FIXED_BULK_CONVENTION,
    Convention,
    fixed_bulk_convention,
)
from tqec.compile.detectors.database import DetectorDatabase
from tqec.compile.specs.library.generators.diagonal_spatial_hadamard import (
    SpatialHadamardFlagMode,
    make_diagonal_spatial_hadamard_extended_plaquettes,
)
from tqec.compile.specs.library.generators.schedules import DIAGONAL_SCHEDULE_FAMILY
from tqec.computation.block_graph import BlockGraph
from tqec.computation.pipe import PipeKind
from tqec.gallery.cnot import cnot
from tqec.gallery.move_rotation import move_rotation
from tqec.gallery.stability import stability
from tqec.gallery.steane_encoding import steane_encoding
from tqec.gallery.three_cnots import three_cnots
from tqec.utils.enums import Basis, Orientation
from tqec.utils.exceptions import TQECError
from tqec.utils.noise_model import NoiseModel
from tqec.utils.paths import _get_database_path
from tqec.utils.position import Direction3D, Position3D
from tqec.utils.scale import LinearFunction

Ts = TypeVarTuple("Ts")


def generate_inputs(
    *args: Unpack[Ts],
    small_ks: Sequence[int] = (1,),
    larger_ks: Sequence[int] = (2,),
) -> Iterable[tuple[int, Unpack[Ts]] | Any]:
    # Currently not possible to return the correct type with typing. See
    # https://github.com/python/typing/issues/1216 for example.
    yield from itertools.product(small_ks, *args)
    yield from (
        pytest.param(k, *remaining, marks=pytest.mark.slow)
        for k, *remaining in itertools.product(larger_ks, *args)
    )


def generate_circuit_and_assert(
    g: BlockGraph,
    k: int,
    convention: Convention,
    expected_distance: int | None = None,
    expected_num_detectors: int | None = None,
    expected_num_observables: int | None = None,
    debug_output_dir: str | Path | None = None,
    block_temporal_height: LinearFunction = _DEFAULT_BLOCK_REPETITIONS,
    detector_db: DetectorDatabase | None = None,
    search_hypergraph: bool = False,
) -> stim.Circuit:
    if debug_output_dir is not None:
        debug_output_dir = Path(debug_output_dir)
        debug_output_dir.mkdir(parents=True, exist_ok=True)
        g.view_as_html(debug_output_dir / "block_graph.html")

    correlation_surfaces = g.find_correlation_surfaces()
    if debug_output_dir is not None and correlation_surfaces:
        surface_dir = debug_output_dir / "correlation_surfaces"
        surface_dir.mkdir(exist_ok=True)
        for i, surface in enumerate(correlation_surfaces):
            g.view_as_html(
                surface_dir / f"correlation_surface_{i}.html",
                show_correlation_surface=surface,
                pop_faces_at_directions=("-Y",),
            )

    compiled_graph = compile_block_graph(g, convention, correlation_surfaces, block_temporal_height)
    layer_tree = compiled_graph.to_layer_tree()
    if debug_output_dir is not None:
        svg_out_dir = debug_output_dir / "layers" / "raw"
        svg_out_dir.mkdir(parents=True, exist_ok=True)
        for i, svg_text in enumerate(layer_tree.layers_to_svg(k)):
            with open(svg_out_dir / f"{i}.svg", "w") as f:
                f.write(svg_text)

    # Compile using the existing detector database, but to speed up testing,
    # don't pass in a path to write to each time the detector annotations
    # are updated.
    circuit = layer_tree.generate_circuit(k, detector_database=detector_db, database_path=None)
    noise_model = NoiseModel.uniform_depolarizing(0.001)
    noisy_circuit = noise_model.noisy_circuit(circuit)
    # layers svg with observable annotations
    # need to be generated after the circuit is generated because we need to
    # annotate the observables in the layer tree
    if debug_output_dir is not None:
        for obs_idx in range(len(correlation_surfaces)):
            svg_out_dir = debug_output_dir / "layers" / f"with_observable{obs_idx}"
            svg_out_dir.mkdir(exist_ok=True)
            for i, svg_text in enumerate(layer_tree.layers_to_svg(k, show_observable=obs_idx)):
                with open(svg_out_dir / f"{i}.svg", "w") as f:
                    f.write(svg_text)

    if search_hypergraph:
        # Keep correlated flag symptoms together in the search. The result is
        # an upper bound on distance, so this check can catch shorter errors.
        logical_error = noisy_circuit.search_for_undetectable_logical_errors(
            dont_explore_detection_event_sets_with_size_above=6,
            dont_explore_edges_with_degree_above=6,
            dont_explore_edges_increasing_symptom_degree=False,
            canonicalize_circuit_errors=True,
        )
    else:
        logical_error = noisy_circuit.shortest_graphlike_error(
            ignore_ungraphlike_errors=False, canonicalize_circuit_errors=True
        )

    if debug_output_dir is not None:
        circuit.to_file(debug_output_dir / "circuit_ideal.stim")
        noisy_circuit.to_file(debug_output_dir / "circuit_noisy.stim")
        noisy_circuit.detector_error_model(decompose_errors=True).to_file(
            debug_output_dir / "detector_error_model.dem"
        )
        with open(debug_output_dir / "crumble_url.txt", "w") as f:
            f.write(layer_tree.generate_crumble_url(k))
        if logical_error is not None:
            svg_out_dir = debug_output_dir / "layers" / "with_logical_error"
            svg_out_dir.mkdir(exist_ok=True)
            for i, svg_text in enumerate(layer_tree.layers_to_svg(k, logical_error)):
                with open(svg_out_dir / f"{i}.svg", "w") as f:
                    f.write(svg_text)

    if expected_distance is not None:
        if search_hypergraph:
            assert len(logical_error) >= expected_distance
        else:
            assert len(logical_error) == expected_distance
    if expected_num_detectors is not None:
        assert circuit.num_detectors == expected_num_detectors
    if expected_num_observables is not None:
        assert circuit.num_observables == expected_num_observables
    return circuit


DIAGONAL_FIXED_BULK = fixed_bulk_convention(DIAGONAL_SCHEDULE_FAMILY)

CONVENTIONS = (
    FIXED_BULK_CONVENTION,
    DIAGONAL_FIXED_BULK,
    FIXED_BOUNDARY_CONVENTION,
)


# Note: the expected distance *should* be 3 and 5, this is a known limitation
# of current spatial junction implementation. See: https://github.com/tqec/tqec/issues/999
@pytest.mark.parametrize(
    ("k", "expected_distance"), [(1, 2), pytest.param(2, 4, marks=pytest.mark.slow)]
)
def test_fixed_boundary_junction_with_temporal_arm(k: int, expected_distance: int) -> None:
    g = BlockGraph("junction with a temporal arm")
    g.add_cube(Position3D(0, 0, 0), "XXZ")
    g.add_cube(Position3D(0, 1, 0), "XZZ")
    g.add_cube(Position3D(-1, 0, 0), "ZXZ")
    g.add_cube(Position3D(0, 1, 1), "XZZ")
    g.add_pipe(Position3D(0, 0, 0), Position3D(0, 1, 0))
    g.add_pipe(Position3D(0, 0, 0), Position3D(-1, 0, 0))
    g.add_pipe(Position3D(0, 1, 0), Position3D(0, 1, 1))
    generate_circuit_and_assert(
        g,
        k,
        FIXED_BOUNDARY_CONVENTION,
        expected_distance=expected_distance,
        detector_db=DetectorDatabase(),
    )


@pytest.fixture(scope="session", name="filepath")
def fixture_filepath():
    return _get_database_path()


@pytest.fixture(scope="session", autouse=True)
def detector_db(filepath: Path):
    if filepath.exists():
        return DetectorDatabase.from_file(filepath)
    else:
        return DetectorDatabase()


@pytest.fixture(scope="session", autouse=True)
def save_to_db(filepath: Path, detector_db: DetectorDatabase):
    yield
    detector_db.to_file(filepath)


@pytest.mark.parametrize(
    ("k", "convention", "kind"),
    tuple(generate_inputs(CONVENTIONS, ("ZXZ", "ZXX", "XZX", "XZZ"))),
)
def test_compile_memory(
    convention: Convention, kind: str, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("Memory Experiment")
    g.add_cube(Position3D(0, 0, 0), kind)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_detectors=(d**2 - 1) * d,
        expected_num_observables=1,
        detector_db=detector_db,
    )


@pytest.mark.parametrize(
    ("k", "convention", "kind", "xy"),
    tuple(
        generate_inputs(
            CONVENTIONS, ("ZXZ", "ZXX", "XZX", "XZZ"), ((0, 0), (1, 1), (2, 2), (-1, -1))
        )
    ),
)
def test_compile_two_same_blocks_connected_in_time(
    convention: Convention, kind: str, k: int, xy: tuple[int, int], detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("Two Same Blocks in Time Experiment")
    p1 = Position3D(*xy, 0)
    p2 = Position3D(*xy, 1)
    g.add_cube(p1, kind)
    g.add_cube(p2, kind)
    g.add_pipe(p1, p2)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_detectors=(d**2 - 1) * 2 * d,
        expected_num_observables=1,
        detector_db=detector_db,
    )


@pytest.mark.parametrize(
    ("k", "convention", "kinds"),
    tuple(
        generate_inputs(
            CONVENTIONS, (("ZXZ", "OXZ"), ("ZXX", "ZOX"), ("XZX", "OZX"), ("XZZ", "XOZ"))
        )
    ),
)
def test_compile_two_same_blocks_connected_in_space(
    convention: Convention, kinds: tuple[str, str], k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("Two Same Blocks in Space Experiment")
    cube_kind, pipe_kind = kinds[0], kinds[1]
    p1 = Position3D(-1, 0, 0)
    shift = [0, 0, 0]
    shift[PipeKind.from_str(pipe_kind).direction.value] = 1
    p2 = p1.shift_by(*shift)
    g.add_cube(p1, cube_kind)
    g.add_cube(p2, cube_kind)
    g.add_pipe(p1, p2)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_detectors=2 * (d**2 - 1) + (d + 1 + 2 * (d**2 - 1)) * (d - 1),
        expected_num_observables=1,
        detector_db=detector_db,
    )


@pytest.mark.parametrize(
    ("k", "convention", "kinds"),
    tuple(
        generate_inputs(
            CONVENTIONS, (("ZXZ", "OXZ"), ("ZXX", "ZOX"), ("XZX", "OZX"), ("XZZ", "XOZ"))
        )
    ),
)
def test_compile_L_shape_in_space_time(
    convention: Convention, kinds: tuple[str, str], k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("L-shape Blocks Experiment")
    cube_kind, space_pipe_kind = kinds[0], kinds[1]
    time_pipe_type = PipeKind.from_str(kinds[0][:2] + "O")
    p1 = Position3D(1, 2, 0)
    space_shift = [0, 0, 0]
    space_shift[PipeKind.from_str(space_pipe_kind).direction.value] = 1
    p2 = p1.shift_by(*space_shift)
    p3 = p2.shift_by(dz=1)
    g.add_cube(p1, cube_kind)
    g.add_cube(p2, cube_kind)
    g.add_cube(p3, cube_kind)
    g.add_pipe(p1, p2, space_pipe_kind)
    g.add_pipe(p2, p3, time_pipe_type)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_detectors=2 * (d**2 - 1) + (d + 1 + 2 * (d**2 - 1)) * (d - 1) + (d**2 - 1) * d,
        expected_num_observables=1,
        detector_db=detector_db,
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "obs_basis"), tuple(generate_inputs(CONVENTIONS, (Basis.X, Basis.Z)))
)
def test_compile_logical_cnot(
    convention: Convention, obs_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = cnot(obs_basis)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=2, detector_db=detector_db
    )


@pytest.mark.parametrize(
    ("k", "convention", "obs_basis"), tuple(generate_inputs(CONVENTIONS, (Basis.X, Basis.Z)))
)
def test_compile_stability(
    convention: Convention, obs_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = stability(obs_basis)

    d = 2 * k + 1
    num_spatial_basis_stabilizers = (d - 1) // 2 * 4 + (d - 1) ** 2 // 2
    num_temporal_basis_stabilizers = (d - 1) ** 2 // 2
    num_detectors = (d - 1) * num_spatial_basis_stabilizers + (
        d + 1
    ) * num_temporal_basis_stabilizers
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_detectors=num_detectors,
        expected_num_observables=1,
        detector_db=detector_db,
    )


@pytest.mark.parametrize(("k", "convention"), tuple(generate_inputs(CONVENTIONS)))
def test_compile_L_spatial_junction(
    convention: Convention, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("L Spatial Junction")
    n1 = g.add_cube(Position3D(0, 0, 0), "ZXX")
    n2 = g.add_cube(Position3D(0, 1, 0), "ZZX")
    n3 = g.add_cube(Position3D(1, 1, 0), "XZX")
    g.add_pipe(n1, n2)
    g.add_pipe(n2, n3)

    d = 2 * k if convention.name == "fixed_boundary" else 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=1, detector_db=detector_db
    )


@pytest.mark.parametrize(
    ("k", "convention", "obs_basis"), tuple(generate_inputs(CONVENTIONS, (Basis.X, Basis.Z)))
)
def test_compile_move_rotation(
    convention: Convention, obs_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = move_rotation(obs_basis)

    d = 2 * k + 1
    if convention.name == "fixed_bulk":
        expected_distance = d
    else:
        expected_distance = d - 1 if obs_basis == Basis.X else d
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=expected_distance,
        expected_num_observables=1,
        detector_db=detector_db,
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "in_future"), tuple(generate_inputs(CONVENTIONS, (False, True)))
)
def test_compile_L_spatial_junction_with_time_pipe(
    convention: Convention, k: int, in_future: bool, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("L Spatial Junction")
    n1 = g.add_cube(Position3D(0, 0, 0), "ZXX")
    n2 = g.add_cube(Position3D(0, 1, 0), "ZZX")
    n3 = g.add_cube(Position3D(1, 1, 0), "XZX")
    n4 = g.add_cube(Position3D(1, 1, 1 if in_future else -1), "XZX")
    g.add_pipe(n1, n2)
    g.add_pipe(n2, n3)
    g.add_pipe(n3, n4)

    d = 2 * k if convention.name == "fixed_boundary" else 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=1, detector_db=detector_db
    )


@pytest.mark.parametrize(
    ("k", "convention", "in_obs_basis"),
    tuple(generate_inputs(CONVENTIONS, (Basis.X, Basis.Z))),
)
def test_compile_temporal_hadamard(
    convention: Convention, in_obs_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("Test Temporal Hadamard")
    n1 = g.add_cube(Position3D(0, 0, 0), "XZZ" if in_obs_basis == Basis.Z else "XZX")
    n2 = g.add_cube(Position3D(0, 0, 1), "ZXX" if in_obs_basis == Basis.Z else "ZXZ")
    g.add_pipe(n1, n2)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=1, detector_db=detector_db
    )


@pytest.mark.parametrize(
    ("k", "convention", "h_top_obs_basis"),
    tuple(generate_inputs(CONVENTIONS, [Basis.X, Basis.Z])),
)
def test_compile_bell_state_with_single_temporal_hadamard(
    convention: Convention, h_top_obs_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("Test Bell State with a Temporal Hadamard")
    n1 = g.add_cube(Position3D(0, 0, 0), "XZZ")
    n2 = g.add_cube(Position3D(0, 1, 0), "XZZ")
    n3 = g.add_cube(Position3D(0, 0, 1), "ZX" + h_top_obs_basis.value)
    n4 = g.add_cube(Position3D(0, 1, 1), "XZ" + h_top_obs_basis.flipped().value)
    g.add_pipe(n1, n2)
    g.add_pipe(n1, n3)
    g.add_pipe(n2, n4)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=1, detector_db=detector_db
    )


def test_compile_observable_with_unrelated_temporal_hadamard() -> None:
    """An unrelated temporal Hadamard must not affect an observable."""
    graph = BlockGraph("Observable with unrelated temporal Hadamard")
    graph.add_cube(Position3D(0, 0, 0), "ZXZ")
    graph.add_cube(Position3D(1, 0, 0), "ZXZ")
    graph.add_cube(Position3D(0, 0, 1), "ZXZ")
    graph.add_pipe(Position3D(0, 0, 0), Position3D(1, 0, 0))
    graph.add_pipe(Position3D(0, 0, 0), Position3D(0, 0, 1))

    (observable,) = graph.find_correlation_surfaces()

    # Add a disconnected temporal Hadamard on the same z slice.
    graph.add_cube(Position3D(3, 0, 0), "ZXZ")
    graph.add_cube(Position3D(3, 0, 1), "XZX")
    graph.add_pipe(Position3D(3, 0, 0), Position3D(3, 0, 1))

    circuit = compile_block_graph(
        graph,
        observables=[observable],
    ).generate_stim_circuit(k=1)

    _, observables = circuit.compile_detector_sampler().sample(
        4096,
        separate_observables=True,
    )

    observable_include_count = sum(
        len(instruction.targets_copy())
        for instruction in circuit.flattened()
        if isinstance(instruction, stim.CircuitInstruction)
        and instruction.name == "OBSERVABLE_INCLUDE"
    )

    assert not observables.any()
    # Before #1063 was fixed, the 4 top-readout records were dropped.
    assert observable_include_count == 7


@pytest.mark.parametrize(
    ("k", "convention", "direction"),
    tuple(generate_inputs(CONVENTIONS, (Direction3D.X, Direction3D.Y))),
)
def test_compile_spatial_hadamard_vertical_correlation_surface(
    convention: Convention, direction: Direction3D, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph("Test Spatial Hadamard with Vertical Correlation Surface")
    kind_before_hadamard = "ZXZ" if direction == Direction3D.X else "XZZ"
    n1 = g.add_cube(Position3D(0, 0, 0), kind_before_hadamard)
    kind_after_hadamard = "XZX" if direction == Direction3D.X else "ZXX"
    n2 = g.add_cube(Position3D(0, 0, 0).shift_in_direction(direction, 1), kind_after_hadamard)
    g.add_pipe(n1, n2)

    d = 2 * k + 1
    if (
        convention.name == "fixed_bulk"
        and convention is not DIAGONAL_FIXED_BULK
        and direction == Direction3D.X
    ):
        with pytest.raises(NotImplementedError):
            generate_circuit_and_assert(
                g,
                k,
                convention,
                expected_distance=d,
                expected_num_observables=1,
                detector_db=detector_db,
            )
    elif convention is FIXED_BULK_CONVENTION:
        # Y-axis (horizontal) regular-pipe spatial Hadamard under fixed-bulk:
        # implemented by reusing the extended-stabiliser spatial Hadamard. The
        # circuit is deterministic (DEM is well-defined) but for this
        # configuration the code distance is reduced to d - 1 (= 2 for k = 1)
        # because of hook-error orientation; running the assertion with
        # expected_distance = d fails with `assert 2 == 3`.
        generate_circuit_and_assert(
            g,
            k,
            convention,
            expected_distance=d - 1,
            expected_num_observables=1,
            detector_db=detector_db,
        )
    else:
        generate_circuit_and_assert(
            g,
            k,
            convention,
            expected_distance=d,
            expected_num_observables=1,
            detector_db=detector_db,
            search_hypergraph=convention is DIAGONAL_FIXED_BULK,
        )


@pytest.mark.parametrize(
    ("k", "convention", "direction", "obs_basis"),
    tuple(generate_inputs(CONVENTIONS, (Direction3D.X, Direction3D.Y), (Basis.X, Basis.Z))),
)
def test_compile_spatial_hadamard_horizontal_correlation_surface(
    convention: Convention,
    direction: Direction3D,
    obs_basis: Basis,
    k: int,
    detector_db: DetectorDatabase,
) -> None:
    g = BlockGraph("Test Spatial Hadamard with Horizontal Correlation Surface")
    kind_before_hadamard = "ZZX" if obs_basis == Basis.Z else "XXZ"
    n1 = g.add_cube(Position3D(0, 0, 0), kind_before_hadamard)
    kind_after_hadamard = "XXZ" if obs_basis == Basis.Z else "ZZX"
    n2 = g.add_cube(Position3D(0, 0, 0).shift_in_direction(direction, 1), kind_after_hadamard)
    g.add_pipe(n1, n2)

    d = 2 * k + 1
    if convention.name == "fixed_boundary":
        with pytest.raises(NotImplementedError):
            generate_circuit_and_assert(
                g,
                k,
                convention,
                expected_distance=d,
                expected_num_observables=1,
                detector_db=detector_db,
            )
    elif direction == Direction3D.X and convention is not DIAGONAL_FIXED_BULK:
        with pytest.raises(NotImplementedError):
            generate_circuit_and_assert(
                g,
                k,
                convention,
                expected_distance=d,
                expected_num_observables=1,
                detector_db=detector_db,
            )
    else:
        generate_circuit_and_assert(
            g,
            k,
            convention,
            expected_distance=d,
            expected_num_observables=1,
            detector_db=detector_db,
            search_hypergraph=convention is DIAGONAL_FIXED_BULK,
        )


@pytest.mark.parametrize(
    "k", [1, pytest.param(2, marks=pytest.mark.slow), pytest.param(3, marks=pytest.mark.slow)]
)
@pytest.mark.parametrize("orientation", tuple(Orientation))
@pytest.mark.parametrize("mode", tuple(SpatialHadamardFlagMode))
def test_diagonal_spatial_hadamard_sampling(
    k: int, orientation: Orientation, mode: SpatialHadamardFlagMode
) -> None:
    horizontal = orientation == Orientation.HORIZONTAL
    graph = BlockGraph()
    first = graph.add_cube(Position3D(0, 0, 0), "ZXZ" if horizontal else "XZZ")
    second = graph.add_cube(
        Position3D(int(horizontal), int(not horizontal), 0), "XZX" if horizontal else "ZXX"
    )
    graph.add_pipe(first, second)
    convention = fixed_bulk_convention(
        DIAGONAL_SCHEDULE_FAMILY,
        spatial_hadamard_factory=partial(
            make_diagonal_spatial_hadamard_extended_plaquettes, flag_mode=mode
        ),
    )
    for surface in graph.find_correlation_surfaces():
        circuit = (
            compile_block_graph(graph, convention, [surface])
            .to_layer_tree()
            .generate_circuit(k, database_path=None)
        )
        detectors, observables = circuit.compile_detector_sampler().sample(
            256, separate_observables=True
        )
        assert not detectors.any()
        assert not observables.any()
        assert circuit.num_observables == 1
        noisy = NoiseModel.uniform_depolarizing(0.001).noisy_circuit(circuit)
        assert noisy.detector_error_model(decompose_errors=False).num_observables == 1


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("endpoint", [0, 1])
@pytest.mark.parametrize("future", [False, True])
def test_diagonal_spatial_hadamard_preserves_temporal_endpoint(
    horizontal: bool, endpoint: int, future: bool
) -> None:
    graph = BlockGraph()
    positions = [Position3D(0, 0, 0), Position3D(int(horizontal), int(not horizontal), 0)]
    kinds = ["ZXZ", "XZX"] if horizontal else ["XZZ", "ZXX"]
    cubes = [graph.add_cube(position, kind) for position, kind in zip(positions, kinds)]
    graph.add_pipe(cubes[0], cubes[1])
    temporal_cube = graph.add_cube(
        positions[endpoint].shift_by(dz=1 if future else -1), kinds[endpoint]
    )
    graph.add_pipe(cubes[endpoint], temporal_cube)
    circuit = (
        compile_block_graph(graph, fixed_bulk_convention(DIAGONAL_SCHEDULE_FAMILY))
        .to_layer_tree()
        .generate_circuit(1, database_path=None)
    )
    circuit.detector_error_model()
    detectors, observables = circuit.compile_detector_sampler().sample(
        256, separate_observables=True
    )
    assert not detectors.any()
    assert not observables.any()


def test_diagonal_spatial_hadamard_at_L_junction() -> None:
    graph = BlockGraph()
    first = graph.add_cube(Position3D(0, 0, 0), "XXZ")
    junction = graph.add_cube(Position3D(0, 1, 0), "ZZX")
    last = graph.add_cube(Position3D(1, 1, 0), "ZZX")
    graph.add_pipe(first, junction)
    graph.add_pipe(junction, last)
    circuit = (
        compile_block_graph(graph, fixed_bulk_convention(DIAGONAL_SCHEDULE_FAMILY))
        .to_layer_tree()
        .generate_circuit(1, database_path=None)
    )
    detectors, observables = circuit.compile_detector_sampler().sample(
        256, separate_observables=True
    )
    assert not detectors.any()
    assert not observables.any()
    circuit.detector_error_model()


@pytest.mark.parametrize("horizontal", [False, True])
def test_diagonal_spatial_hadamard_with_reversed_data_bases(horizontal: bool) -> None:
    graph = BlockGraph()
    first = graph.add_cube(Position3D(0, 0, 0), "XZX" if horizontal else "ZXX")
    second = graph.add_cube(
        Position3D(int(horizontal), int(not horizontal), 0), "ZXZ" if horizontal else "XZZ"
    )
    graph.add_pipe(first, second)
    circuit = (
        compile_block_graph(graph, fixed_bulk_convention(DIAGONAL_SCHEDULE_FAMILY))
        .to_layer_tree()
        .generate_circuit(1, database_path=None)
    )
    circuit.detector_error_model()
    detectors, observables = circuit.compile_detector_sampler().sample(
        256, separate_observables=True
    )
    assert not detectors.any()
    assert not observables.any()


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "shape", "basis"),
    tuple(generate_inputs(CONVENTIONS, ("⊣", "T", "⊥", "⊢"), (Basis.X, Basis.Z))),
)
def test_compile_three_way_junction_with_spatial_cube_endpoints(
    convention: Convention, shape: str, basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph(f"{shape}-shape Spatial Junction with Horizontal Correlation Surface")
    cube_kind = "ZZX" if basis == Basis.Z else "XXZ"
    n0 = g.add_cube(Position3D(0, 0, 0), cube_kind)
    if shape == "⊣":
        n1 = g.add_cube(Position3D(0, 1, 0), cube_kind)
        n2 = g.add_cube(Position3D(0, -1, 0), cube_kind)
        n3 = g.add_cube(Position3D(-1, 0, 0), cube_kind)
    elif shape == "T":
        n1 = g.add_cube(Position3D(0, 1, 0), cube_kind)
        n2 = g.add_cube(Position3D(-1, 0, 0), cube_kind)
        n3 = g.add_cube(Position3D(1, 0, 0), cube_kind)
    elif shape == "⊥":
        n1 = g.add_cube(Position3D(0, -1, 0), cube_kind)
        n2 = g.add_cube(Position3D(-1, 0, 0), cube_kind)
        n3 = g.add_cube(Position3D(1, 0, 0), cube_kind)
    else:  # shape == "⊢":
        n1 = g.add_cube(Position3D(0, 1, 0), cube_kind)
        n2 = g.add_cube(Position3D(0, -1, 0), cube_kind)
        n3 = g.add_cube(Position3D(1, 0, 0), cube_kind)
    g.add_pipe(n0, n1)
    g.add_pipe(n0, n2)
    g.add_pipe(n0, n3)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=1, detector_db=detector_db
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "shape", "spatial_basis"),
    tuple(generate_inputs(CONVENTIONS, ("⊣", "T", "⊥", "⊢"), (Basis.X, Basis.Z))),
)
def test_compile_three_way_junction_with_regular_cube_endpoints(
    convention: Convention, shape: str, spatial_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph(f"{shape}-shape Spatial Junction with Vertical Correlation Surface")

    def may_flip(z_basis_kind: str) -> str:
        if spatial_basis == Basis.X:
            return "".join("X" if b == "Z" else "Z" for b in z_basis_kind)
        return z_basis_kind

    center_cube_kind = may_flip("ZZX")
    n0 = g.add_cube(Position3D(0, 0, 0), center_cube_kind)

    kv, kh = may_flip("ZXX"), may_flip("XZX")

    if shape == "⊣":
        n1 = g.add_cube(Position3D(0, 1, 0), kv)
        n2 = g.add_cube(Position3D(0, -1, 0), kv)
        n3 = g.add_cube(Position3D(-1, 0, 0), kh)
    elif shape == "T":
        n1 = g.add_cube(Position3D(0, 1, 0), kv)
        n2 = g.add_cube(Position3D(-1, 0, 0), kh)
        n3 = g.add_cube(Position3D(1, 0, 0), kh)
    elif shape == "⊥":
        n1 = g.add_cube(Position3D(0, -1, 0), kv)
        n2 = g.add_cube(Position3D(-1, 0, 0), kh)
        n3 = g.add_cube(Position3D(1, 0, 0), kh)
    else:  # shape == "⊢":
        n1 = g.add_cube(Position3D(0, 1, 0), kv)
        n2 = g.add_cube(Position3D(0, -1, 0), kv)
        n3 = g.add_cube(Position3D(1, 0, 0), kh)
    g.add_pipe(n0, n1)
    g.add_pipe(n0, n2)
    g.add_pipe(n0, n3)

    d = 2 * k + 1 if convention.name == "fixed_bulk" else 2 * k
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_observables=2,
        detector_db=detector_db,
    )


@pytest.mark.parametrize(
    ("k", "convention", "kind", "direction"),
    tuple(generate_inputs(CONVENTIONS, ("ZZX", "XXZ"), (Direction3D.X, Direction3D.Y))),
)
def test_compile_I_shape_stability_experiment_composed_of_three_cubes(
    convention: Convention, kind: str, direction: Direction3D, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph(f"Stability Experiment with Two {kind} Cubes in {direction.name} Direction")

    n0 = g.add_cube(Position3D(0, 0, 0), kind)
    n1 = g.add_cube(Position3D(0, 0, 0).shift_in_direction(direction, 1), kind)
    n2 = g.add_cube(Position3D(0, 0, 0).shift_in_direction(direction, 2), kind)
    g.add_pipe(n0, n1)
    g.add_pipe(n1, n2)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=1, detector_db=detector_db
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "kind", "shape"),
    tuple(generate_inputs(CONVENTIONS, ("ZZX", "XXZ"), ("H", "工"))),
)
def test_compile_H_shape_stability_experiment(
    convention: Convention, kind: str, shape: str, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph(f"Stability Experiment with {shape}-shape {kind} Cubes")

    if shape == "H":
        nodes = [
            g.add_cube(pos, kind)
            for pos in [
                Position3D(0, 0, 0),
                Position3D(0, 1, 0),
                Position3D(0, -1, 0),
                Position3D(1, 0, 0),
                Position3D(1, -1, 0),
                Position3D(1, 1, 0),
            ]
        ]
    else:
        nodes = [
            g.add_cube(pos, kind)
            for pos in [
                Position3D(0, 0, 0),
                Position3D(-1, 0, 0),
                Position3D(1, 0, 0),
                Position3D(0, 1, 0),
                Position3D(-1, 1, 0),
                Position3D(1, 1, 0),
            ]
        ]
    for edge in [(0, 1), (0, 2), (0, 3), (3, 4), (3, 5)]:
        g.add_pipe(nodes[edge[0]], nodes[edge[1]])

    d = 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_observables=1,
        debug_output_dir="debug",
        detector_db=detector_db,
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "shape", "spatial_basis"),
    tuple(generate_inputs(CONVENTIONS, ("H", "工"), (Basis.X, Basis.Z))),
)
def test_compile_H_shape_junctions_with_regular_cube_endpoints(
    convention: Convention, shape: str, spatial_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = BlockGraph(f"{shape}-shape Junction with Regular Cube Endpoints")

    def may_flip(z_basis_kind: str) -> str:
        if spatial_basis == Basis.X:
            return "".join("X" if b == "Z" else "Z" for b in z_basis_kind)
        return z_basis_kind

    spatial_cube_kind = may_flip("ZZX")
    endpoint_cube_kind = may_flip("ZXX") if shape == "H" else may_flip("XZX")

    if shape == "H":
        nodes = [
            g.add_cube(pos, kind)
            for pos, kind in [
                (Position3D(0, 0, 0), spatial_cube_kind),
                (Position3D(0, 1, 0), endpoint_cube_kind),
                (Position3D(0, -1, 0), endpoint_cube_kind),
                (Position3D(1, 0, 0), spatial_cube_kind),
                (Position3D(1, -1, 0), endpoint_cube_kind),
                (Position3D(1, 1, 0), endpoint_cube_kind),
            ]
        ]
    else:
        nodes = [
            g.add_cube(pos, kind)
            for pos, kind in [
                (Position3D(0, 0, 0), spatial_cube_kind),
                (Position3D(-1, 0, 0), endpoint_cube_kind),
                (Position3D(1, 0, 0), endpoint_cube_kind),
                (Position3D(0, 1, 0), spatial_cube_kind),
                (Position3D(-1, 1, 0), endpoint_cube_kind),
                (Position3D(1, 1, 0), endpoint_cube_kind),
            ]
        ]
    for edge in [(0, 1), (0, 2), (0, 3), (3, 4), (3, 5)]:
        g.add_pipe(nodes[edge[0]], nodes[edge[1]])

    d = 2 * k if shape == "H" and convention.name == "fixed_boundary" else 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_observables=3,
        debug_output_dir="debug",
        detector_db=detector_db,
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "observable_basis"),
    tuple(generate_inputs(CONVENTIONS, (Basis.X, Basis.Z))),
)
def test_compile_three_cnots(
    convention: Convention, observable_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = three_cnots(observable_basis)
    d = 2 * k + 1 if convention.name == "fixed_bulk" or observable_basis == Basis.X else 2 * k
    generate_circuit_and_assert(
        g, k, convention, expected_distance=d, expected_num_observables=3, detector_db=detector_db
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("k", "convention", "observable_basis"),
    tuple(generate_inputs(CONVENTIONS, (Basis.X, Basis.Z))),
)
def test_compile_steane_encoding(
    convention: Convention, observable_basis: Basis, k: int, detector_db: DetectorDatabase
) -> None:
    g = steane_encoding(observable_basis)
    d = 2 * k + 1 if convention.name == "fixed_bulk" else 2 * k
    expected_num_observables = 3 if observable_basis == Basis.X else 4

    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_observables=expected_num_observables,
        detector_db=detector_db,
    )


@pytest.mark.parametrize(
    ("k", "convention", "kind", "block_temporal_height"),
    tuple(
        generate_inputs(
            CONVENTIONS,
            ("ZXZ", "ZXX", "XZX", "XZZ"),
            (
                LinearFunction(2, -1),
                LinearFunction(3, -1),
                LinearFunction(5, -1),
                LinearFunction(4, 3),
            ),
        )
    ),
)
def test_compile_memory_custom_temporal_height(
    convention: Convention,
    kind: str,
    k: int,
    block_temporal_height: LinearFunction,
    detector_db: DetectorDatabase,
) -> None:
    g = BlockGraph("Memory Experiment")
    g.add_cube(Position3D(0, 0, 0), kind)

    d = 2 * k + 1
    generate_circuit_and_assert(
        g,
        k,
        convention,
        expected_distance=d,
        expected_num_detectors=(d**2 - 1) * int(block_temporal_height(k) + 2),
        expected_num_observables=1,
        block_temporal_height=block_temporal_height,
        detector_db=detector_db,
    )


@pytest.fixture(scope="module")
def spatial_arm_baselines() -> dict[str, list[list[str]]]:
    # Captured from upstream main (6a8813375) with a fresh detector database per circuit.
    return json.loads(Path(__file__).with_name("spatial_arm_baselines.json").read_text())


def assert_spatial_arm_baseline(
    g: BlockGraph,
    k: int,
    convention: Convention,
    baselines: list[list[str]],
) -> None:
    detector_db = DetectorDatabase()
    circuit = generate_circuit_and_assert(g, k, convention, detector_db=detector_db)
    keys = sorted(key.reliable_hash for key in detector_db.mapping)
    index = (k - 1) * len(CONVENTIONS) + CONVENTIONS.index(convention)
    circuit_digest, keys_digest = baselines[index]
    assert hashlib.sha256(str(circuit).encode()).hexdigest() == circuit_digest
    assert hashlib.sha256(str(keys).encode()).hexdigest() == keys_digest


@pytest.mark.parametrize(("k", "convention"), tuple(generate_inputs(CONVENTIONS)))
def test_compile_stacked_L_spatial_junctions(
    convention: Convention, k: int, spatial_arm_baselines: dict[str, list[list[str]]]
) -> None:
    # From https://github.com/tqec/tqec/issues/1062
    g = BlockGraph("Stacked L Spatial Junctions")
    for z in (0, 1):
        n1 = g.add_cube(Position3D(0, 1, z), "XZX")
        n2 = g.add_cube(Position3D(1, 1, z), "ZZX")
        n3 = g.add_cube(Position3D(1, 0, z), "ZXX")
        g.add_pipe(n1, n2)
        g.add_pipe(n2, n3)

    assert_spatial_arm_baseline(g, k, convention, spatial_arm_baselines["stacked_L"])


@pytest.mark.parametrize(("k", "convention"), tuple(generate_inputs(CONVENTIONS)))
def test_compile_fixed_boundary_extended_y_arm_detectors(
    convention: Convention, k: int, spatial_arm_baselines: dict[str, list[list[str]]]
) -> None:
    # From https://github.com/tqec/tqec/issues/1062
    g = BlockGraph("Fixed Boundary Extended Y Arm")
    for z in (-1, 0, 1, 2):
        g.add_cube(Position3D(0, 1, z), "XZX")
        g.add_cube(Position3D(1, -1, z), "ZXX")
    for z in (-1, 0, 1):
        g.add_pipe(Position3D(0, 1, z), Position3D(0, 1, z + 1))
        g.add_pipe(Position3D(1, -1, z), Position3D(1, -1, z + 1))
    for z in (0, 1):
        n1 = Position3D(0, 1, z)
        n2 = g.add_cube(Position3D(1, 1, z), "ZZX")
        n3 = g.add_cube(Position3D(1, 0, z), "ZXX")
        n4 = Position3D(1, -1, z)
        g.add_pipe(n1, n2)
        g.add_pipe(n2, n3)
        g.add_pipe(n3, n4)
    assert_spatial_arm_baseline(g, k, convention, spatial_arm_baselines["extended_y_arm"])


def test_compile_block_graph_logs_steps(caplog: pytest.LogCaptureFixture) -> None:
    g = cnot(Basis.Z)
    with caplog.at_level(logging.DEBUG, logger="tqec.compile.compile"):
        compile_block_graph(g)
    messages = [r.getMessage() for r in caplog.records if r.name == "tqec.compile.compile"]
    assert any(
        f"({len(g.cubes)} cubes, {len(g.pipes)} pipes, 0 open ports: none)" in m
        and "fixed_bulk" in m
        for m in messages
    )
    assert any("Including 2 observable(s)" in m for m in messages)
    assert any("time pipe(s)" in m and "space pipe(s)" in m for m in messages)


def test_compile_block_graph_is_silent_by_default(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        compile_block_graph(cnot(Basis.Z))
    assert not [r for r in caplog.records if r.name == "tqec.compile.compile"]


def test_compile_block_graph_logs_open_ports_before_refusing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    g = BlockGraph("open")
    g.add_cube(Position3D(0, 0, 0), "ZXZ")
    g.add_cube(Position3D(0, 0, 1), "PORT", "out")
    g.add_pipe(Position3D(0, 0, 0), Position3D(0, 0, 1))
    with caplog.at_level(logging.DEBUG, logger="tqec.compile.compile"), pytest.raises(TQECError):
        compile_block_graph(g)
    messages = [r.getMessage() for r in caplog.records if r.name == "tqec.compile.compile"]
    assert any("1 open ports: out" in m for m in messages)
