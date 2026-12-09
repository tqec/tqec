from __future__ import annotations

import warnings
from collections.abc import Iterator, Mapping, Sequence
from multiprocessing import cpu_count
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import stim

from tqec.compile.blocks.positioning import LayoutCubePosition2D

if TYPE_CHECKING:
    from tqec.compile.blocks.cultivation.cultivation_block import CultivationBlock
    from tqec.compile.blocks.positioning import BlockPosition2D, LayoutPosition2D

from typing_extensions import override

from tqec.circuit.qubit import GridQubit
from tqec.circuit.qubit_map import QubitMap
from tqec.compile.blocks.layers.atomic.layout import LayoutLayer
from tqec.compile.blocks.layers.composed.sequenced import SequencedLayers
from tqec.compile.detectors.database import CURRENT_DATABASE_VERSION, DetectorDatabase
from tqec.compile.observables.abstract_observable import AbstractObservable
from tqec.compile.observables.builder import ObservableBuilder, ObservableComponent
from tqec.compile.tree.annotations import LayerTreeAnnotations, Polygon
from tqec.compile.tree.annotators.circuit import AnnotateCircuitOnLayerNode
from tqec.compile.tree.annotators.detectors import AnnotateDetectorsOnLayerNode
from tqec.compile.tree.annotators.observables import (
    _annotate_cultivation_frame_at_node,
    annotate_observable,
    get_ordered_leaves,
)
from tqec.compile.tree.annotators.polygons import AnnotatePolygonOnLayerNode
from tqec.compile.tree.node import AnnotationContext, LayerNode, NodeWalker
from tqec.post_processing.shift import (
    circuit_bounding_box,
    shift_qubits,
    shift_to_only_positive,
    transform_spatial_coordinates,
)
from tqec.utils.exceptions import TQECError, TQECWarning
from tqec.utils.paths import DEFAULT_DETECTOR_DATABASE_PATH

CRUMBLE_COORDINATE_SCALE: float = 0.5
"""Scale of the map ``(x, y) -> scale * (x, y) + offset`` from tqec to Crumble coordinates.

tqec places a distance ``d = 2k + 1`` surface code patch exactly where
``stim.Circuit.generated("surface_code:rotated_memory_z", distance=d)`` does: data
qubits on odd ``(x, y)`` in ``[1, 2d - 1]`` and measure qubits on even ``(x, y)``,
with the same stabilizers, for ``d = 3`` and ``d = 5``. Crumble's own surface code
examples (``glue/crumble/crumble.html`` in the stim repository) use half that
spacing: data qubits on half-integers ``0.5 .. d - 0.5`` and measure qubits on
integers ``0 .. d``. The map from tqec (or stim) to Crumble is therefore a pure
scale by ``1/2``, with no offset and no reflection. ``tests/compile/crumble_test.py``
pins both facts.

The ``coordinate_scale`` argument of ``generate_crumble_url`` accepts any float.
Crumble draws a qubit at any coordinates, but the mouse selects a qubit only where
``x`` and ``y`` are both integers or both half-integers (``xyToPos`` in
``glue/crumble/draw/main_draw.js``). The scales ``0.5`` and ``1.0`` keep every tqec
qubit on these positions. A negative scale gives negative coordinates, which Crumble
does not draw, because the shift to non-negative coordinates comes before the scale.
"""

CRUMBLE_COORDINATE_OFFSET: tuple[float, float] = (0.0, 0.0)
"""Offset of the map from tqec to Crumble coordinates (see :data:`CRUMBLE_COORDINATE_SCALE`)."""


class QubitLister(NodeWalker):
    def __init__(self, k: int):
        """Keep in memory all the qubits used by the nodes explored.

        Args:
            k: scaling factor used to explore the quantum circuits.

        """
        super().__init__()
        self._k = k
        self._seen_qubits: set[GridQubit] = set()

    @override
    def visit_node(self, node: LayerNode) -> None:
        if not node.is_leaf:
            return
        annotations = node.get_annotations(self._k)
        if annotations.circuit is None:
            raise TQECError("Cannot list qubits without the circuit annotation.")
        self._seen_qubits |= annotations.circuit.qubits

    @property
    def seen_qubits(self) -> set[GridQubit]:
        """Return all the qubits seen when exploring."""
        return self._seen_qubits


