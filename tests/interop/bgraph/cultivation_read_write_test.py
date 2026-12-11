import pytest

from tqec import BlockGraph
from tqec.interop.bgraph import read_bgraph, write_bgraph
from tqec.utils.position import Position3D


@pytest.mark.parametrize("kind", ["XZT", "ZXT"])
def test_cultivation_tower_roundtrip(kind: str) -> None:
    graph = BlockGraph("cultivation")
    tower, cap = Position3D(1, 0, 3), Position3D(1, 0, 4)
    graph.add_cube(tower, kind)
    graph.add_cube(cap, kind[:2] + "X")
    graph.add_pipe(tower, cap)

    bgraph = write_bgraph(graph)

    # The file locates the tower by its bottom (z=1), the block graph by its top (z=3).
    assert f";1;0;1;{kind};" in bgraph
    assert read_bgraph(bgraph) == graph
