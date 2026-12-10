"""A capacity-limited drainage graph with junction storage and surface overflow."""

from dataclasses import dataclass, replace
from math import isfinite


@dataclass(frozen=True)
class Junction:
    name: str
    row: int
    column: int
    inlet_lps: float
    storage_l: float


@dataclass(frozen=True)
class Pipe:
    source: int
    target: int | None  # None means an outfall beyond the study area.
    capacity_lps: float


@dataclass(frozen=True)
class NetworkStep:
    surface_l: list[float]
    junctions_l: list[float]
    outfall_l: float
    overflow_l: float
    intake_by_junction_l: list[float]
    overflow_by_junction_l: list[float]


@dataclass(frozen=True)
class DrainageNetwork:
    junctions: tuple[Junction, ...]
    pipes: tuple[Pipe, ...]

    def with_blocked_outfalls(self) -> "DrainageNetwork":
        """Close every outfall while keeping the inlets, storage, and internal pipes."""
        if not any(pipe.target is None and pipe.capacity_lps > 0 for pipe in self.pipes):
            raise ValueError("Blocking outfalls needs a network with at least one open outfall.")
        pipes = tuple(replace(pipe, capacity_lps=0) if pipe.target is None else pipe for pipe in self.pipes)
        return replace(self, pipes=pipes)

    def validate(self, rows: int, columns: int) -> None:
        if not self.junctions:
            raise ValueError("The drainage network must have at least one junction.")
        if len({node.name for node in self.junctions}) != len(self.junctions):
            raise ValueError("Junction names must be unique.")
        if len({(node.row, node.column) for node in self.junctions}) != len(self.junctions):
            raise ValueError("Use one network junction per terrain cell.")
        for node in self.junctions:
            if not (0 <= node.row < rows and 0 <= node.column < columns):
                raise ValueError(f"Junction {node.name} is outside the terrain grid.")
            if not all(isfinite(value) and value >= 0 for value in (node.inlet_lps, node.storage_l)):
                raise ValueError(f"Junction {node.name} needs finite, nonnegative capacity and storage.")
        if len({pipe.source for pipe in self.pipes}) != len(self.pipes):
            raise ValueError("Use at most one outgoing pipe per junction.")
        for pipe in self.pipes:
            if not 0 <= pipe.source < len(self.junctions) or (
                pipe.target is not None and not 0 <= pipe.target < len(self.junctions)
            ):
                raise ValueError("Every pipe end must be a known junction or the outfall.")
            if pipe.source == pipe.target:
                raise ValueError("A pipe cannot lead back to its own junction.")
            if not isfinite(pipe.capacity_lps) or pipe.capacity_lps < 0:
                raise ValueError("Pipe capacity must be finite and nonnegative.")

    def step(
        self, surface_l: list[float], junctions_l: list[float], *, columns: int, step_minutes: float
    ) -> NetworkStep:
        """Accept runoff, route one pipe hop, then spill excess junction water."""
        seconds = step_minutes * 60
        surface = surface_l.copy()
        available = junctions_l.copy()
        cells = [node.row * columns + node.column for node in self.junctions]
        intake_by_junction = []
        for index, (node, cell) in enumerate(zip(self.junctions, cells)):
            intake_l = min(surface[cell], node.inlet_lps * seconds)
            surface[cell] -= intake_l
            available[index] += intake_l
            intake_by_junction.append(intake_l)

        # Use only water already available at the start of this routing pass.
        # Arrivals can move along a downstream pipe on the next step.
        stored = available.copy()
        outfall_l = 0.0
        for pipe in self.pipes:
            moved_l = min(available[pipe.source], pipe.capacity_lps * seconds)
            stored[pipe.source] -= moved_l
            if pipe.target is None:
                outfall_l += moved_l
            else:
                stored[pipe.target] += moved_l

        overflow_by_junction = []
        for index, (node, cell) in enumerate(zip(self.junctions, cells)):
            spilled_l = max(0.0, stored[index] - node.storage_l)
            stored[index] -= spilled_l
            surface[cell] += spilled_l
            overflow_by_junction.append(spilled_l)
        return NetworkStep(
            surface, stored, outfall_l, sum(overflow_by_junction), intake_by_junction, overflow_by_junction,
        )
