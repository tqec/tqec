from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from tqec.compile.observables.fixed_boundary_builder import (
    FIXED_BOUNDARY_OBSERVABLE_BUILDER,
)
from tqec.compile.observables.fixed_bulk_builder import FIXED_BULK_OBSERVABLE_BUILDER
from tqec.compile.specs.base import MagicStateCultivation
from tqec.compile.specs.library.fixed_boundary import (
    FixedBoundaryCubeBuilder,
    FixedBoundaryCultivationBuilder,
    FixedBoundaryPipeBuilder,
)
from tqec.compile.specs.library.fixed_bulk import (
    FixedBulkCubeBuilder,
    FixedBulkCultivationBuilder,
    FixedBulkPipeBuilder,
)
from tqec.compile.specs.library.generators.schedules import (
    DEFAULT_SCHEDULE_FAMILY,
    PlaquetteScheduleFamily,
)
from tqec.plaquette.compilation.base import IdentityPlaquetteCompiler

if TYPE_CHECKING:
    from tqec.compile.observables.builder import ObservableBuilder
    from tqec.compile.specs.base import CubeBuilder, PipeBuilder


@dataclass(frozen=True)
class ConventionBuilders:
    """Stores the 3 builders needed to implement a new convention.

    In order to implement a new way of generating plaquettes and implementing
    blocks, a new :class:`Convention` should be created. This involves
    implementing the interfaces for each of the 3 attributes below.

    """

    cube_builder: CubeBuilder
    pipe_builder: PipeBuilder
    cultivation_builder: MagicStateCultivation
    observable_builder: ObservableBuilder


@dataclass(frozen=True)
class Convention:
    """Represent a convention to implement blocks."""

    name: str
    builders: ConventionBuilders

    def __str__(self) -> str:
        return self.name  # pragma: no cover


def fixed_bulk_convention(
    schedule_family: PlaquetteScheduleFamily = DEFAULT_SCHEDULE_FAMILY,
) -> Convention:
    """Create a fixed-bulk convention configured with a plaquette schedule."""
    return Convention(
        "fixed_bulk",
        ConventionBuilders(
            FixedBulkCubeBuilder(schedule_family=schedule_family),
            FixedBulkPipeBuilder(schedule_family=schedule_family),
            FixedBulkCultivationBuilder(schedule_family=schedule_family),
            FIXED_BULK_OBSERVABLE_BUILDER,
        ),
    )


def fixed_boundary_convention(flipping: bool = False) -> Convention:
    """Create a fixed-boundary convention configured with a schedule reversal."""
    return Convention(
        "fixed_boundary_flipping" if flipping else "fixed_boundary",
        ConventionBuilders(
            FixedBoundaryCubeBuilder(IdentityPlaquetteCompiler, flipping=flipping),
            FixedBoundaryPipeBuilder(IdentityPlaquetteCompiler, flipping=flipping),
            FixedBoundaryCultivationBuilder(IdentityPlaquetteCompiler),
            FIXED_BOUNDARY_OBSERVABLE_BUILDER,
        ),
    )


FIXED_BULK_CONVENTION = fixed_bulk_convention()
FIXED_BOUNDARY_CONVENTION = fixed_boundary_convention()
ALL_CONVENTIONS = {
    conv.name: conv
    for conv in [
        FIXED_BULK_CONVENTION,
        FIXED_BOUNDARY_CONVENTION,
    ]
}
