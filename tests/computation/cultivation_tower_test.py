import pytest

from tqec import Basis
from tqec.computation.cube import Cube, CultivationTower, cube_kind_from_string
from tqec.utils import Orientation
from tqec.utils.position import Direction3D, Position3D


@pytest.mark.parametrize(
    "string, kind, orientation",
    [
        ("XZT", CultivationTower.XZC, Orientation.VERTICAL),
        ("ZXT", CultivationTower.ZXC, Orientation.HORIZONTAL),
    ],
)
def test_cultivation_tower(string: str, kind: CultivationTower, orientation: Orientation) -> None:
    assert cube_kind_from_string(string) is kind
    assert cube_kind_from_string(string.lower()) is kind
    assert str(kind) == string
    assert kind.get_orientation() is orientation
    assert kind.get_basis_along(Direction3D.X) == Basis(string[0])
    assert kind.get_basis_along(Direction3D.Y) == Basis(string[1])
    assert Cube(Position3D(0, 0, 2), kind).is_cultivation_tower
