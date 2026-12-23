# Parity harness

Proves the new backend behaves like the old NestJS backend. Same scenarios run against both.

## Pieces

| File | What it does |
|---|---|
| `scenarios/g1..g7_*.py` | 20 scenarios, 441 HTTP steps, in port order. Later steps reuse ids captured from earlier responses |
| `scenarios/chat_questions.json` | The 79 replay questions from the NestJS script `scripts/replay-patient-questions.mjs` (commit bd54f35) (asked as a Hindi and an English profile = 158 turns) |
| `harness.py` | Runs a scenario, fills `{placeholders}`, saves request + response per step |
| `record.py` | Records `golden/` from the old backend |
| `reset_env.sh` | Restores database `vda_parity` from `golden/seed.dump` + `fixtures.sql`, flushes the parity Redis (port 6380). Run before every record or replay |
| `fixtures.sql` | Extra rows with fixed ids: a synthetic patient, two medications, one open escalation |
| `run_old_backend.sh` | Starts the old backend on :3001 against the parity DB/Redis, with rate limits raised. Needs `VDA_OLD_BACKEND_DIR` = a built checkout of the NestJS code at `bd54f35` (it is no longer in this repo) |
| `ai_cassette.cjs` | Preloaded into the old backend; records (or replays) every Gemini / Sarvam / Sravaani / Dhvaani call. API keys are stripped |

## Recording

```bash
parity/reset_env.sh --snapshot                      # once: snapshot vda_health into golden/seed.dump
PARITY_AI_MODE=record parity/run_old_backend.sh     # in another terminal
parity/reset_env.sh && uv run python -m parity.record
```

## Tags on steps

- `ai`: depends on the model; compared by decision fields (check 3), not exact text
- `safety`: emergency / self-harm; must match 100% (check 4)
- `rag`: retrieval results; compared by chunk ids and order (check 5)
- `binary`, `nondeterministic`: compared by status, content type and shape only

## Current limits (2026-12-04)

- **AI is the development stand-in.** The local `.env` has `AI_PROVIDER_ENABLED=false` and placeholder Gemini keys
  ("API key not valid"), so chat and extraction ran through `DevelopmentAiProvider`. That is deterministic and still
  exercises the safety gate, approved answers, routing and RAG. Recording real Gemini/Sarvam replies needs valid
  keys and `AI_PROVIDER_ENABLED=true` on the :3001 instance. 52 of the 158 replay turns return 503 without a model.
- Rate limiting is raised on the recording instance; the limiter is tested separately.
- Escalation fixture has no linked session, so `messages` and `response-review` return 500 on it. Needs a fixture
  built from a real flow once escalations can be created.
