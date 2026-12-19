# E2E-deploy-495

- Key: deploy|test_bootstrap_migrations.py::test_model_migration_zero_diff
- Capability: deploy
- Layer: migrations
- Severity: blocker
- Status: refixed
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `tests/e2e/.venv/bin/python -m pytest tests/e2e/test_bootstrap_migrations.py::test_model_migration_zero_diff -q`
- Artifacts:
  - tests/e2e/runs/20261219013130-d7f4/artifacts/migrations_autogenerate_diff.txt

## Expected

`alembic check` against the live database reports zero pending upgrade operations: shared/models.py matches the schema produced by the migration chain (alembic upgrade head).

## Observed

Model/migration drift, three deltas:
1. llm_models.provider_id FK: the migration chain created it WITHOUT ondelete=CASCADE; the model declares CASCADE (remove_fk llm_models_provider_id_fkey + add_fk).
2. ix_mail_aliases_source index exists in the models but no migration creates it (remove_index).
3. qos_policies.interface_id FK exists in the models but no migration creates it (add_fk).
Known deferred item: the docstring of migration cd52fd4f0cd2 records this pre-existing drift as 'todo 21' — deliberate, but every future autogenerate sees it until a dedicated migration reconciles the three deltas.

## Advisory suggestion (unverified)

Add one reconciliation migration: recreate llm_models.provider_id with ondelete=CASCADE, create ix_mail_aliases_source, add qos_policies.interface_id — then todo 21 can be closed.

## Evidence

- 2026-12-19T01:31:59+00:00 :: FAILED: New upgrade operations detected: remove_fk llm_models_provider_id_fkey (ondelete CASCADE), add_fk llm_models.provider_id, remove_index ix_mail_aliases_source, add_fk qos_policies.interface_id
- 2026-12-19T09:05:00+00:00 :: REFIXED: reconciliation migration `c41d7e9b5a02` adds the `qos_policies.interface_id` FK (orphan-safe NULLing first); model alignment closes the other two deltas (`llm_models.provider_id` now declares `ondelete="CASCADE"` as the chain has it, `MailAlias.source` now declares `index=True` as the chain creates it). `alembic check` over the full chain reports zero operations; `test_model_migration_zero_diff` green.
