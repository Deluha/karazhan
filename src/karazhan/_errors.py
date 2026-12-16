"""Moroes' and the tower's expected failures: typed errors the Opera renders as one line."""


class KarazhanError(Exception):
    """Base of every failure Karazhan expects; the command line prints its message and exits 1."""


class TowerNotFoundError(KarazhanError):
    """No tower was found where one was looked for."""


class TowerExistsError(KarazhanError):
    """A tower already exists where one was to be created."""


class ConfigError(KarazhanError):
    """The configuration file or an environment variable holds something not accepted."""
