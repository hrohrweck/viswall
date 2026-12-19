# Root Makefile — developer entry points.
#
# `make e2e [VARS]` runs the E2E harness (tests/e2e/run_e2e.sh). Variables set
# on the make command line or in the environment are exported to the recipe,
# so the runner sees them. Full contract: tests/e2e/README.md.

.PHONY: e2e

e2e:
	@tests/e2e/run_e2e.sh
