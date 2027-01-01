# Future AGI integration: what is verified, what is not

Checked against official documentation on 2026-12-31. No account was
created and no key was used for this check; it is a documentation read.

## Verified from official docs

| Fact | Source |
|---|---|
| Every submission must use Future AGI to evaluate, guard or observe its agent; the project must run from its public repo; judges try unseen tasks; hard-coded answers mean disqualification; disclose what was built before 15 December | https://spaces.geekroom.co.in/hackathons/future-agi-hacks |
| Track 01 "Best agent for a real job" says **Use Omega**; judges give a new task live, stop it halfway, and it wins if it still finishes | same page, Tracks |
| Omega runtime is `@future-agi/omega-core` (1.7.0), Node.js 22.18+; `runAgent(agent, input)` with `tool({name, description, inputSchema, execute})`; model is a `vendor:model` string, key from the vendor env var; `echo` backend runs keyless with no network | https://docs.futureagi.com/docs/omega/get-started/quickstart |
| Hosted eval endpoints authenticate with `X-Api-Key` + `X-Secret-Key` headers against `https://api.futureagi.com` (or self-hosted `FI_BASE_URL`); keys are under **Settings → API Keys** in the platform; env names `FI_API_KEY` / `FI_SECRET_KEY` | https://docs.futureagi.com/docs/evaluation/reference/sdk-api |
| `POST /sdk/api/v1/new-eval/` runs a single/batch evaluation (recommended); JSON body `eval_name`, `inputs`, optional `model`, `span_id`, `custom_eval_name`, `trace_eval`, `is_async`, `error_localizer`, `config`; unknown fields are rejected; `Idempotency-Key` supported | same page, REST API endpoints |
| `GET /sdk/api/v1/get-evals/` lists available eval templates (ids, names, descriptions, tags, configs) | same page |
| `POST /sdk/api/v1/eval/` runs a Protect guardrail evaluation; body `inputs` (list of `{input, max_tokens?}`), `config` (map of numeric `eval_id` to rule config), optional `protect_flash` | same page |
| Hosted Turing templates consume AI credits on Future AGI Cloud; local string metrics need no key | same page, Install and authenticate |
| Submission deadline 7 January 2027, 11:59 PM IST, from the Spaces dashboard; Round 1 mentoring/elimination 9–10 January; final 16 January; free, solo or team of 1–4, any country | https://spaces.geekroom.co.in/hackathons/future-agi-hacks |

## How this repo uses it

- **Omega (Track 01 requirement):** `omega/agent.mjs` registers GradeGuard
  as an Omega agent with one tool, `grade_batch`, which runs the Python
  core. Keyless echo run and tool tests pass locally (Node 24):
  `cd omega && npm install && npm test && node agent.mjs`.
  Echo does not call tools; a real model (`OMEGA_MODEL=vendor:model` plus
  that vendor's key) is what calls `grade_batch` in the live demo.
- **Evaluate:** `future_agi_eval()` in `gradeguard.py`. No keys → local
  harness with the same questions (task completion, groundedness of
  auto-finalized scores, JSON validity, PII/injection blocks). Keys set →
  hosted `POST /sdk/api/v1/new-eval/`, but only once `FI_EVAL_NAME` names a
  template that exists on the account. `future_agi_list_evals()` is the
  discovery call for choosing it. Nothing is sent with a guessed name.
- **Guard:** named-failure guardrails F1–F6 run in-process on every
  proposal, before any score can auto-finalize. The hosted Protect
  endpoint needs a numeric `eval_id` from the account's templates, so it
  is wired after the same discovery step, not before.

## Not yet verified (needs a live account; do not claim otherwise)

1. That this account's plan/credits cover hosted Turing evals, and which
   template names `GET /sdk/api/v1/get-evals/` returns for it.
2. The exact per-template `inputs` shape for `POST /sdk/api/v1/new-eval/`
   (the docs name the fields; the required input keys live in each
   template's `config.required_keys`). Our adapter sends
   `inputs: {output: <batch summary JSON>}` and `model: turing_flash`;
   confirm against the chosen template, adjust if `required_keys` differ.
3. The numeric Protect `eval_id` and rule config for the guardrail
   endpoint.
4. Omega with a real model calling `grade_batch` end to end (needs a
   vendor key; the echo path and the tool itself are tested).

Smoke test once keys exist (5 minutes, in this order): set
`FI_API_KEY`/`FI_SECRET_KEY` in the environment (never in the repo), run
`future_agi_list_evals()`, pick a template, set `FI_EVAL_NAME`, run
`python3 demo.py`, confirm `eval.mode == "future-agi-cloud"` and a 200,
screenshot the eval in the platform for the submission. Then run the Omega
agent with a real model and confirm a `tool grade_batch ok=true` line.