class TemplateQubitLister(QubitLister):
    """List qubits used by leaf layers without generating their circuits.

    Equivalent to :class:`QubitLister` but operates directly on the underlying
    templates and plaquettes, so it can run before circuit annotation. Used to
    precompute a qubit map for streaming circuit generation.

    Args:
        k: scaling factor used to explore the quantum circuits.

    """

    @override
    def visit_node(self, node: LayerNode) -> None:
        if not isinstance(node._layer, LayoutLayer):
            return
        self._seen_qubits |= node._layer.qubits(self._k)


class LayerTree:
    def __init__(
        self,
        root: SequencedLayers,
        observable_builder: ObservableBuilder,
        abstract_observables: list[AbstractObservable] | None = None,
        annotations: Mapping[int, LayerTreeAnnotations] | None = None,
        slices_with_temporal_hadamard_layer: set[int] | None = None,
        cultivation_blocks: Mapping[int, Mapping[LayoutPosition2D, CultivationBlock]] | None = None,
    ):
        """Represent a computation as a tree.

        Note:
            It is expected that the root is a
            :class:`~tqec.compile.blocks.layers.composed.sequenced.SequencedLayers`
            with each of its children representing the computation on a timespan
            equivalent to the timespan of a cube.

        Args:
            root: root node of the tree.
            abstract_observables: a list of abstract observables to be compiled into
                observables. If set to ``None``, no observables will be compiled
                into the circuit.
            annotations: a mapping from positive integers representing the value
                of ``k``, the scaling factor, to annotations computed for that
                value of ``k``.
            slices_with_temporal_hadamard_layer: set of z-slice indices that
                contain a temporal Hadamard layer. Used to select the correct
                readout leaf (``leaves[-2]`` instead of ``leaves[-1]``) for
                all observables in those slices, regardless of whether each
                individual observable has its own Hadamard pipe.
            observable_builder: the builder used to compute the qubits included in the logical
                observables.
            cultivation_blocks: the cultivation blocks of the computation, by slice and position.
                Used to include the measurements of the static circuit into the logical observables.

        """
        self._root = LayerNode(root)
        self._abstract_observables = abstract_observables or []
        self._annotations = dict(annotations) if annotations is not None else {}
        self._observable_builder = observable_builder
        self._slices_with_temporal_hadamard_layer = slices_with_temporal_hadamard_layer or set()
        self._cultivation_blocks = cultivation_blocks or {}

        # Tower <i> (from 1, ordered by position then time) gets the observable index M+i-1 and tag
        # msc:<i>, at each of the 3 slices that it spans.
        towers = sorted(
            (
                (z, p)
                for z, blocks in self._cultivation_blocks.items()
                for p, block in blocks.items()
                if block.is_bottom
            ),
            key=lambda tower: (cast(LayoutCubePosition2D, tower[1]).to_block_position(), tower[0]),
        )
        self._cultivation_observables: dict[
            tuple[int, LayoutPosition2D], tuple[BlockPosition2D, int, str]
        ] = {
            (z + dz, p): (
                cast(LayoutCubePosition2D, p).to_block_position(),
                len(self._abstract_observables) + i - 1,
                f"msc:{i}",
            )
            for i, (z, p) in enumerate(towers, start=1)
            for dz in range(3)
        }

    @property
    def _subtree_to_z(self) -> dict[LayerNode, int]:
        """Return the z-slice of each subtree."""
        return {subtree_root: z for z, subtree_root in enumerate(self._root.children)}

    def to_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of ``self``."""
        return {  # pragma: no cover
            "root": self._root.to_dict(),
            "abstract_observables": self._abstract_observables,
            "annotations": {k: annotation.to_dict() for k, annotation in self._annotations.items()},
        }

    def _annotate_circuits(self, k: int, reschedule_measurements: bool = True) -> None:
        self._root.walk(
            AnnotateCircuitOnLayerNode(k, reschedule_measurements=reschedule_measurements)
        )

    def _annotate_qubit_map(self, k: int) -> None:
        self._get_annotation(k).qubit_map = self._get_global_qubit_map(k)

    def _get_global_qubit_map(
        self, k: int, qubit_lister_cls: type[QubitLister] = QubitLister
    ) -> QubitMap:
        qubit_lister = qubit_lister_cls(k)
        self._root.walk(qubit_lister)
        return QubitMap.from_qubits(sorted(qubit_lister.seen_qubits))

    def _annotate_observables(self, k: int) -> None:
        for obs_idx, observable in enumerate(self._abstract_observables):
            annotate_observable(
                self._root,
                k,
                observable,
                obs_idx,
                self._observable_builder,
                self._slices_with_temporal_hadamard_layer,
                self._cultivation_blocks,
            )
        for z, subtree_root in enumerate(self._root.children):
            leaves = get_ordered_leaves(subtree_root)
            blocks = self._cultivation_blocks.get(z, {})
            for position, block in {**self._cultivation_blocks.get(z - 1, {}), **blocks}.items():
                block_position, index, tag = self._cultivation_observables[z, position]
                for i, leaf in enumerate(leaves):
                    _annotate_cultivation_frame_at_node(
                        leaf,
                        position,
                        block,
                        block_position,
                        k,
                        index,
                        ObservableComponent.CULTIVATION,
                        tag,
                        closing=position not in blocks and i == block.GAP_ROUNDS - 1,
                    )

    def _annotate_detectors(
        self,
        k: int,
        manhattan_radius: int = 2,
        detector_database: DetectorDatabase | None = None,
        database_path: Path | None = DEFAULT_DETECTOR_DATABASE_PATH,
        lookback: int = 2,
        parallel_process_count: int = 1,
    ) -> None:
        if manhattan_radius <= 0:
            return  # pragma: no cover
        self._root.walk(
            AnnotateDetectorsOnLayerNode(
                k,
                manhattan_radius,
                detector_database,
                lookback,
                parallel_process_count,
                self._cultivation_blocks,
                self._cultivation_observables,
                self._subtree_to_z,
            )
        )
        # The database will have been updated inside the above function, and here at
        # the end of the computation we save it to file.
        if detector_database is not None and database_path is not None:
            detector_database.to_file(database_path)

    def _annotate_polygons(
        self,
        k: int,
    ) -> None:
        self._root.walk(AnnotatePolygonOnLayerNode(k))  # pragma: no cover

    def generate_crumble_url(
        self,
        k: int,
        manhattan_radius: int = 2,
        detector_database: DetectorDatabase | None = None,
        lookback: int = 2,
        add_polygons: bool = True,
        shift_to_positive: bool = True,
        coordinate_scale: float = CRUMBLE_COORDINATE_SCALE,
        coordinate_offset: tuple[float, float] = CRUMBLE_COORDINATE_OFFSET,
    ) -> str:
        """Generate the Crumble URL of the quantum circuit representing ``self``.

        This method first annotates the tree according to the provided arguments
        and then use these annotations to generate the final quantum circuit and
        convert it to a Crumble URL.

        Args:
            k: scaling factor.
            manhattan_radius: Parameter for the automatic computation of detectors.
                Should be large enough so that flows canceling each other to
                form a detector are strictly contained in plaquettes that are at
                most at a distance of ``manhattan_radius`` from the central
                plaquette. Detector computation runtime grows with this parameter,
                so you should try to keep it to its minimum. A value too low might
                produce invalid detectors.
            detector_database: existing database of detectors that is used to
                avoid computing detectors if the database already contains them.
                Default to `None` which result in not using any kind of database
                and unconditionally performing the detector computation.
            lookback: number of QEC rounds to consider to try to find detectors.
                Including more rounds increases computation time.
            add_polygons: whether to include polygons in the Crumble URL. If
                ``True``, the polygons representing the stabilizers will be generated
                based on the RPNG information of underlying plaquettes and add
                to the Crumble URL.
            shift_to_positive: if ``True``, the resulting circuit is shifted such
                that only qubits with non-negative coordinates are used, with or
                without polygons, because Crumble does not draw negative
                coordinates. Else, the circuit is left as is. The shift is
                applied before ``coordinate_scale`` and ``coordinate_offset``.
            coordinate_scale: factor multiplying the spatial coordinates of the
                qubits and detectors in the Crumble URL. The default maps tqec
                coordinates onto the convention of Crumble's own examples. Any
                float is accepted; :data:`CRUMBLE_COORDINATE_SCALE` says which
                values Crumble handles well.
            coordinate_offset: ``(x, y)`` translation applied after the scaling.
                ``coordinate_scale=1.0`` with a zero offset keeps the coordinates
                left by ``shift_to_positive``.

        Returns:
            a string representing the Crumble URL of the quantum circuit.

        """
        if not add_polygons:
            circuit = self.generate_circuit(
                k,
                include_qubit_coords=True,
                manhattan_radius=manhattan_radius,
                detector_database=detector_database,
                lookback=lookback,
            )
            if shift_to_positive:
                circuit = shift_to_only_positive(circuit)
            circuit = transform_spatial_coordinates(circuit, coordinate_scale, coordinate_offset)
            return str(circuit.to_crumble_url())
        self._generate_annotations(k, manhattan_radius, detector_database, lookback=lookback)
        self._annotate_polygons(k)
        annotations = self._get_annotation(k)
        qubit_map = annotations.qubit_map
        assert qubit_map is not None
        circuits_with_polygons = self._root.generate_circuits_with_potential_polygons(
            k, qubit_map, add_polygons=True
        )
        qubit_map_circuit = qubit_map.to_circuit()
        # The layer circuits carry the detector coordinates, so they get the same
        # shift as the qubit map.
        shifts: list[float] = []
        if shift_to_positive:
            mins, _ = circuit_bounding_box(qubit_map_circuit)
            shifts = [-m for m in mins]
        qubit_map_circuit = transform_spatial_coordinates(
            shift_qubits(qubit_map_circuit, *shifts), coordinate_scale, coordinate_offset
        )
        crumble_url: str = qubit_map_circuit.to_crumble_url() + ";"
        last_polygons: set[Polygon] = set()
        for item in circuits_with_polygons:
            if isinstance(item, stim.Circuit):
                layer_circuit = transform_spatial_coordinates(
                    shift_qubits(item, *shifts), coordinate_scale, coordinate_offset
                )
                circuit_crumble_url = layer_circuit.to_crumble_url().replace(
                    "https://algassert.com/crumble#circuit=", ""
                )
                crumble_url += circuit_crumble_url
                crumble_url += ";"
            else:
                polygons = set(item)
                if polygons == last_polygons:
                    continue
                crumble_url += "".join(polygon.to_crumble_url_string(qubit_map) for polygon in item)
                last_polygons = polygons
        return crumble_url

    def _generate_annotations(
        self,
        k: int,
        manhattan_radius: int = 2,
        detector_database: DetectorDatabase | None = None,
        database_path: Path | None = None,
        lookback: int = 2,
        parallel_process_count: int = 1,
        reschedule_measurements: bool = True,
    ) -> None:
        """Annotate the tree with circuits, qubit maps, detectors and observables."""
        # If already annotated, no need to re-annotate.
        if k in self._annotations:
            return  # pragma: no cover
        # Else, perform all the needed computations.
        self._annotate_circuits(k, reschedule_measurements=reschedule_measurements)
        self._annotate_qubit_map(k)
        # This method will also update the detector_database and save it to disk at database_path.
        self._annotate_detectors(
            k,
            manhattan_radius,
            detector_database,
            database_path,
            lookback,
            parallel_process_count,
        )
        self._annotate_observables(k)

    def generate_circuit(
        self,
        k: int,
        include_qubit_coords: bool = True,
        manhattan_radius: int = 2,
        detector_database: DetectorDatabase | None = None,
        database_path: str | Path | None = DEFAULT_DETECTOR_DATABASE_PATH,
        lookback: int = 2,
        reschedule_measurements: bool = True,
    ) -> stim.Circuit:
        """Generate the quantum circuit representing ``self``.

        This method first annotates the tree according to the provided arguments
        and then use these annotations to generate the final quantum circuit.

        Args:
            k: scaling factor.
            include_qubit_coords: whether to include ``QUBIT_COORDS`` annotations
                in the returned quantum circuit or not. Default to ``True``.
            manhattan_radius: Parameter for the automatic computation of detectors.
                Should be large enough so that flows canceling each other to
                form a detector are strictly contained in plaquettes that are at
                most at a distance of ``manhattan_radius`` from the central
                plaquette. Detector computation runtime grows with this parameter,
                so you should try to keep it to its minimum. A value too low might
                produce invalid detectors.
            detector_database: an instance to retrieve from / store in detectors
                that are computed as part of the circuit generation. If not given,
                the detectors are retrieved from/stored in the provided
                ``database_path``.
            database_path: specify where to save to after the calculation.
                This defaults to :data:`.DEFAULT_DETECTOR_DATABASE_PATH` if
                not specified. If detector_database is None, this method attempts to
                retrieve the database from this location.
            lookback: number of QEC rounds to consider to try to find detectors.
                Including more rounds increases computation time.
            reschedule_measurements: whether to reschedule measurements in a ``LayoutLayer``
                to be in the same moment. Since each plaquette may have its own measurement
                schedule, setting this may be necessary for hardware that requires
                measurements to be synchronous.

        Returns:
            a ``stim.Circuit`` instance implementing the computation described
            by ``self``.

        """
        circuit = stim.Circuit()
        stream = self.generate_circuit_stream(
            k,
            include_qubit_coords,
            manhattan_radius,
            detector_database,
            database_path,
            lookback,
            reschedule_measurements,
        )
        for circ in stream:
            circuit += circ
        return circuit

    def generate_circuit_stream(
        self,
        k: int,
        include_qubit_coords: bool = True,
        manhattan_radius: int = 2,
        detector_database: DetectorDatabase | None = None,
        database_path: str | Path | None = DEFAULT_DETECTOR_DATABASE_PATH,
        lookback: int = 2,
        reschedule_measurements: bool = True,
    ) -> Iterator[stim.Circuit]:
        """Generate the quantum circuit representing ``self``.

        This method first annotates the tree according to the provided arguments
        and then use these annotations to generate the final quantum circuit.

        Args:
            k: scaling factor.
            include_qubit_coords: whether to include ``QUBIT_COORDS`` annotations
                in the returned quantum circuit or not. Default to ``True``.
            manhattan_radius: Parameter for the automatic computation of detectors.
                Should be large enough so that flows canceling each other to
                form a detector are strictly contained in plaquettes that are at
                most at a distance of ``manhattan_radius`` from the central
                plaquette. Detector computation runtime grows with this parameter,
                so you should try to keep it to its minimum. A value too low might
                produce invalid detectors.
            detector_database: an instance to retrieve from / store in detectors
                that are computed as part of the circuit generation. If not given,
                the detectors are retrieved from/stored in the provided
                ``database_path``.
            database_path: specify where to save to after the calculation.
                This defaults to :data:`.DEFAULT_DETECTOR_DATABASE_PATH` if
                not specified. If detector_database is None, this method attempts to
                retrieve the database from this location.
            lookback: number of QEC rounds to consider to try to find detectors.
                Including more rounds increases computation time.
            reschedule_measurements: whether to reschedule measurements in a ``LayoutLayer``
                to be in the same moment. Since each plaquette may have its own measurement
                schedule, setting this may be necessary for hardware that requires
                measurements to be synchronous.

        Returns:
            an iterator of ``stim.Circuit`` instances implementing the computation described
            by ``self``.

        """
        # If already annotated, no need to re-annotate.
        if k in self._annotations:
            annotations = self._get_annotation(k)
            assert annotations.qubit_map is not None
            if include_qubit_coords:
                yield annotations.qubit_map.to_circuit()
            yield from self._root._generate_circuit_stream(
                k, annotations.qubit_map, reschedule_measurements
            )
        else:
            if isinstance(database_path, str):
                database_path = Path(database_path)  # potential type conversion

            is_user_supplied_db = detector_database is not None
            is_default_database_path = database_path == DEFAULT_DETECTOR_DATABASE_PATH

            if not is_user_supplied_db and database_path is not None and database_path.exists():
                try:
                    detector_database = DetectorDatabase.from_file(
                        database_path, recover_on_error=is_default_database_path
                    )
                except TQECError as e:
                    if not is_default_database_path:
                        raise
                    warnings.warn(
                        f"An exception occurred when loading {database_path}: {e}\n"
                        f"Database not opened.",
                        TQECWarning,
                    )
                    detector_database = None

            if detector_database is not None:
                loaded_version = detector_database.version
                current_version = CURRENT_DATABASE_VERSION
                if loaded_version != current_version:
                    if is_user_supplied_db:
                        raise TQECError(
                            f"The provided detector_database is incompatible "
                            f"with the version in the TQEC code you are running. The version of "
                            f"the database is {loaded_version}, while the version in the "
                            f"TQEC code is {current_version}."
                        )
                    elif (
                        database_path is not None
                        and database_path != DEFAULT_DETECTOR_DATABASE_PATH
                    ):
                        raise TQECError(
                            f"The user-provided detector database file at {database_path} is "
                            f"incompatible with the version in the TQEC code you are running. "
                            f"The version of the user-provided database file is {loaded_version}, "
                            f"while the version in the TQEC code is {current_version}."
                        )
                    else:  # using the default database at DEFAULT_DETECTOR_DATABASE_PATH
                        warnings.warn(
                            f"The default detector database that you have saved on your system is "
                            f"out of date (version {loaded_version}). The version in the TQEC code "
                            f"you are running is newer (version {current_version}). The database "
                            "will be regenerated.",
                            TQECWarning,
                        )
                        detector_database = DetectorDatabase()

            # Enable parallel processing only if the detector database is empty or None,
            # as current parallelization is effective only in this case.
            # If we later support efficient parallelism with a populated database,
            # we will expose the parallel_count parameter to users.
            parallel_process_count = (
                cpu_count() // 2 + 1
                if (detector_database is None or len(detector_database) == 0)
                else 1
            )

            qubit_map = self._get_global_qubit_map(k, TemplateQubitLister)
            self._get_annotation(k).qubit_map = qubit_map

            detectors_walker = (
                AnnotateDetectorsOnLayerNode(
                    k,
                    manhattan_radius,
                    detector_database,
                    lookback,
                    parallel_process_count,
                    self._cultivation_blocks,
                    self._cultivation_observables,
                    self._subtree_to_z,
                )
                if manhattan_radius > 0
                else None
            )

            annotations = self._get_annotation(k)
            assert annotations.qubit_map is not None

            if include_qubit_coords:
                yield annotations.qubit_map.to_circuit()

            ctx = AnnotationContext(
                detectors_walker,
                self._subtree_to_z,
                self._abstract_observables,
                self._observable_builder,
                self._slices_with_temporal_hadamard_layer,
                self._cultivation_blocks,
                self._cultivation_observables,
            )

            try:
                yield from self._root._generate_circuit_stream(
                    k, annotations.qubit_map, reschedule_measurements, ctx
                )
            finally:
                # The database will have been updated inside the above function
                # with AnnotateDetectorsOnLayerNode, and here at the end of the
                # computation we save it to file.
                if detector_database is not None and database_path is not None:
                    detector_database.to_file(database_path)

    def _get_annotation(self, k: int) -> LayerTreeAnnotations:
        return self._annotations.setdefault(k, LayerTreeAnnotations())

    def layers_to_svg(
        self,
        k: int,
        errors: Sequence[stim.ExplainedError] = tuple(),
        show_observable: int | None = None,
    ) -> list[str]:
        """Visualize the layers as a list of SVG strings.

        Args:
            k: scaling factor.
            errors: a sequence of errors to be drawn on the layers. Each error
                is visualised with a cross. The cross colour follows the XYZ=RGB
                convention, and the moment index at which the error takes place
                is written above the cross (an error is always scheduled at the
                end of the moment, so any operation applied at the same moment
                is applied before the error).
            show_observable: the index of the observable to be drawn on the layers.
                If set to ``None``, no observable will be shown. If set to an
                integer, the observable with that index will be shown. The
                observable is represented as the set of included measurements.
                A yellow star on the plaquette vertex indicates a data qubit
                readout, while a star on the plaquette face indicates a
                stabilizer measurements.

        Returns:
            a list of SVG strings representing the layers of the tree.

        """
        # Warning explicitly disabled because this intended and the only way to
        # avoid the costly svg import.
        from tqec.visualisation.computation.tree import LayerVisualiser  # noqa: PLC0415

        if show_observable is not None and show_observable >= len(self._abstract_observables):
            raise TQECError(
                f"{show_observable:=} is out of range for the number of "
                f"abstract observables ({len(self._abstract_observables)})."
            )
        annotations = self._annotations.get(k, LayerTreeAnnotations())
        tl, br = (
            annotations.qubit_map.qubit_bounds()
            if annotations.qubit_map is not None
            else (None, None)
        )
        # Note: if the top-left and bottom-right qubits are not None, we just computed them from
        # the resulting circuit. We want to stick to the regular plaquette grid, and that might not
        # be the case here because boundary plaquettes might not use the extremal data-qubits.
        # As data-qubits are located on odd coordinates, we just ensure that the boundary
        # coordinates are odd, flooring or ceiling to the closest odd coordinates depending on the
        # boundary to make sure we extended the viewport (and not reduce it).
        if tl is not None:
            tl = GridQubit(tl.x - 1 if tl.x % 2 == 0 else tl.x, tl.y - 1 if tl.y % 2 == 0 else tl.y)
        if br is not None:
            br = GridQubit(br.x + 1 if br.x % 2 == 0 else br.x, br.y + 1 if br.y % 2 == 0 else br.y)
        visualiser = LayerVisualiser(
            k, errors, show_observable, top_left_qubit=tl, bottom_right_qubit=br
        )
        self._root.walk(visualiser)
        return visualiser.visualisations
