"""The Opera: the ``karazhan`` command line.

A command parses its arguments, calls the engine and renders the result; it holds no other logic.
"""

import click

from karazhan import __version__


@click.group()
@click.version_option(__version__, prog_name="karazhan", message="%(prog)s %(version)s")
def main() -> None:
    """Karazhan: a local-first knowledge library."""
