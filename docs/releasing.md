# Releasing

Releases are deliberate maintainer actions. CI builds and tests artifacts but
does not publish packages, create tags, or access release credentials.

## Checklist

1. Start from a clean working tree on the intended release commit.
2. Confirm `pyproject.toml` and `src/localharness/__init__.py` contain the same
   semantic version.
3. Move relevant entries from `Unreleased` in `CHANGELOG.md` to a dated version
   heading.
4. Run the dependency-free unit suite and local verification:

   ```console
   python -m unittest discover -s tests -v
   lh verify
   ```

5. Run the checked-in ranking regression gate:

   ```console
   lh benchmark-suite benchmarks/cases.json \
     --min-file-recall 1.0 \
     --min-symbol-recall 1.0 \
     --format json
   ```

6. Build a wheel into a temporary directory, install it into a fresh virtual
   environment, and smoke-test both `lh` and `localharness` entry points.
7. Confirm the wheel contains the MIT license and no `.localharness` state,
   caches, benchmark output, credentials, or repository-only test fixtures.
8. Wait for all platform, optional tree-sitter, ranking, and package CI jobs.
9. Only then create a signed or annotated version tag and publish through the
   maintainer-approved release channel.

Record the release commit, artifact hashes, Python version, and CI run in the
release notes. Publishing and credential handling intentionally remain outside
repository scripts.
