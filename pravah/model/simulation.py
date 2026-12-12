"""Track rainfall, drainage, and pooled water on one synthetic street."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class FloodStep:
    elapsed_minutes: float
    rain_l: float
    drained_l: float
    stored_l: float
    depth_cm: float


def simulate_street(
    rainfall_mm_per_step: Iterable[float],
    *,
    step_minutes: float,
    catchment_m2: float,
    pool_m2: float,
    drain_capacity_lph: float,
) -> list[FloodStep]:
    """Start dry. Assume all rain reaches a fixed pool with one drain."""
    for name, value in (
        ("step_minutes", step_minutes),
        ("catchment_m2", catchment_m2),
        ("pool_m2", pool_m2),
    ):
        if not isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and greater than zero")
    if not isfinite(drain_capacity_lph) or drain_capacity_lph < 0:
        raise ValueError("drain_capacity_lph must be finite and nonnegative")

    drain_limit_l = drain_capacity_lph * (step_minutes / 60)
    stored_l = 0.0
    steps = []
    for step, rain_mm in enumerate(rainfall_mm_per_step, start=1):
        if not isfinite(rain_mm) or rain_mm < 0:
            raise ValueError(f"rainfall at step {step} must be finite and nonnegative")
        # One millimetre of rain on one square metre is one litre.
        rain_l = rain_mm * catchment_m2
        available_l = stored_l + rain_l
        drained_l = min(drain_limit_l, available_l)
        stored_l = available_l - drained_l
        # Litres per square metre gives millimetres of depth.
        depth_cm = stored_l / pool_m2 / 10
        steps.append(
            FloodStep(
                elapsed_minutes=step * step_minutes,
                rain_l=rain_l,
                drained_l=drained_l,
                stored_l=stored_l,
                depth_cm=depth_cm,
            )
        )
    return steps


def main() -> None:
    print("Synthetic example: 10 mm of rain over the same 100 m² street")
    for label, rainfall in (
        ("60-minute storm", (2.5, 2.5, 2.5, 2.5)),
        ("30-minute storm, then dry", (5, 5, 0, 0)),
    ):
        steps = simulate_street(
            rainfall,
            step_minutes=15,
            catchment_m2=100,
            pool_m2=20,
            drain_capacity_lph=600,
        )
        print(f"\n{label}")
        print("Elapsed (min)   Rain (L)   Drained (L)   Stored (L)   Depth (cm)")
        for step in steps:
            print(
                f"{step.elapsed_minutes:13g} {step.rain_l:10g}"
                f" {step.drained_l:13g} {step.stored_l:12g} {step.depth_cm:12g}"
            )


if __name__ == "__main__":
    main()
