import pytest

from tqec.compile.observables.abstract_observable import AbstractObservable
from tqec.computation.cube import Cube, CultivationTower
from tqec.utils.position import Position3D


@pytest.mark.parametrize("kind", list(CultivationTower))
def test_slices_spanned_by_cultivation_tower(kind: CultivationTower) -> None:
    """Check the slices spanned by the observable in a CultivationTower."""
    tower = Cube(Position3D(0, 0, 4), kind)
    observable = AbstractObservable(cultivation_towers=frozenset({tower}))

    # A tower at z=4 spans 3 slices: 2, 3 and 4.
    spanned = [z for z in range(7) if observable.slice_at_z(z).cultivation_towers]
    assert spanned == [2, 3, 4]
