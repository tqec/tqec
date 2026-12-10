import pytest

from tqec import BlockGraph
from tqec.utils import TQECError
from tqec.utils.position import Position3D


def _cultivation_graph(kind: str = "XZT", pipe: str = "XZO", cap: str = "XZX") -> BlockGraph:
    graph = BlockGraph("cultivation")
    graph.add_cube(Position3D(0, 0, 2), kind)
    graph.add_cube(Position3D(0, 0, 3), cap)
    graph.add_pipe(Position3D(0, 0, 2), Position3D(0, 0, 3), pipe)
    return graph


@pytest.mark.parametrize(
    "kind, pipe, cap",
    [("XZT", "XZO", "XZX"), ("ZXT", "ZXO", "ZXX"), ("XZT", "XZOH", "ZXX")],
)
def test_validate_cultivation_tower(kind: str, pipe: str, cap: str) -> None:
    _cultivation_graph(kind, pipe, cap).validate()


@pytest.mark.parametrize(
    "kind, pipe, cap",
    [("XZT", "ZXO", "ZXX"), ("ZXT", "XZO", "XZX"), ("XZT", "ZXOH", "XZX")],
)
def test_validate_rejects_cultivation_tower_color_mismatch(kind: str, pipe: str, cap: str) -> None:
    with pytest.raises(TQECError, match="mismatched colors"):
        _cultivation_graph(kind, pipe, cap).validate()


def test_validate_rejects_cultivation_tower_pipes() -> None:
    graph = BlockGraph("no pipe")
    graph.add_cube(Position3D(0, 0, 2), "XZT")
    with pytest.raises(TQECError, match="does not have exactly one pipe"):
        graph.validate()

    graph = BlockGraph("sideways pipe")
    graph.add_cube(Position3D(0, 0, 2), "XZT")
    graph.add_cube(Position3D(1, 0, 2), "XZX")
    graph.add_pipe(Position3D(0, 0, 2), Position3D(1, 0, 2), "OZX")
    with pytest.raises(TQECError, match="non-timelike pipes"):
        graph.validate()


@pytest.mark.parametrize("depth", [1, 2])
def test_validate_rejects_occupied_cultivation_tower_footprint(depth: int) -> None:
    graph = _cultivation_graph()
    graph.add_cube(Position3D(0, 0, 2 - depth), "XZX")
    with pytest.raises(TQECError, match="spans 3 blocks"):
        graph.validate()


def test_validate_accepts_cube_right_below_cultivation_tower() -> None:
    graph = _cultivation_graph()
    graph.add_cube(Position3D(0, 0, -1), "XZX")
    graph.validate()


@pytest.mark.parametrize("kind, pipe, cap", [("XZT", "XZO", "XZX"), ("ZXT", "ZXO", "ZXX")])
def test_cultivation_tower_to_from_dict(kind: str, pipe: str, cap: str) -> None:
    graph = _cultivation_graph(kind, pipe, cap)
    assert BlockGraph.from_dict(graph.to_dict()) == graph
