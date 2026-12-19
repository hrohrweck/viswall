# E2E-mail-437

- Key: mail|ollama-no-profile-unbounded-model-pull
- Capability: mail
- Layer: deployment
- Severity: major
- Status: open
- Stack: hrohrweck/Automatic-testing @ 98441a0
- Repro: `grep -n ollama deployments/docker/docker-compose.yml`
- Artifacts: (none)

## Expected

Heavyweight optional services (local LLM inference and its model download) are profile-gated so a plain `up` never starts them.

## Observed

`ollama` (:164-180) and `ollama-pull` (:376-391) define no `profiles:` key, so plain `docker compose up` starts both: ollama-pull loops `curl -X POST /api/pull qwen3.5:9b` (:384) until the multi-GB model download succeeds — an unbounded pull loop triggered by any `up`, including manager-only intentions. By contrast api-gateway reaches Ollama via ${OLLAMA_URL:-http://ollama:11434} (:44), so the pull side is the only uncontrolled part.

## Advisory suggestion (unverified)

Profile-gate ollama + ollama-pull (e.g. profile 'llm'), matching the mail profile pattern.

## Evidence

(none)
