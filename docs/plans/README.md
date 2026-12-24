# Task Plans

All Markdown task plans live in one of these status directories:

- [`completed/`](completed/) — plans whose planned work is complete or superseded.
- [`pending/`](pending/) — plans awaiting execution, an operational step, or a decision.
- [`ongoing/`](ongoing/) — plans for work currently in progress.

Move a plan when its status changes and update links that point to it. Keep plans phased, with multiple actionable checkbox steps per phase. Complete and verify every checkbox in the current phase before advancing.

The two active plans in [`ongoing/`](ongoing/) are:

- [`plan_v1_053_knowledge_first_assistant_rebuild.md`](ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md) — Knowledge-First Assistant Rebuild (`V1_053`, local implementation & full monorepo tests verified; live-key evals, authorized `alpha-home-01` canary, and post-soak cleanup remain open).
- [`plan_v1_053_ingestion_rebuild.md`](ongoing/plan_v1_053_ingestion_rebuild.md) — Three-Layer Source-Preserving Ingestion Rebuild (`V1_053`, interlocking migrations `0012` + `0013` and single Qdrant generation `wikime_memories_kf_bge_m3_1024`; local implementation & `12/12` fixtures verified; ARM64 Docling benchmark, authorized canary, and post-soak retirement remain open).

Production cutover and rollback procedure: [`docs/deployment/v1-053-cutover-and-rollback.md`](../deployment/v1-053-cutover-and-rollback.md).

The former [`plan_v1_053_master_execution.md`](completed/plan_v1_053_master_execution.md) is archived as superseded by these two active plans (its prior history and unclosed live operational notes for `V1_046` remain preserved inside it). The approved [knowledge design](../architecture/text-knowledge-design.md) and [prompt contracts](../architecture/text-knowledge-prompts.md) remain separate specifications.

The older V1_008 authentication drafts are archived as superseded by the current [web authentication contract](../../services/wikime-web/docs/LOGIN_WEB_REQUIREMENTS.md) and [backend authentication contract](../../services/wikime-backend/docs/LOGIN_API_REQUIREMENTS.md). V1_017, V1_039, and V1_040 are archived with their completed registry tasks; historical unchecked operational or CI notes remain visible in those files. V1_046 live operations remain open in the master plan.
