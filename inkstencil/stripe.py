"""Singular module alias for :mod:`inkstencil.stripes`."""

from .stripes import *  # noqa: F401,F403
from .stripes import find_bundle, measure_transect

__all__ = ["find_bundle", "measure_transect"]
