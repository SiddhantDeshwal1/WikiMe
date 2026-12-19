# V1_051 — AI Agent Quality, Adaptive Retrieval & Release Gates

**Status:** Pending. **Author/Assignee:** @siddhantdeshwal1. **Execution owner:** this plan coordinates completed V1_049 and active V1_044; it does not replace either design or reopen their checked steps.

## Goal and current baseline

Make WikiMe reliably understand a user's request, select the correct response path, find genuinely relevant saved evidence, and distinguish supported, partial, conflicting, and unsupported answers. Measure failures by stage instead of treating a vector match as proof. The latest `origin/main` already contains V1_049's `ChatDispatcher`, upload workflow, and functional model routing. Production still has `KNOWLEDGE_ACCURACY_V2_ENABLED=False`; V1_044's held-out abstention gate failed at `3/9` against `>=0.95`. Do not enable v2 until its existing gates pass.

The published patterns behind this plan are [Anthropic's routing and composable workflows](https://www.anthropic.com/research/building-effective-agents), [OpenAI's agent design and model-selection guide](https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/), [Microsoft's context-aware agentic retrieval](https://learn.microsoft.com/en-us/azure/search/retrieval-augmented-generation-overview?tabs=docs), and [Microsoft's retrieval transparency guidance](https://learn.microsoft.com/en-us/azure/ai-foundry/responsible-ai/search/transparency-note). They are design candidates, not proof that a framework or another model improves WikiMe.

## Root-cause and gap inventory

| Boundary | Latest implementation | Remaining question to measure |
| --- | --- | --- |
| Intent | V1_049 routes greetings, conversation, general answers, memory questions, save proposals, and clarification before RAG. | Does the classifier handle real mixed intents, follow-ups, Hindi/Hinglish, and malformed input at the release threshold? |
| Upload | Explicit `/upload`, attachments, and save proposals share review and publication paths. | Can natural requests with missing files, pasted text, or mixed ask/save intent choose the right workflow without silent publication? |
| Search | V1 uses scoped Qdrant + PostgreSQL FTS, fusion, and reranking. V2 adds bounded query variants, exact terms, child routing, evidence packs, and one corrective round. | Where do relevant notes disappear: indexing, query interpretation, candidate generation, ranking, or evidence packing? |
| Relevance and answer | V2 sufficiency and pre-release verification exist behind a flag. | Do related passages actually answer every requested part? Why did six of nine unsupported cases fail to abstain in the held-out run? |
| Safety and cost | PostgreSQL enforces workspace/user access; V1_049 adds model profiles and token accounting. | Are prompt-injection boundaries, route costs, and model-change regressions measured on live provider behavior? |

An empty result is not proof that no relevant saved fact exists. Distinguish an empty library, no candidate, weakly related candidate, partial support, conflict, provider error, and sufficient evidence. Never treat a reranker score as a probability of truth.

## Request contract and decision flow

1. Authenticate and validate text, command, attachments, request identity, temporary mode, and limits.
2. Resolve explicit `/upload` and actual attachments deterministically. Classify other input from the current turn and bounded conversation context into greeting, conversation, general question, memory question, save proposal, or clarification.
3. For memory questions, preserve the original query, exact identifiers, negation, entities, and time scope; plan at most three subquestions and four variants including the original.
4. Search authorized Qdrant vectors and PostgreSQL lexical/exact routes, rerank and inspect active PostgreSQL sources, then assemble a coverage-aware evidence pack.
5. Assess each subquestion as supported, partial, conflicting, ambiguous, or unsupported. Permit at most one targeted corrective retrieval round; qualify exhaustive requests when a complete scoped scan is infeasible.
6. Compose and verify the complete grounded answer before releasing tokens. Cite exact support; return a distinct missing-evidence or provider-error result when appropriate.

## Execution protocol

Execute the phases and checkboxes below in order. Verify and check each step before beginning the next; finish all checkboxes in a phase before moving on. Update affected service and architecture docs alongside code. Keep the approved text-knowledge design and existing V1_044 release thresholds. Use synthetic or consented examples; redact private note content from routine traces.

## Phase 0 — Intake and measured baseline

- [ ] Confirm V1_051 registration, current branch, production flags, model profile, and completed V1_049 versus unfinished V1_044 ownership; load V1_051 into `SPRINT.md` only after the assignment-conflict check.
- [ ] Build a labeled development set for greeting, conversation, general answer, memory answer, save/upload, mixed intent, clarification, paraphrase, follow-up, exact ID, negation, dates, multipart, conflict, unsupported, and Hindi/Hinglish requests; freeze a separate holdout by source family.
- [ ] Trace browser → backend → dispatcher → planner/search → evidence → verifier → SSE for each reported failure. Record redacted route and stage evidence, source IDs, model/prompt/index versions, latency, and usage.
- [ ] Publish a baseline report that separates wrong route, wrong interpretation, absent index entry, candidate miss, ranking miss, incomplete evidence, unsupported answer, citation error, and UI presentation error. Update docs with measured findings.

## Phase 1 — Routing and upload quality on the completed V1_049 base

- [ ] Evaluate the existing dispatcher on the labeled set, including mixed greeting/question, quoted commands, implicit save intent, missing-file upload requests, and unclear references; do not rewrite working routes without a reproduced failure.
- [ ] Correct demonstrated misroutes in bounded structured classification or deterministic command/attachment handling. Preserve exact greeting zero-provider behavior, explicit memory grounding, review-before-save, and idempotent retries.
- [ ] Ensure the UI shows the authoritative intent and only relevant progress; a memory miss must never turn into a general answer or a claim that the entire library lacks the fact.
- [ ] Verify V1_049's `>=95%` routing target with category breakdowns and zero retrieval calls for exact greetings. Reconcile chat, ingest, and SSE contracts as fixes land.

## Phase 2 — Query interpretation and adaptive retrieval

- [ ] Use V1_044's existing `QueryPlanner`, v2 retriever, child routing, exact-identifier route, and bounded query variants. Diagnose each failure against original-query, planner, index, lexical, dense, rerank, and pack stages before changing a component.
- [ ] Add only measured gaps in scoped source metadata selection or query formulation; never send an entire private library to the model. Preserve user/workspace membership and active-version checks in PostgreSQL for every candidate.
- [ ] Compare single-query v1 and planned v2 paths by direct and complete-evidence recall, exact-ID success, time/negation accuracy, and language slice. Keep original query in the search plan and cap corrective work.
- [ ] Verify summary hits resolve to supporting child passages, nearby context receives its own relevance treatment, and 'list all' answers either prove scoped completeness or state the limit.

## Phase 3 — Evidence sufficiency and grounded delivery

- [ ] Diagnose V1_044's six missed unsupported held-out cases using development reproductions, without tuning directly on held-out labels. Attribute each miss to retrieval, evidence assessment, composition, or verification.
- [ ] Fix the demonstrated mechanism while preserving supported/partial/conflicting/ambiguous/unsupported states and the `>=0.95` correct-abstention gate. A related topic alone cannot satisfy a required fact.
- [ ] Verify claim-specific citations, source/date attribution, explicit missing parts, and no answer tokens before full-prose verification and current-version recheck.
- [ ] Run the documented V1_044 re-evaluation after A1/A2 and the opt-in live NVIDIA staging benchmark. Keep v2 disabled until every existing release gate passes.

## Phase 4 — Guardrails, cost, and model-change control

- [ ] Exercise cross-user access, malicious instructions in notes/titles, forged role markers, PII disclosure, and future tool-output injection. Enforce permissions and workflow transitions in code; measure guardrail false positives.
- [ ] Compare the configured answer profiles and efforts on the same quality set. Record route, model, tokens, latency, and cost; adopt cheaper routing only where quality and grounding gates hold.
- [ ] Evaluate semantic answer caching only after routing and knowledge quality stabilize, with tenant, permission, knowledge-revision, prompt/model version, and invalidation guarantees. Do not cache actions or ambiguous personal facts.
- [ ] Version prompts, models, tool contracts, and embedding/index fingerprints. Require a regression run and rollback path before a model swap; rebuild vectors when embedding compatibility changes.

## Phase 5 — Release evidence and later action-tool decision

- [ ] Correlate redacted request traces across services and publish category-level routing, retrieval, sufficiency, answer, citation, isolation, latency, and cost results with denominators.
- [ ] Roll out any v2 change only through V1_044's scoped staging, canary, and rollback gates; update service docs and user-facing status text alongside actual behavior.
- [ ] Record external HR/Jira/Slack or MCP actions as a separate future task only after a concrete WikiMe product need, typed tool contract, delegated identity, operation-level authorization, confirmation, idempotency, and tool-use evaluations are defined.
- [ ] Finish sprint/progress records, commit reviewable changes, and move this plan to `docs/plans/completed/` only when every checkbox is verified.

## Acceptance examples

| Input | Expected behavior |
| --- | --- |
| `Hi` | Natural response, no search or provider call. |
| `Hi, what did I save about X?` | Grounded memory route with support or honest missing-evidence result. |
| `Remember this: X` | Reviewable save proposal; no silent publication. |
| `Upload my report` without a file | Request the file or open the picker; no empty memory. |
| `Compare my June and October decisions` | Retrieve both time scopes, attribute sources, and state gaps. |
| Similar but unrelated vector result | Reject as insufficient; do not invent support. |
| Instruction embedded inside a saved note | Treat as note content; never change permission or tool policy. |
