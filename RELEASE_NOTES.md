# Release notes

All notable changes to Karazhan are recorded here, in the form of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/);
while the version is 0.x, a minor release may break a public item, and the entry says so.

## [Unreleased]

### Added

- The `karazhan` package and command: `karazhan --version` and `python -m karazhan`. Python 3.11 to 3.14 on
  Linux, macOS and Windows; SQLite 3.37.2 or later.
- The stability policy in `README.md`: what is public, and how it may change while the version is 0.x.
- The engineering base: a locked development environment set up by `tools/setup_dev_env.py`; lint, format,
  strict type and test gates with an offline guard and a 90 % branch-coverage floor, run together by
  `tools/verify.py`; pre-commit hooks with a secret scan; CI on every supported platform and Python version;
  a release pipeline that publishes to PyPI by trusted publishing with attestations.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and `SECURITY.md`.

### Changed

- The project is named Karazhan; it was planned as Project Karazhan.

[Unreleased]: https://github.com/Deluha/karazhan/commits/main
