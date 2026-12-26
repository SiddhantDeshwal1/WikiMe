# V1_053 Stage 1 live-provider diagnostic — 2026-12-26

**Status: blocked.** This is diagnostic evidence, not a release score. No production database, Qdrant collection, deployment, or user account was changed. The heldout split was not run.

## Isolated setup

- PostgreSQL 16 with migrations `0001`–`0014`; Qdrant `1.21.0`; synthetic `dev_150` corpus.
- Provider settings came from the approved OCI Vault runtime path. Secret values were not logged or committed.
- Production assistant settings were used for Cloudflare embeddings and reranking and NVIDIA chat. Section summaries were off; planner mode was conditional.

## Results and defects

| Run | Result | Interpretation |
| --- | --- | --- |
| Original `dev_150`, 150 questions | 0 execution errors; required-document citation recall `0.8865`; coverage `0.3712`; abstention accuracy `0.2222`; faithfulness proxy `0.6978`; p50 `9.58 s`, p95 `24.39 s` | **Invalid as a production-pipeline score.** The runner omitted the live assistant's span-grounded answerability assessor and used lexical overlap. It also initially lacked a workspace membership row and used invalid source-kind values; those fixture defects were repaired before this run. |
| Corrected first 8 dev questions | 8/8 supported, 8/8 required documents cited, 0 false general fallbacks, 0 errors; Q008 changed from partial to supported | Confirms the missing assessor caused at least one false partial label. This is a smoke result, not full-set proof. |
| Corrected full `dev_150` attempt | Aborted by unrecovered NVIDIA HTTP 429; no valid full report | Repeated rate limits made the assessor and answer model unreliable. |
| Cooled-down single-question probe, minimum 5 seconds between chat calls | 1/1 supported and verified with required citation | Provider recovered briefly. |
| Paced corrected `dev_150`, minimum 5 seconds between chat calls, retries disabled | Stopped after Q001 when NVIDIA returned 429 again; a `0600` redacted checkpoint recorded 1/150 | Pacing at this level did not establish enough provider capacity for the release benchmark. The checkpoint is diagnostic only; Q001 used a safe extract after an assessor rate limit. |

The original runner also initialized every observed outcome as `error`, which prevented successful answers from being counted. That scoring defect and false coverage counting for general fallbacks were corrected before the full diagnostic run. The benchmark now uses the same answerability prompt and call path as the live assistant, writes a private per-question checkpoint, supports selected dev question IDs, and allows a minimum chat-call interval.

The full AI service suite passed on a separate isolated PostgreSQL/Qdrant target: **796 passed, 2 expected xfails**. The focused benchmark/answerability tests passed **26/26**. These test results validate code behavior, not live answer quality.

## Release disposition

- Keep `ENABLE_SECTION_SUMMARIES=false`; no live lift has been measured.
- Do not run `heldout_150`, authenticated `obs.md` evaluation, production legacy reconstruction, or canary cutover until a capacity-sufficient provider path completes `dev_150` and the remaining accuracy gates.
- After the provider path is ready, rerun the corrected `dev_150` with an isolated target, compare summary/planner ablations, freeze settings, then run the heldout split exactly once.
- The dev corpus also exposes a likely scope-routing issue: the deterministic personal-question classifier marks seven of nine missing private-detail questions as general. Confirm and repair it against a valid corrected dev report before release.

NVIDIA describes its API catalog as a trial service with model-dependent limits. Its benchmark guidance recommends reducing request rate when 429s occur: [NIM FAQ](https://forums.developer.nvidia.com/t/nvidia-nim-faq/300317), [AI-Q guidance](https://docs.nvidia.com/aiq-blueprint/2.2.0/customization/swapping-models.html).
