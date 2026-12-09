from enum import Enum
from typing import ClassVar

import numpy
import stim

from tqec.circuit.measurement import Measurement
from tqec.circuit.moment import Moment
from tqec.circuit.qubit import GridQubit
from tqec.circuit.qubit_map import QubitMap
from tqec.circuit.schedule import ScheduledCircuit
from tqec.compile.blocks.block import Block
from tqec.compile.blocks.cultivation.cultivation_circuit import CultivationCircuit
from tqec.compile.blocks.layers.atomic.base import BaseLayer
from tqec.compile.blocks.layers.atomic.plaquettes import PlaquetteLayer
from tqec.compile.blocks.layers.composed import RepeatedLayer, SequencedLayers
from tqec.compile.detectors import Detector
from tqec.plaquette import (
    FrozenDefaultDict,
    Plaquette,
    PlaquetteQubits,
    Plaquettes,
)
from tqec.plaquette.rpng import PauliBasis
from tqec.templates.qubit import QubitTemplate
from tqec.utils import Orientation, TQECError
from tqec.utils.position import PhysicalQubitPosition2D, PlaquettePosition2D
from tqec.utils.scale import LinearFunction, PhysicalQubitScalable2D


class CultivationBlock:
    class Part(Enum):
        """Part identifier of the CultivationBlock."""

        ONE = 1
        TWO = 2

    MINIMAL_K_REQUIRED: ClassVar[int] = 3
    """Smallest k (target distance 2k + 1) supported, as the target distance of the
    ExpansionTemplate must be strictly greater than ``CultivationCircuit.SOURCE_DISTANCE``."""
    GAP_ROUNDS: ClassVar[int] = 4
    """Rounds of the expanded patch, from the expansion one, over which the complementary gap
    is computed."""

    def __init__(
        self,
        circuit: CultivationCircuit,
        plaquette_layers: tuple[PlaquetteLayer, ...],
        idling: PlaquetteLayer,
        plaquette_slot: int,
        height: LinearFunction,
        part: Part,
    ):
        """Initialize a CultivationBlock.

        Args:
            circuit: the contents of the static cultivation circuit
            plaquette_layers: the plaquette layers describing the layers of the cultivation circuit
            idling: a PlaquetteLayer representing idling that is used for padding
            plaquette_slot: the index of the plaquette where the cultivation occurs
            height: will determine how the layers are placed across the Blocks when materialized
            part: describes whether CultivationBlock is the first or second in the CultivationTower

        """
        self._circuit = circuit
        self._plaquette_layers = plaquette_layers
        self._idling = idling
        self._plaquette_slot = plaquette_slot
        self._height = height
        self._part = part

    @property
    def is_bottom(self) -> bool:
        """Check whether this is the bottom `CultivationBlock` of its `CultivationTower`."""
        return self._part == CultivationBlock.Part.ONE

    @property
    def scalable_shape(self) -> PhysicalQubitScalable2D:
        """Shape of the surface code patch over which the cultivation is performed."""
        return self._idling.scalable_shape

    def observable_representative(self, k: int) -> dict[GridQubit, PauliBasis]:
        """Return the representative, shifted for scale k, of the cultivated logical observable."""
        anchor = self._cultivation_anchor(k)
        representative = self._circuit.observable_representative
        return {qubit + anchor: basis for qubit, basis in representative.items()}

    def expanded_representative(self, k: int) -> dict[GridQubit, PauliBasis]:
        """Return the representative of the cultivated observable once the patch is expanded.

        Its arms run along the two edges of the expanded patch meeting at the corner closest to
        the cultivation, with the same orientations as those of the cultivated representative.
        """
        representative = self.observable_representative(k)
        corner = next(q for q, basis in representative.items() if basis == PauliBasis.Y)
        middle, last = 2 * k + 1, 4 * k + 1
        edge = GridQubit(1 if corner.x < middle else last, 1 if corner.y < middle else last)
        expanded: dict[GridQubit, PauliBasis] = {}
        for arm in (PauliBasis.X, PauliBasis.Z):
            qubit = next(q for q, basis in representative.items() if basis == arm)
            along_column = qubit.x == corner.x
            line = range(1, last + 1, 2)
            expanded |= {
                GridQubit(edge.x, c) if along_column else GridQubit(c, edge.y): arm for c in line
            }
        return expanded | {edge: PauliBasis.Y}

    def observable_at(
        self,
        layer: BaseLayer | None,
        k: int,
        bases: frozenset[PauliBasis] = frozenset({PauliBasis.X, PauliBasis.Z}),
    ) -> frozenset[Measurement]:
        """Return the measurements of ``layer`` to be included in the observable.

        Args:
            layer: a layer of the materialized block. Only the layers of the static circuit
                can contain measurements to be included in the observable.
            k: scaling factor.
            bases: the parts of the observable (X and/or Z) whose corrections are included.
                Defaults to both, i.e. a Y observable.

        Returns:
            the measurements, with qubits in the coordinates of the block and offsets
            relative to the end of ``layer``.

        """
        index = next((i for i, own in enumerate(self._plaquette_layers) if own is layer), None)
        measurements: frozenset[Measurement] = frozenset()

        if index is not None:
            anchor = self._cultivation_anchor(k)
            frame = self._circuit.observable_frame
            for basis in bases:
                layer_frame = frame[basis].get(index, frozenset())
                measurements ^= {m.offset_spatially_by(anchor.x, anchor.y) for m in layer_frame}

        return measurements

    def is_final_layer(self, layer: BaseLayer | None) -> bool:
        """Check whether ``layer`` is the final layer of the static cultivation circuit."""
        return layer is self._plaquette_layers[-1]

    @property
    def detector_lookback(self) -> int:
        """Number of layers, up to the final one, covered by the static circuit."""
        return len(self._plaquette_layers)

    def detectors_at(self, layer: BaseLayer | None, k: int) -> list[tuple[Detector, str]]:
        """Return the detectors (and their tag) of the static circuit at the end of ``layer``."""
        detectors: list[tuple[Detector, str]] = []
        if self.is_final_layer(layer):
            anchor = self._cultivation_anchor(k)
            detectors = [
                (d.offset_spatially_by(anchor.x, anchor.y), tag)
                for d, tag in self._circuit.detectors
            ]
        return detectors

    def bridging_detectors(self, k: int) -> list[Detector]:
        """Return the detectors to be annotated at the end of the expansion layer."""
        anchor = self._cultivation_anchor(k)
        return [d.offset_spatially_by(anchor.x, anchor.y) for d in self._circuit.bridging_detectors]

    def _cultivation_anchor(self, k: int) -> PhysicalQubitPosition2D:
        """Position, in the coordinates of the block, where the cultivation circuit is anchored."""
        template = self._idling.template
        rows, cols = numpy.nonzero(template.instantiate(k) == self._plaquette_slot)
        slot = PlaquettePosition2D(int(cols[0]), int(rows[0]))
        return slot.get_origin_position(template.get_increments())

    @staticmethod
    def __idle_plaquette(schedule_size: int) -> Plaquette:
        return Plaquette(
            f"{CultivationCircuit.PREFIX}_IDLING",
            PlaquetteQubits([], []),
            ScheduledCircuit(
                [Moment(stim.Circuit("SHIFT_COORDS"))],
                [schedule_size - 1],
                QubitMap(),
            ),
        )

    @staticmethod
    def __plaquette_layer(
        template: QubitTemplate, plaquette: Plaquette, empty: Plaquette, slot: int
    ) -> PlaquetteLayer:
        """Construct a plaquette layer from a given plaquette."""
        return PlaquetteLayer(
            template,
            Plaquettes(FrozenDefaultDict({slot: plaquette}, default_value=empty)),
        )

    @staticmethod
    def get_cultivation_blocks(
        orientation: Orientation,
        mirrored_horizontal: bool,
        height: LinearFunction,
        schedule_size: int,
        template: QubitTemplate,
        empty: Plaquette,
    ) -> tuple["CultivationBlock", "CultivationBlock"]:
        """Construct the pair of `CultivationBlock` that sit at the bottom of a `CultivationTower`.

        Args:
            orientation: the orientation of the walls of surface code patches
            mirrored_horizontal: whether HORIZONTAL surface code patches are mirrored (x -> -x),
                placing the cultivation in the bottom-left corner instead of the bottom-right.
                Ignored for VERTICAL patches, which are transposed instead.
            height: the number of rounds of stabilizer measurements (ignoring one layer for
                initialization and another for final measurement)
            schedule_size: the number of moments in one round under the convention being used
            template: a QubitTemplate of the memory patch over which cultivation is performed
            empty: an empty plaquette

        Returns:
            a tuple with the first and second `CultivationBlock` for a `CultivationTower`.

        """
        mirrored = mirrored_horizontal and orientation == Orientation.HORIZONTAL
        slot = 3 if mirrored else 4

        cultivation_circuit = CultivationCircuit(orientation, mirrored, schedule_size)

        plaquette_layers = tuple(
            CultivationBlock.__plaquette_layer(template, plaquette, empty, slot)
            for plaquette in cultivation_circuit.plaquettes
        )

        idling = CultivationBlock.__plaquette_layer(
            template, CultivationBlock.__idle_plaquette(schedule_size), empty, slot
        )

        block_one = CultivationBlock(
            cultivation_circuit, plaquette_layers, idling, slot, height, CultivationBlock.Part.ONE
        )
        block_two = CultivationBlock(
            cultivation_circuit, plaquette_layers, idling, slot, height, CultivationBlock.Part.TWO
        )

        return block_one, block_two

    def materialise(self, k: int) -> Block:
        """Turn this `CultivationBlock` into a `Block` based on the scaling factor k.

        The 10 layers of the static circuit are packed at the top of the lower two `Block`
        with the expansion layer as the first layer of the third `Block`.

        Args:
            k: the main parameter dictating which layers are organized in the Block.

        Raises:
            TQECError: if the cultivation does not fit in two blocks, i.e. for
                ``k < CultivationBlock.MINIMAL_K_REQUIRED``.

        Returns:
            the ``Block`` implementing this `CultivationBlock` at scale ``k``.

        """
        # Compute the number of rounds based on the block_temporal_height rather than the distance.
        rounds = self._height.integer_eval(k) + 2

        if 2 * rounds < len(self._plaquette_layers):
            raise TQECError(
                f"Cultivation needs {len(self._plaquette_layers)} rounds but two blocks only hold "
                f"{2 * rounds} at k={k}; use k >= {CultivationBlock.MINIMAL_K_REQUIRED}."
            )

        split = max(0, len(self._plaquette_layers) - rounds)

        match self._part:
            case CultivationBlock.Part.ONE:
                layers = self._plaquette_layers[:split]
            case CultivationBlock.Part.TWO:
                layers = self._plaquette_layers[split:]

        idle_count: int = rounds - len(layers)
        start = self._idling if idle_count > 0 else layers[0]
        final = layers[-1] if layers else self._idling

        lower = 0 if idle_count > 0 else 1
        upper = max(len(layers) - 1, 0)
        middle = layers[lower:upper]
        filler = RepeatedLayer(self._idling, self._height - len(middle))

        return Block([start, SequencedLayers([filler, *middle]), final])
