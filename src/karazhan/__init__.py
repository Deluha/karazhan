"""Karazhan: a local-first knowledge library that returns ranked, cited passages."""

from importlib.metadata import version as _distribution_version

__version__: str = _distribution_version("karazhan")

__all__ = ["__version__"]
