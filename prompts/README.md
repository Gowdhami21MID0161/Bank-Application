# Prompt templates (versioned assets)

Prompts are **data, not code**. `ai-assistant-service` loads them at runtime from
`prompts/<template>/<version>.yaml` (mounted read-only into the container at `/app/prompts`).
The active version of each template is selected by environment variable, so a prompt can be
rolled forward or back without a code change, and every audit-log row records the exact
template and version used.

| Template | Versions | Active (env var) | Purpose |
|---|---|---|---|
| `policy_qa` | v1 plain, v2 structured, **v3 structured + few-shot** | `PROMPT_POLICY_QA_VERSION=v3` | RAG answers over bank documents, strict JSON output |
| `transaction_explain` | **v1** | `PROMPT_TXN_EXPLAIN_VERSION=v1` | Plain-language explanation of the user's own transactions via function calling |
| `model_only` | v1 | `PROMPT_MODEL_ONLY_VERSION=v1` | Experiment E5 baseline (no retrieval). Never used by `/ai/chat` |
| `eval_judge` | v1 | used by `eval/run_experiments.py` | Offline grading of answers (E1, E5) |

## File format

```yaml
name: policy_qa
version: "3.0.0"          # semantic version of the template content
description: ...
json_mode: true           # sends response_format={"type":"json_object"}
changelog: [...]
system: |                 # role, tone, scope, refusal behaviour, grounding rule, output contract
user: |                   # {{context}}, {{question}} placeholders
few_shot:                 # optional list of {user, assistant} example pairs
tools:                    # optional OpenAI function-calling definitions
```

## Rules for changing a prompt

1. Never edit a released version in place: copy it to `vN+1.yaml`, bump `version`, add a changelog line.
2. Run `python eval/run_experiments.py --only E1` against the new version and record the result in
   `docs/05-experiments.md`.
3. Switch the env var only when the new version is at least as accurate and 100 % format-compliant.
