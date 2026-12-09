from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

import stim
from typing_extensions import override

from tqec.circuit.measurement_map import MeasurementRecordsMap
from tqec.circuit.schedule import ScheduledCircuit
from tqec.compile.blocks.cultivation.cultivation_block import CultivationBlock
from tqec.compile.blocks.cultivation.cultivation_circuit import CultivationCircuit
from tqec.compile.blocks.layers.atomic.layout import LayoutLayer
from tqec.compile.blocks.positioning import LayoutCubePosition2D, LayoutPosition2D
from tqec.compile.detectors.compute import compute_detectors_for_fixed_radius
from tqec.compile.detectors.database import DetectorDatabase
from tqec.compile.specs.library.generators.expansion import SurfaceCodeExpansionLayer
from tqec.compile.tree.annotations import DetectorAnnotation
from tqec.compile.tree.node import LayerNode, NodeWalker
from tqec.plaquette import Plaquette, PlaquetteQubits
from tqec.plaquette.plaquette import Plaquettes
from tqec.templates.base import Template
from tqec.utils.exceptions import TQECError
from tqec.utils.position import BlockPosition2D

_EMPTY = Plaquette("EMPTY", PlaquetteQubits([], []), ScheduledCircuit.from_circuit(stim.Circuit()))


@dataclass(frozen=True)
class LookbackInformation:
    """Stores data on one QEC round.

    This data-structure is used to store information that might be useful to
    compute detectors. It only represents one QEC round.

    Attributes:
        template: template representing the QEC round.
        plaquettes: plaquettes that can be used in conjunction with
            ``self.template`` to generate the quantum circuit representing the
            QEC round.
        measurement_records: all the measurement records of the QEC round
            represented by ``self``. This could in theory be computed from
            ``self.template`` and ``self.plaquettes`` by generating the quantum
            circuit and then extracting the measurement records from it, but it
            turns out that we already have access to these records when creating
            such a structure, so we store them to avoid re-computing.

    """

    template: Template
    plaquettes: Plaquettes
    measurement_records: MeasurementRecordsMap


@dataclass
class LookbackInformationList:
    """A sequence of :class:`LookbackInformation` instances."""

    infos: list[LookbackInformation] = field(default_factory=list)

    def append(
        self,
        template: Template,
        plaquettes: Plaquettes,
        measurement_records: MeasurementRecordsMap,
    ) -> None:
        """Add the provided parameters to the lookback window.

        This method might remove older items that should not be considered anymore from the lookback
        stack.
        """
        self.infos.append(LookbackInformation(template, plaquettes, measurement_records))

    def extend(self, other: LookbackInformationList, repetitions: int = 1) -> None:
        """Add the provided lookback information to self, potentially repeating it several times.

        This method can be used when exiting a REPEAT block to update the lookback information by
        taking into account that it might be repeated several times.

        """
        self.infos.extend(other.infos * repetitions)

    def __len__(self) -> int:
        return len(self.infos)

    def __getitem__(self, index: int | slice) -> LookbackInformation | list[LookbackInformation]:
        return self.infos[index]  # pragma: no cover


