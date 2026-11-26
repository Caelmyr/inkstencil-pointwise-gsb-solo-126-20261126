"""Mesh-opening measurement is exposed through the stripe-bundle routines."""

from .stripes import find_bundle, measure_transect

analyze_mesh = find_bundle
detect_mesh_bundle = find_bundle
measure_mesh = measure_transect

__all__ = [
    "find_bundle", "measure_transect", "analyze_mesh",
    "detect_mesh_bundle", "measure_mesh",
]
