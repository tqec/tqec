import itertools
from collections import defaultdict
from pathlib import Path
from typing import ClassVar, Final

import numpy
import stim

from tqec.circuit.measurement import Measurement
from tqec.circuit.qubit import GridQubit
from tqec.circuit.qubit_map import QubitMap
from tqec.circuit.schedule import ScheduledCircuit
from tqec.compile.detectors import Detector
from tqec.plaquette import Plaquette, PlaquetteQubits
from tqec.plaquette.debug import DrawPolygon, PlaquetteDebugInformation
from tqec.plaquette.rpng import PauliBasis
from tqec.utils import Orientation, TQECError
from tqec.utils.coordinates import StimCoordinates


def _batched(iterable, n):
    it = iter(iterable)
    while chunk := tuple(itertools.islice(it, n)):
        yield chunk


class CultivationCircuit:
    PREFIX: str = "MSC"

    _STATIC_CIRCUIT: Path = Path(__file__).parent / "hirano-msc-ls-static-circuit.stim"
    """The path to the static cultivation circuit to be loaded.

    Several assumptions are made about it, some of which are checked at loading-time:
    - It contains the five stages; injection+superdense+doublecheck+teleportation+destruction
    - It is made up of 64 moments; slicing against the QEC schedules requires padding moments
    - It contains a complete set of DETECTOR annotations
    - The final measurements of the stabilizers of the source patch are tagged ``magic-stabilizers``
    - It contains three OBSERVABLE_INCLUDE annotations, identified by their tag:
      - ``x-corrections``: records of the X byproduct, flipping the Z part of the observable
      - ``z-corrections``: records of the Z byproduct, flipping the X part of the observable
      - ``observable``: the representative of the cultivated logical, as Pauli targets
    """
    _STATIC_MOMENTS: int = 64
    """The number of moments the static circuit should contain before padding"""

    _CORRECTIONS: ClassVar[dict[PauliBasis, str]] = {
        PauliBasis.X: "z-corrections",
        PauliBasis.Z: "x-corrections",
    }
    """The tag of the corrections flipping each part of the observable"""
    _REPRESENTATIVE: ClassVar[str] = "observable"
    """The tag of the OBSERVABLE_INCLUDE providing the representative"""
    _MAGIC_STABILIZERS: ClassVar[str] = "magic-stabilizers"
    """The tag of the final measurements of the stabilizers in the source Surface Code patch"""
    _STEANE_ANCHOR: tuple[float, float] = (3.0, 1.0)
    """The location where the Steane Code patch (i.e. d=3 color code) is anchored"""
    _STEANE_CORNER: tuple[float, float] = (5.5, 7.5)
    """The offset from the anchor to the bottom right corner of the source Surface Code patch"""
    SOURCE_DISTANCE: Final[int] = 5
    """The distance of the source Surface Code patch at the end of the static cultivation circuit"""

    # fmt: off
    _PATCH: ClassVar[list[int]] = [
        40,  9, 17, 18, 56, 61, 30, 67, 31, 32, 68, 33, 34, 66, 29,
        24, 55, 16,  8, 39,  6, 38,  5,  4, 37,  0, 36, 35,  1,
    ]
    """The qubits selected to draw the patch as a polygon in the generated circuit"""
    # fmt: on

    def __init__(self, orientation: Orientation, mirrored: bool, schedule_size: int):
        """Prepare the sliced static cultivation circuit.

        Args:
            orientation: describes the color of the patches boundaries in the XZ and YZ planes.
            mirrored: indicates whether the patches are mirrored or not.
            schedule_size: the size of the schedule for the slicing.

        """
        self._orientation = orientation
        self._mirrored = mirrored
        self._schedule_size = schedule_size

        anchor = numpy.array(CultivationCircuit._STEANE_ANCHOR)
        corner = numpy.array(CultivationCircuit._STEANE_CORNER)

        loaded = stim.Circuit.from_file(CultivationCircuit._STATIC_CIRCUIT)

        # Prepare the static circuit (Injection+Superdense+Doublecheck+Teleportation+Destruction).

        header = stim.Circuit()
        content = stim.Circuit()

        records: list[tuple[int, int]] = []  # (moment, qubit) of every measurement
        includes: dict[str, tuple[int, list[stim.GateTarget]]] = {}
        detectors: list[tuple[int, list[stim.GateTarget], str]] = []
        stabilizers: set[int] = set()
        moment: int = 0
        for instruction in loaded.flattened():
            assert isinstance(instruction, stim.CircuitInstruction)
            if instruction.name == "QUBIT_COORDS":
                location = numpy.array(instruction.gate_args_copy())
                position = 2 * (location - (anchor + corner))
                if orientation == Orientation.VERTICAL:
                    position[0], position[1] = position[1], position[0]
                elif mirrored:
                    position[0] = -position[0]
                header.append("QUBIT_COORDS", instruction.targets_copy(), position)
            elif instruction.name == "DETECTOR":
                detectors.append((len(records), instruction.targets_copy(), instruction.tag))
            elif instruction.name == "OBSERVABLE_INCLUDE":
                role = CultivationCircuit.__include_role(instruction)
                if role in includes:
                    raise TQECError(
                        f"Duplicate OBSERVABLE_INCLUDE[{role}] in "
                        f"{CultivationCircuit._STATIC_CIRCUIT.name}."
                    )
                includes[role] = (len(records), instruction.targets_copy())
            else:
                if instruction.name == "TICK":
                    moment += 1
                elif stim.gate_data(instruction.name).produces_measurements:
                    records.extend((moment, target.value) for target in instruction.targets_copy())
                    if CultivationCircuit._MAGIC_STABILIZERS in instruction.tag.split(","):
                        stabilizers.update(target.value for target in instruction.targets_copy())
                content.append(instruction)

        if not stabilizers:
            raise TQECError(
                f"No measurement tagged {CultivationCircuit._MAGIC_STABILIZERS} in "
                f"{CultivationCircuit._STATIC_CIRCUIT.name}."
            )

        missing = {*CultivationCircuit._CORRECTIONS.values(), CultivationCircuit._REPRESENTATIVE}
        missing -= includes.keys()
        if missing:
            raise TQECError(
                f"Missing OBSERVABLE_INCLUDE{sorted(missing)} in "
                f"{CultivationCircuit._STATIC_CIRCUIT.name}."
            )

        # Validate the number of non-empty moments in the static circuit.
        moment_count = sum(1 for _ in ScheduledCircuit.from_circuit(content).scheduled_moments)
        if moment_count != CultivationCircuit._STATIC_MOMENTS:
            raise TQECError(
                f"Expected {CultivationCircuit._STATIC_MOMENTS} moments in "
                f"{CultivationCircuit._STATIC_CIRCUIT.name}, found {moment_count}."
            )

        # Insert padding moments at the start so the static circuit ends on a round boundary.
        padding_amount = -moment_count % schedule_size
        padding = stim.Circuit()
        for _ in range(padding_amount):
            padding.append("SHIFT_COORDS", [], [])
            padding.append("TICK", [])

        self._circuit = ScheduledCircuit.from_circuit(header + padding + content)
        records = [(m + padding_amount, q) for m, q in records]

        self._observable_representative = CultivationCircuit.__parse_representative(
            includes[CultivationCircuit._REPRESENTATIVE][1], self._circuit.qubit_map, orientation
        )
        self._observable_frame = {
            basis: self.__to_frame(
                [includes[role][0] + t.value for t in includes[role][1]], records, schedule_size
            )
            for basis, role in CultivationCircuit._CORRECTIONS.items()
        }
        self._detectors = tuple(
            (self.__to_detector([count + t.value for t in targets], records), tag)
            for count, targets, tag in detectors
        )
        self._bridging_detectors = tuple(
            Detector(frozenset({Measurement(q, -1), Measurement(q, -2)}), StimCoordinates(q.x, q.y))
            for q in sorted(self._circuit.qubit_map.i2q[i] for i in stabilizers)
        )

        self._plaquettes = CultivationCircuit.__slice_into_plaquettes(
            self._circuit, orientation, mirrored, schedule_size
        )

    @property
    def observable_frame(self) -> dict[PauliBasis, dict[int, frozenset[Measurement]]]:
        """Return, for each part (X or Z) of the observable, the frame of its corrections."""
        return {basis: dict(frame) for basis, frame in self._observable_frame.items()}

    @property
    def detectors(self) -> tuple[tuple[Detector, str], ...]:
        """Return the detectors (and their tag), relative to the end of the static circuit."""
        return self._detectors

    @property
    def bridging_detectors(self) -> tuple[Detector, ...]:
        """Return the detectors between the source stabilizers and the first round of expansion."""
        return self._bridging_detectors

    def __to_detector(self, indices: list[int], records: list[tuple[int, int]]) -> Detector:
        """Convert indices of ``records`` into a detector relative to the end of the circuit.

        The detector is located on the qubit of its latest measurement.
        """
        i2q = self._circuit.qubit_map.i2q
        latest = i2q[records[max(indices)][1]]
        return Detector(
            frozenset(
                Measurement(i2q[q], -(1 + sum(1 for _, r in records[index + 1 :] if r == q)))
                for index in indices
                for q in [records[index][1]]
            ),
            StimCoordinates(latest.x, latest.y),
        )

    @staticmethod
    def __include_role(instruction: stim.CircuitInstruction) -> str:
        """Return the role of an OBSERVABLE_INCLUDE among its comma-separated tags."""
        known = {*CultivationCircuit._CORRECTIONS.values(), CultivationCircuit._REPRESENTATIVE}
        roles = known.intersection(instruction.tag.split(","))
        if len(roles) != 1:
            raise TQECError(
                f"Expected exactly one of {sorted(known)} in the tag of "
                f"OBSERVABLE_INCLUDE[{instruction.tag}] "
                f"in {CultivationCircuit._STATIC_CIRCUIT.name}."
            )
        return roles.pop()

    def __to_frame(
        self, indices: list[int], records: list[tuple[int, int]], schedule_size: int
    ) -> dict[int, frozenset[Measurement]]:
        """Convert indices of ``records`` into measurements, grouped by layer.

        The offset of each measurement is relative to the end of the layer it occurs in.
        """
        frame: dict[int, set[Measurement]] = {}
        for index in sorted(indices):
            moment, qubit = records[index]
            layer = moment // schedule_size
            later = sum(
                1 for m, q in records[index + 1 :] if q == qubit and m // schedule_size == layer
            )
            measurement = Measurement(self._circuit.qubit_map.i2q[qubit], -(later + 1))
            frame.setdefault(layer, set()).add(measurement)
        return {layer: frozenset(ms) for layer, ms in frame.items()}

    @property
    def observable_representative(self) -> dict[GridQubit, PauliBasis]:
        """Return the representative of the cultivated logical, as measured by the final MPP."""
        return dict(self._observable_representative)

    @property
    def plaquettes(self) -> tuple[Plaquette, ...]:
        """Return the plaquettes that constitute this circuit."""
        return self._plaquettes

    @staticmethod
    def __slice_into_plaquettes(
        circuit: ScheduledCircuit, orientation: Orientation, mirrored: bool, schedule_size: int
    ) -> tuple[Plaquette, ...]:
        """Slice a circuit into pieces of the required size."""
        moment_count = sum(1 for _ in circuit.scheduled_moments)
        if moment_count % schedule_size != 0:
            raise TQECError(
                f"The static cultivation circuit ({moment_count} moments) cannot be sliced into "
                f"whole rounds of {schedule_size} moments."
            )

        label = ("M" if mirrored else "") + orientation.name[0]
        patch = DrawPolygon(
            {PauliBasis.Y: [circuit.qubit_map.i2q[i] for i in CultivationCircuit._PATCH]}
        )

        plaquettes: list[Plaquette] = []
        for index, moments in enumerate(_batched(circuit.scheduled_moments, schedule_size)):
            subcircuit = ScheduledCircuit(
                [m for _, m in moments], list(range(schedule_size)), circuit.qubit_map
            )
            plaquettes.append(
                Plaquette(
                    f"{CultivationCircuit.PREFIX}_{label}_{index}",
                    PlaquetteQubits([], sorted(subcircuit.qubits)),
                    subcircuit,
                    debug_information=PlaquetteDebugInformation(draw_polygons=patch),
                )
            )

        return tuple(plaquettes)

    @staticmethod
    def __parse_representative(
        targets: list[stim.GateTarget], qubit_map: QubitMap, orientation: Orientation
    ) -> dict[GridQubit, PauliBasis]:
        """Convert the targets of an MPP into a logical observable.

        The representative observable is expected to be L-shaped: a Y on the corner,
        from which an arm of X and an arm of Z extend along the two axes,
        each spanning ``SOURCE_DISTANCE`` qubits.
        """
        distance = CultivationCircuit.SOURCE_DISTANCE

        representative: dict[GridQubit, PauliBasis] = {}
        for target in targets:
            if target.is_x_target:
                representative[qubit_map.i2q[target.value]] = PauliBasis.X
            elif target.is_y_target:
                representative[qubit_map.i2q[target.value]] = PauliBasis.Y
            elif target.is_z_target:
                representative[qubit_map.i2q[target.value]] = PauliBasis.Z

        qubits: dict[PauliBasis, list[GridQubit]] = defaultdict(list)
        for q, basis in representative.items():
            qubits[basis].append(q)

        if len(qubits[PauliBasis.Y]) != 1:
            raise TQECError(
                f"Expected an L-shaped Y-observable representative of distance {distance} "
                f"in {CultivationCircuit._STATIC_CIRCUIT.name} [#Y != 1]."
            )
        qy = qubits[PauliBasis.Y][0]

        if len(qubits[PauliBasis.X]) != distance - 1:
            raise TQECError(
                f"Expected an L-shaped Y-observable representative of distance {distance} "
                f"in {CultivationCircuit._STATIC_CIRCUIT.name} [#X != {distance - 1}]."
            )
        if not all(
            qx.x == qy.x if orientation == Orientation.HORIZONTAL else qx.y == qy.y
            for qx in qubits[PauliBasis.X]
        ):
            raise TQECError(
                f"Expected an L-shaped Y-observable representative of distance {distance} "
                f"in {CultivationCircuit._STATIC_CIRCUIT.name} [line(qx) != line(qy)]."
            )

        if len(qubits[PauliBasis.Z]) != distance - 1:
            raise TQECError(
                f"Expected an L-shaped Y-observable representative of distance {distance} "
                f"in {CultivationCircuit._STATIC_CIRCUIT.name} [#Z != {distance - 1}]."
            )
        if not all(
            qz.y == qy.y if orientation == Orientation.HORIZONTAL else qz.x == qy.x
            for qz in qubits[PauliBasis.Z]
        ):
            raise TQECError(
                f"Expected an L-shaped Y-observable representative of distance {distance} "
                f"in {CultivationCircuit._STATIC_CIRCUIT.name} [line(qz) != line(qy)]."
            )

        return representative
