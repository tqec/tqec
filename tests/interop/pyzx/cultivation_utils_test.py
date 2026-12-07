from fractions import Fraction

import pytest
from pyzx.utils import VertexType

from tqec.computation.cube import CultivationTower
from tqec.interop.pyzx.utils import cube_kind_to_zx


@pytest.mark.parametrize("kind", list(CultivationTower))
def test_cultivation_tower_to_zx(kind: CultivationTower) -> None:
    assert cube_kind_to_zx(kind) == (VertexType.Z, Fraction(1, 2))