class LookbackStack:
    def __init__(self) -> None:
        """Initialise the lookback stack.

        The lookback stack can be used to query the current state for detector computation.

        This data-structure keeps information about the past QEC rounds in order to be able to query
        them and help in detector computation by only considering the ``N`` last rounds.

        In particular, this data-structure is useful to keep track of previous rounds in the
        presence of ``REPEAT`` blocks.

        """
        self._stack: list[LookbackInformationList] = [LookbackInformationList()]

    def enter_repeat_block(self) -> None:
        """Append a new entry to the stack."""
        self._stack.append(LookbackInformationList())

    def close_repeat_block(self, repetitions: int) -> None:
        """Remove the last entry on the stack, repeating it as needed into the new last entry."""
        if len(self._stack) < 2:
            raise TQECError(
                f"Only got {len(self._stack)} < 2 entries in the stack. That "
                "means that we are not in a REPEAT block. Cannot call "
                "close_repeat_block()."
            )
        self._stack[-2].extend(self._stack[-1], repetitions)
        self._stack.pop(-1)

    def append(
        self,
        template: Template,
        plaquettes: Plaquettes,
        measurement_records: MeasurementRecordsMap,
    ) -> None:
        """Append a new QEC round in the data-structure."""
        self._stack[-1].append(template, plaquettes, measurement_records)

    def _get_last_n(
        self, n: int
    ) -> tuple[list[Template], list[Plaquettes], list[MeasurementRecordsMap]]:
        if n < 0:
            raise TQECError(
                f"Cannot look back a negative number of rounds. Got a lookback value of {n}."
            )
        if n == 0:
            return [], [], []
        templates: list[Template] = []
        plaquettes: list[Plaquettes] = []
        measurement_records: list[MeasurementRecordsMap] = []
        # Filling the lists in reverse order (i.e., from earlier time to oldest
        # time) and correcting when returning.
        for element in reversed(self._stack):
            for info in reversed(element.infos):
                templates.append(info.template)
                plaquettes.append(info.plaquettes)
                measurement_records.append(info.measurement_records)
                if len(templates) == n:
                    return templates[::-1], plaquettes[::-1], measurement_records[::-1]

        return templates[::-1], plaquettes[::-1], measurement_records[::-1]

    def lookback(
        self,
        n: int,
    ) -> tuple[list[Template], list[Plaquettes], MeasurementRecordsMap]:
        """Get the last ``self._lookback`` QEC rounds."""
        templates, plaquettes, measurement_records = self._get_last_n(n)
        measurement_record = MeasurementRecordsMap()
        for mrec in measurement_records:
            measurement_record = measurement_record.with_added_measurements(mrec)
        return templates, plaquettes, measurement_record

    def __len__(self) -> int:
        if len(self._stack) > 1:
            raise TQECError(
                "Cannot get a meaningful stack length when a REPEAT block is in construction."
            )
        return len(self._stack[0])


