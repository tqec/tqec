import numpy
import pytest

from tqec.templates.expansion import ExpansionTemplate
from tqec.utils.enums import Orientation
from tqec.utils.exceptions import TQECError

SOURCE_DISTANCE = 5


@pytest.mark.parametrize("k", [1, 2])
def test_rejects_target_not_larger_than_source(k: int) -> None:
    template = ExpansionTemplate(Orientation.HORIZONTAL, False, SOURCE_DISTANCE)
    with pytest.raises(TQECError, match="strictly larger target distance"):
        template.instantiate(k)


@pytest.mark.parametrize("k", [3, 4])
def test_orientations_are_symmetric(k: int) -> None:
    horizontal = ExpansionTemplate(Orientation.HORIZONTAL, False, SOURCE_DISTANCE).instantiate(k)
    vertical = ExpansionTemplate(Orientation.VERTICAL, False, SOURCE_DISTANCE).instantiate(k)
    numpy.testing.assert_array_equal(vertical, horizontal.T)


def test_mirroring_is_ignored_for_vertical() -> None:
    plain = ExpansionTemplate(Orientation.VERTICAL, False, SOURCE_DISTANCE).instantiate(3)
    mirrored = ExpansionTemplate(Orientation.VERTICAL, True, SOURCE_DISTANCE).instantiate(3)
    numpy.testing.assert_array_equal(plain, mirrored)


@pytest.mark.parametrize("orientation", list(Orientation))
@pytest.mark.parametrize("mirrored", [False, True])
def test_every_label_has_known_resets(orientation: Orientation, mirrored: bool) -> None:
    template = ExpansionTemplate(orientation, mirrored, SOURCE_DISTANCE)
    known = set(template.get_plaquette_resets())
    for k in range(3, 7):
        assert set(numpy.unique(template.instantiate(k)).tolist()) <= known


def test_different_layouts_are_not_equal() -> None:
    templates = {
        ExpansionTemplate(Orientation.HORIZONTAL, False, 5),
        ExpansionTemplate(Orientation.HORIZONTAL, True, 5),
        ExpansionTemplate(Orientation.VERTICAL, False, 5),
        ExpansionTemplate(Orientation.HORIZONTAL, False, 7),
        ExpansionTemplate(Orientation.HORIZONTAL, False, 5),  # duplicate of the first
    }
    assert len(templates) == 4
