"""Compatibility spelling for stripe-bundle detection."""

from .stripes import (
    angle_delta,
    angle_vectors,
    find_bundle,
    find_bundle as analyze_bundle,
    find_bundle as detect_bundle,
    measure_transect,
    measure_transect as measure_bundle,
    measure_transect as measure_strips,
)

__all__ = [
    "angle_delta", "angle_vectors", "find_bundle", "analyze_bundle",
    "detect_bundle", "measure_transect", "measure_bundle", "measure_strips",
]