class AnnotateDetectorsOnLayerNode(NodeWalker):
    def __init__(
        self,
        k: int,
        manhattan_radius: int = 2,
        detector_database: DetectorDatabase | None = None,
        lookback: int = 2,
        parallel_process_count: int = 1,
        cultivation_blocks: Mapping[int, Mapping[LayoutPosition2D, CultivationBlock]] | None = None,
        cultivation_observables: Mapping[
            tuple[int, LayoutPosition2D], tuple[BlockPosition2D, int, str]
        ]
        | None = None,
        subtree_to_z: Mapping[LayerNode, int] | None = None,
    ):
        """Walker computing and annotating detectors on leaf nodes.

        This class keeps track of the ``lookback`` previous leaf nodes seen and
        uses them to automatically compute the detectors at all the leaf nodes
        it encounters.

        Args:
            k: scaling factor.
            manhattan_radius: Parameter for the automatic computation of detectors.
                Should be large enough so that flows cancelling each other to
                form a detector are strictly contained in plaquettes that are at
                most at a distance of ``manhattan_radius`` from the central
                plaquette. Detector computation runtime grows with this parameter,
                so you should try to keep it to its minimum. A value too low might
                produce invalid detectors.
            detector_database: existing database of detectors that is used to
                avoid computing detectors if the database already contains them.
                Default to `None` which result in not using any kind of database
                and unconditionally performing the detector computation.
            lookback: number of QEC rounds to consider to try to find detectors. Including more
                rounds increases computation time.
            parallel_process_count: number of processes to use for parallel processing.
                1 for sequential processing, >1 for parallel processing using
                ``parallel_process_count`` processes, and -1 for using all available
                CPU cores. Default to 1.
            cultivation_blocks: the cultivation blocks of the computation, by slice and position.
            cultivation_observables: the block position, index and tag of the observable of each
                cultivation tower, by slice and position.
            subtree_to_z: the slice of each subtree of the computation.

        """
        if lookback < 1:
            raise TQECError(
                "Cannot compute detectors without any layer. The `lookback` "
                f"parameter should be >= 1 but got {lookback}."
            )
        self._k = k
        self._manhattan_radius = manhattan_radius
        self._database = detector_database if detector_database is not None else DetectorDatabase()
        self._lookback_size = lookback
        self._lookback_stack = LookbackStack()
        self._parallel_process_count = parallel_process_count
        self._cultivation_towers = {
            (z + dz, p): (b, (cultivation_observables or {})[z + dz, p][2])
            for z, blocks in (cultivation_blocks or {}).items()
            for p, b in blocks.items()
            for dz in range(2)  # The slice of the block, and the next one for the expansion.
        }
        self._subtree_to_z = subtree_to_z or {}
        self._z = 0
        self._complementary_gap_windows: dict[LayoutPosition2D, int] = {}

    @override
    def visit_node(self, node: LayerNode) -> None:
        if not isinstance(node._layer, LayoutLayer):
            return
        annotations = node.get_annotations(self._k)
        if annotations.circuit is None:
            raise TQECError("Cannot compute detectors without the circuit annotation.")
        template, plaquettes = node._layer.to_template_and_plaquettes()
        # Conceal the static cultivation circuits from the automatic computation of detectors.
        hidden = plaquettes.collection.map_values(
            lambda p: _EMPTY if p.name.startswith(CultivationCircuit.PREFIX) else p
        )
        self._lookback_stack.append(
            template,
            Plaquettes(hidden),
            MeasurementRecordsMap.from_scheduled_circuit(annotations.circuit),
        )
        templates, plaquettes, measurement_records = self._lookback_stack.lookback(
            self._lookback_size
        )

        detectors = compute_detectors_for_fixed_radius(
            templates,
            self._k,
            plaquettes,
            self._manhattan_radius,
            self._database,
            only_use_database=False,
            parallel_process_count=self._parallel_process_count,
        )

        shape, increments = template.element_shape(self._k), template.get_increments()
        width, height = shape.x * increments.x, shape.y * increments.y
        cultivation_towers = {
            p: tower for (z, p), tower in self._cultivation_towers.items() if z == self._z
        }
        for position, layer in node._layer.layers.items():
            if position in cultivation_towers and isinstance(layer, SurfaceCodeExpansionLayer):
                self._complementary_gap_windows[position] = CultivationBlock.GAP_ROUNDS
        regions = {
            cast(LayoutCubePosition2D, p).to_block_position(): cultivation_towers[p][1]
            for p, rounds in self._complementary_gap_windows.items()
            if rounds > 0
        }
        for detector in detectors:
            x, y = detector.coordinates.x, detector.coordinates.y
            tag = regions.get(BlockPosition2D(int(x // width), int(y // height)))
            annotations.detectors.append(
                DetectorAnnotation.from_detector(
                    detector, measurement_records, "" if tag is None else f"{tag},complementary-gap"
                )
            )
        self._complementary_gap_windows = {
            p: rounds - 1 for p, rounds in self._complementary_gap_windows.items()
        }

        for position, layer in node._layer.layers.items():
            if position in cultivation_towers:
                block, tag = cultivation_towers[position]
                found = [(d, f"{tag},{t}") for d, t in block.detectors_at(layer, self._k)]
                if isinstance(layer, SurfaceCodeExpansionLayer):
                    found += [
                        (d, f"{tag},complementary-gap") for d in block.bridging_detectors(self._k)
                    ]
                if found:
                    _, _, records = self._lookback_stack.lookback(block.detector_lookback)
                    origin = cast(LayoutCubePosition2D, position).to_block_position()
                    dx, dy = origin.x * width, origin.y * height
                    for d, t in found:
                        annotations.detectors.append(
                            DetectorAnnotation.from_detector(
                                d.offset_spatially_by(dx, dy), records, t
                            )
                        )

    @override
    def enter_node(self, node: LayerNode) -> None:
        if node.is_repeated:
            self._lookback_stack.enter_repeat_block()
        self._z = self._subtree_to_z.get(node, self._z)

    @override
    def exit_node(self, node: LayerNode) -> None:
        if not node.is_repeated:
            return
        # Note: this is the place to perform checks. In particular, checking that
        # detectors computed at the first repetition of the REPEAT block are also
        # valid at any repetitions. This is a requirement for the REPEAT block to
        # make sense, but that would be nice to include a check to avoid
        # misleadingly include detectors that are incorrect sometimes.
        repetitions = node.repetitions
        assert repetitions is not None
        self._lookback_stack.close_repeat_block(repetitions.integer_eval(self._k))
