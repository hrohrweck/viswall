# Viswall E2E test suite

Capability-driven end-to-end tests for the viswall appliance. The suite
runs in its own virtualenv with exactly three dependencies: `pytest`,
`pyyaml`, `httpx`.

## Layout

| Path | Purpose |
|---|---|
| `manifest.yaml` | Capability records: services, test files, surfaces, tier, notes |
| `lib/manifest.py` | Manifest loader and validator (typed errors) |
| `lib/test_manifest.py` | Tests for the loader itself |
| `pytest.ini` | Registers one marker per capability plus tier markers `container`, `vm`, `docs` |
| `conftest.py` | `--capabilities` collection filter |
| `test_<capability>_placeholder.py` | Scaffolding no-ops (replaced by T8/T9/T12/T13) |
| `runs/` | Scratch output of runs (gitignored) |

Every capability is one pytest marker. `test_dhcp_placeholder.py` exists
only so collection and validation stay consistent: **dhcp is a scope
gap**, the `dhcp-service` is commented out of
`deployments/docker/docker-compose.yml` and has no runtime (recorded in
`manifest.yaml` with `gap: true`, not a defect).

## Setup

```bash
/usr/bin/python3.12 -m venv tests/e2e/.venv
tests/e2e/.venv/bin/pip install pytest pyyaml httpx
```

## Running

```bash
# Everything (placeholders + manifest loader tests today)
tests/e2e/.venv/bin/python -m pytest tests/e2e

# One capability
tests/e2e/.venv/bin/python -m pytest tests/e2e -m firewall
tests/e2e/.venv/bin/python -m pytest tests/e2e --capabilities firewall,dhcp

# By tier
tests/e2e/.venv/bin/python -m pytest tests/e2e -m vm
```

`--capabilities` (conftest) filters collection by capability markers and
rejects unknown capability names; `-m` is stock pytest marker filtering.

## Manifest validation

`tests/e2e/.venv/bin/python -m pytest tests/e2e/lib/test_manifest.py`
validates the real manifest on every run: unknown capability names,
references to services missing from the compose file, and test files that
do not exist all fail with named errors
(`ManifestCapabilityError`, `ManifestServiceError`,
`ManifestTestFileError`).
