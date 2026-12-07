from pathlib import Path

import pytest

from tqec.computation.block_graph import BlockGraph
from tqec.utils.position import Position3D


@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
def test_cultivation_tower_roundtrip_with_correlation_surface(kind: str, tmp_path: Path) -> None:
    """Check that a correlation surface ending on cultivation towers can be exported."""
    walls = kind[:2]
    dx, dy, pipe = (1, 0, "OZX") if kind == "XZT" else (0, 1, "ZOX")
    graph = BlockGraph("double S gate")

    for z, basis in enumerate("XZX"):
        graph.add_cube(Position3D(0, 0, z + 2), walls + basis)
    for z in (2, 3):
        graph.add_pipe(Position3D(0, 0, z), Position3D(0, 0, z + 1))

    previous = Position3D(0, 0, 3)
    for i in (1, 2):
        tower, cap = Position3D(i * dx, i * dy, 2), Position3D(i * dx, i * dy, 3)
        graph.add_cube(tower, kind)
        graph.add_cube(cap, walls + "X")
        graph.add_pipe(tower, cap)
        graph.add_pipe(previous, cap, pipe)
        previous = cap
    graph = graph.fix_shadowed_faces()

    (surface,) = graph.find_correlation_surfaces()
    path = tmp_path / "towers.dae"
    graph.to_dae_file(path, show_correlation_surface=surface)
    assert BlockGraph.from_dae_file(path) == graph
