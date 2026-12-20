# V1_053 — 25 indirect questions against `obs.md`

> **Privacy cleanup (2026-12-20):** Personal identifiers, employer, graduation year, and city/location details in this report were replaced with synthetic placeholders. The original `docs/knowledge_base/obs.md` stays local and gitignored. Older public Git history (commit `c7d9fa0`) may still contain prior excerpts; assess a coordinated history rewrite separately.

**Source:** [docs/knowledge_base/obs.md](../../knowledge_base/obs.md). **Model:** `nvidia/nemotron-3.5-super-vl-120b-a12b`. **Method:** 25 successful direct NVIDIA chat requests, one per question, each given the full line-numbered source note and instructed to answer only from it. `NVIDIA_MAX_RETRIES=0`. This tests source interpretation with the entire file in context; it does not test WikiMe ingestion, vector retrieval, authorization, or browser rendering.

**Review:** 22 pass, 2 partial, 1 fail. The clear failure is treating a struck-through, already-existing portfolio item as upcoming. The partial results are a missing citation line and a misspelled mall name. The unsupported due-date question was answered correctly as absent. Prices and provider descriptions are evaluated only against the note as written.

| # | Question | Review |
| ---: | --- | --- |
| 1 | Can you tell me my upcoming projects? | Fail — treated a completed/struck-through item as upcoming. |
| 2 | Could you write a cold email I could send about a software engineering internship? | Pass |
| 3 | If I wanted to run an AI team with tools, what roles and tools have I mapped out? | Pass |
| 4 | What kinds of hobbies should a person make time for? | Pass |
| 5 | What skills should I build to become an AI engineer? | Pass |
| 6 | How does an agentic AI engineer differ from an AI engineer in my notes? | Pass |
| 7 | What details about my background should an internship outreach message mention? | Pass |
| 8 | Which books have I saved for habits, persuasion, and personal growth? | Pass |
| 9 | What should I read to prepare for system design? | Pass |
| 10 | How should I structure a useful one-on-one with my manager? | Pass |
| 11 | What backend engineering concepts should I learn next? | Pass |
| 12 | If I targeted machine learning engineering, what skill stack did I note? | Pass |
| 13 | What would I need for a data engineering role? | Pass |
| 14 | Which skills did I list for a data scientist? | Pass |
| 15 | What did I list for a generative AI engineering role? | Pass |
| 16 | What should an MLOps engineer know according to my notes? | Pass |
| 17 | What topics should I study for an AI engineering interview? | Pass |
| 18 | What sequence did I save for building a personal AI assistant or AI business? | Pass |
| 19 | What low-cost services did I collect for a lean startup? | Pass — reports note prices as written, not current pricing. |
| 20 | Where can I look for frontend design inspiration? | Partial — content correct, but model citation [341–344] omits Godly at line 345. |
| 21 | Which destinations have I saved for future travel? | Pass |
| 22 | Which Sample City malls and nearby metro stops did I note? | Partial — model misspelled Central District as “Central Distrikt.” |
| 23 | What should be checked before launching a website? | Pass |
| 24 | Which open-source or student programs should I consider? | Pass |
| 25 | On what exact date is my Inbox Assistant project due? | Pass — correctly abstained. |

## Full responses and expected answers

### 1. Can you tell me my upcoming projects?

**Review:** Fail — treated a completed/struck-through item as upcoming.

**Model returned (verbatim):**

~~~~text
Based on your note, your upcoming projects are:

- Inbox Assistant [3]
- Personal Wiki | But to next Level | + Portfolio (Google Notebook LM) [4]
- Portfolio (Google Notebook LM) [5]
~~~~

**Correct answer from the note:** Inbox Assistant; Personal Wiki taken to the next level with a portfolio. The separate “Portfolio (personal essay site)” entry is struck through and marked already existing. [3–5]

---

### 2. Could you write a cold email I could send about a software engineering internship?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Here are two cold email templates from the note:

**Template 1** [lines 184-198]:
```
Hi [Name],

I'm Alex, a 2028 grad actively exploring SWE internship opportunities, and I recently came across the **[Insert Job Title] (Job ID: XXXX)** opening on your board.

Here is a quick overview of my background:

- Previously interned at Acme Corp.

- Comfortable with competitive-level algorithmic reasoning (Contest Finalist '25).

- Drawn to [Company X]'s engineering culture and genuinely curious to build at your scale.

Let me know if your team is actively interviewing for this role. If so, I'd love to connect and get my profile in front of the hiring manager.
```

**Template 2** [lines 200-216]:
```
**Subject:** SWE Internships (2028 Grad) / Reaching out

Hi [Name],

I'm Alex, a 2028 grad actively exploring SWE internship opportunities for the upcoming cycle at [Company X].

Here is a quick overview of my background:

- Previously interned at Acme Corp.

- Comfortable with competitive-level algorithmic reasoning (Contest Finalist '25).

- Drawn to [Company X]'s engineering culture and genuinely curious to build at your scale.

I'd love to be considered for any active internal drives or upcoming intern reqs. If so, I'd love to connect and get my profile in front of the hiring manager.
```
~~~~

**Correct answer from the note:** One of the saved SWE internship templates: Alex is a 2028 graduate, previously interned at Acme Corp, is an Contest Finalist '25, expresses interest in the company, and asks to connect about an internship. [182–216]

---

### 3. If I wanted to run an AI team with tools, what roles and tools have I mapped out?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, here are the roles and tools mapped out for an AI team:

**Roles:**
*   **Claude Code:** Coding [458]
*   **Kestroll:** Head of content/marketing [459]
*   **Fuse AI:** Head of sales [460]
*   **Grok Bot:** Chief of staff [461]
*   **Obsidian:** Brain [462]
*   **Whoop:** Therapist [463]

**Tools:**
*   **Claude:** Coding ($20/mo) [464]
*   **Supabase:** Backend (Free) [465]
*   **Vercel:** Deploying (Free) [466]
*   **Namecheap:** Domain ($12/yr) [467]
*   **Stripe:** Payments (2.9%/transaction) [468]
*   **GitHub:** Version control (Free) [469]
*   **Resend:** Emails (Free) [470]
*   **Clerk:** Auth (Free) [471]
*   **Cloudflare:** DNS (Free) [472]
*   **PostHog:** Analytics (Free) [473]
*   **Sentry:** Error tracking (Free) [474]
*   **Upstash:** Redis (Free) [475]
*   **Pinecone:** Vector DB (Free) [476]
~~~~

**Correct answer from the note:** Claude Code: coding; Kestroll: content/marketing; Fuse AI: sales; Grok bot: chief of staff; Obsidian: brain; Whoop: therapist. The note also lists supporting services. [456–476]

---

### 4. What kinds of hobbies should a person make time for?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
A person should make time for hobbies that:

1. Keep you healthy [494]
2. Keep you creative [495]
3. Keep you growing [496]
4. Bring you the peace you need [497]
5. Connect you with others [498]
~~~~

**Correct answer from the note:** Hobbies that support health, creativity, growth, peace, and connection with others. [490–498]

---

### 5. What skills should I build to become an AI engineer?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, the skills needed to become an AI Engineer are:

- Python [232]
- PyTorch [233]
- Hugging Face [234]
- Transformers [235]
- LangChain [236]
- RAG [237]
- Vector Databases [238]
- FastAPI [239]
- Docker [240]
- LLM APIs [241]
- Prompt Engineering [242]
- Model Evaluation [243]
~~~~

**Correct answer from the note:** Python, PyTorch, Hugging Face, Transformers, LangChain, RAG, vector databases, FastAPI, Docker, LLM APIs, prompt engineering, and model evaluation. [230–243]

---

### 6. How does an agentic AI engineer differ from an AI engineer in my notes?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
An AI Engineer focuses on building LLM-powered applications using skills like Python, PyTorch, Hugging Face, LangChain, RAG, Vector Databases, FastAPI, Docker, LLM APIs, Prompt Engineering, and Model Evaluation [232-244].

An Agentic AI Engineer focuses on autonomous agent systems using skills like OpenAI Agents SDK, LangGraph, MCP, CrewAI, AutoGen, Tool Calling, Agent Memory, Multi-Agent Systems, Context Engineering, Agent Evals, Guardrails, and Tracing & Observability [247-259].

The key difference is that Agentic AI Engineering emphasizes autonomous agents, multi-agent orchestration, memory, and observability, while AI Engineering centers on RAG, transformers, and LLM application development.
~~~~

**Correct answer from the note:** The AI Engineer list emphasizes core LLM/RAG/model-app skills; the Agentic AI Engineer list emphasizes agent SDKs/frameworks, MCP, tool calling, memory, multi-agent systems, context engineering, agent evals, guardrails, tracing, and observability. [230–258]

---

### 7. What details about my background should an internship outreach message mention?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the cold mail templates in the note, an internship outreach message should mention:

- You are a 2028 grad actively exploring SWE internship opportunities
- You previously interned at Acme Corp
- You are comfortable with competitive-level algorithmic reasoning (Contest Finalist '25)
- You are drawn to the company's engineering culture and curious to build at their scale [187-197, 205-216]
~~~~

**Correct answer from the note:** 2028 graduate seeking SWE internships; prior Acme Corp internship; Contest Finalist '25; interest in the company’s engineering culture. [182–216]

---

### 8. Which books have I saved for habits, persuasion, and personal growth?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on your note, the books saved under **Best Books** are:

- Atomic Habits [35]
- 48 Laws of Power [36]
- Awaken the Giant Within [37]
- the psychology of selling [38]
- do I make myself clear [39]
~~~~

**Correct answer from the note:** Atomic Habits; 48 Laws of Power; Awaken the Giant Within; The Psychology of Selling; Do I Make Myself Clear. [33–40]

---

### 9. What should I read to prepare for system design?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, you should read:

- System Design Interview vol.1 and vol.2 [149]
- Designing Data Intensive Applications (Martin | Orielly) [150]
~~~~

**Correct answer from the note:** System Design Interview volumes 1 and 2; Designing Data Intensive Applications. [145–150]

---

### 10. How should I structure a useful one-on-one with my manager?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, structure your one-on-one with your manager using these steps [80-105]:

1. **Start with wins:** Share one or two outcomes you moved since the last check-in, focusing on results rather than tasks [82-84].
2. **Share roadblocks you solved yourself:** Discuss problems you handled without escalation to build trust and show ownership [85-87].
3. **Ask for what you need:** Be specific, for example: “I need X to move Y forward by Z” [88-90].
4. **Confirm priorities before you leave:** Share your top 3 priorities for the week and ask if anything should change [91-93].
5. **Bring solutions, not just problems:** Focus on reducing complexity [94-95].
6. **Ask for feedback before review season** [96-97].
7. **Understand what your manager cares about most** to create alignment and visibility [98-99].
8. **Keep a running list of wins** so you don’t rely on memory during performance reviews [100-101].
9. **Discuss impact, not activity** [102-103].
10. **End with clear action items** to leave with clarity, not assumptions [104-105].
~~~~

**Correct answer from the note:** Start with outcomes/wins, solved roadblocks, specific asks and solutions; confirm priorities, seek feedback, understand manager priorities, track wins, discuss impact, and end with actions. [78–105]

---

### 11. What backend engineering concepts should I learn next?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, under "Backend Tips" → "Must Learn Topics," you should learn:

- SOLID design principles [171]
- Multithreading [172]
- Immutability [173]
- Streaming, messaging [174]
- Caching [175]
- Idempotency [176]
- Security [177]
- SSL, JWT, OAuth [178]
- Factory, decorator, singleton, observable design patterns [179]
- TDD [180]
~~~~

**Correct answer from the note:** SOLID, multithreading, immutability, streaming/messaging, caching, idempotency, security, SSL/JWT/OAuth, common design patterns, and TDD. [167–180]

---

### 12. If I targeted machine learning engineering, what skill stack did I note?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
For Machine Learning Engineer, you noted: Python, NumPy, Pandas, Scikit-learn, PyTorch, TensorFlow, Feature Engineering, Model Training, Model Evaluation, MLflow, Docker, and Cloud Platforms [260-274].
~~~~

**Correct answer from the note:** Python, NumPy, Pandas, scikit-learn, PyTorch, TensorFlow, feature engineering, model training/evaluation, MLflow, Docker, cloud platforms. [260–274]

---

### 13. What would I need for a data engineering role?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
For a Data Engineer role, you would need:

- Python
- SQL
- Apache Spark
- Kafka
- Airflow
- dbt
- Databricks
- Snowflake
- Data Warehousing
- ETL / ELT
- Data Modeling
- Cloud Data Platforms

[275-289]
~~~~

**Correct answer from the note:** Python, SQL, Spark, Kafka, Airflow, dbt, Databricks, Snowflake, data warehousing, ETL/ELT, data modeling, cloud data platforms. [275–289]

---

### 14. Which skills did I list for a data scientist?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
The skills listed for a Data Scientist are:

- Python [292]
- SQL [293]
- Pandas [294]
- NumPy [295]
- Scikit-learn [296]
- Statistics [297]
- Probability [298]
- Feature Engineering [299]
- Machine Learning [300]
- Matplotlib [301]
- Power BI / Tableau [302]
- A/B Testing [303]
~~~~

**Correct answer from the note:** Python, SQL, Pandas, NumPy, scikit-learn, statistics, probability, feature engineering, ML, Matplotlib, Power BI/Tableau, A/B testing. [290–303]

---

### 15. What did I list for a generative AI engineering role?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
For a Generative AI Engineer role, you listed:

- Python
- LLMs
- Prompt Engineering
- RAG
- LangChain
- Vector Databases
- Hugging Face
- Fine-Tuning
- Embeddings
- LLM Evals
- FastAPI
- AI Guardrails

[305-319]
~~~~

**Correct answer from the note:** Python, LLMs, prompt engineering, RAG, LangChain, vector databases, Hugging Face, fine-tuning, embeddings, LLM evals, FastAPI, guardrails. [305–319]

---

### 16. What should an MLOps engineer know according to my notes?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
According to your notes, an MLOps Engineer should know:

- Docker [322]
- Kubernetes [323]
- MLflow [324]
- Weights & Biases [325]
- GitHub Actions [326]
- Terraform [327]
- AWS [328]
- Model Serving [329]
- CI/CD [330]
- Monitoring [331]
- Prometheus [332]
- Grafana [333]
- Feature Stores [334]
- Model Governance [335]
~~~~

**Correct answer from the note:** Docker, Kubernetes, MLflow, Weights & Biases, GitHub Actions, Terraform, AWS, model serving, CI/CD, monitoring, Prometheus, Grafana, feature stores, model governance. [320–335]

---

### 17. What topics should I study for an AI engineering interview?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, the essential topics for AI engineering interviews are:

- RAG
- Chunking Strategies
- Reranking
- Hybrid Search
- Embeddings & Vector Databases
- Context Windows
- Agent Architectures
- Multi-Agent Systems
- Tool & Function Calling
- Model Context Protocol (MCP)
- Agent Evaluation
- Human-in-the-Loop
- Eval Sets & LLM-as-Judge
- Observability & Tracing
- Model Drift
- Token & Cost Optimization
- Fallbacks & Reliability
- Prompt Injection Defense
- RAG Access Control
- Compliance (GDPR / EU AI Act) [505-547]
~~~~

**Correct answer from the note:** RAG/chunking/reranking/hybrid search/embeddings; contexts, agent architectures, tool calling and MCP; evaluations, observability, drift, cost, reliability, prompt injection, access control, compliance. [505–547]

---

### 18. What sequence did I save for building a personal AI assistant or AI business?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
The note lists a numbered sequence under "# the AI Team" (lines 478–489):

1. Learn Claude  
2. Master n8n workflows  
3. Set up a local LLM using Ollama  
4. Self-host n8n on Docker  
5. Learn AI agents inside n8n  
6. Build a personal AI assistant  
7. Get good at writing AI prompts  
8. Pick a niche you love  
9. Replicate a proven SaaS with AI  
10. Build 3 to 5 AI agent demos  
11. Build a lean machine with AI
~~~~

**Correct answer from the note:** The 11 saved steps run from learning Claude and n8n, setting up Ollama and self-hosted n8n, through building an assistant, prompts, niche, SaaS replication, 3–5 demos, and a lean AI business. [478–488]

---

### 19. What low-cost services did I collect for a lean startup?

**Review:** Pass — reports note prices as written, not current pricing.

**Model returned (verbatim):**

~~~~text
The note lists these low-cost services for a lean startup:

- Claude — coding ($20/mo) [55]
- Supabase — backend (Free) [56]
- Vercel — deploying (Free) [57]
- Namecheap — domain ($12/yr) [58]
- Stripe — payments (2.9%/transaction) [59]
- GitHub — version control (Free) [60]
- Resend — emails (Free) [61]
- Slack — team ($7.25/user/mo) [62]
- Similarweb / Meta Ads Library — competitors (Free) [63]
- Clerk — auth (Free) [64]
- Cloudflare — DNS (Free) [65]
- PostHog — analytics (Free) [66]
- Sentry — error tracking (Free) [67]
- Pinecone — vector DB (Free) [68]

The note estimates a total monthly cost of ~$30 [70].
~~~~

**Correct answer from the note:** The startup stack lists Claude, Supabase, Vercel, Namecheap, Stripe, GitHub, Resend, Slack, competitor research tools, Clerk, Cloudflare, PostHog, Sentry, and Pinecone; note claims around $30/month. [51–70]

---

### 20. Where can I look for frontend design inspiration?

**Review:** Partial — content correct, but model citation [341–344] omits Godly at line 345.

**Model returned (verbatim):**

~~~~text
You can look at Watermelon UI, Manus, Realtime colors, React Spring, and Godly for frontend design inspiration [341-344].
~~~~

**Correct answer from the note:** Watermelon UI, Manus, Realtime Colors, React Spring, and Godly. [337–345]

---

### 21. Which destinations have I saved for future travel?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
The saved travel destinations are:

- Destination A [109]
- Destination B [110]
- Destination C [111]
- Destination D [112]
- Destination E [113]
- Destination F [114]
- Destination G [115]
- Destination H [116]
- Destination I [117]
- Destination J [118]
~~~~

**Correct answer from the note:** Destination A, Destination B, Destination C, Destination D, Destination E, Destination F, Destination G, Destination H, Destination I, Destination J. [107–118]

---

### 22. Which Sample City malls and nearby metro stops did I note?

**Review:** Partial — model misspelled Central District as “Central Distrikt.”

**Model returned (verbatim):**

~~~~text
The Sample City malls and nearby metro stops noted are:

- North Mall — Northgate Metro [124-125]
- West Mall — Westpark Metro [126-127]
- River Mall — Riverside Metro [128-129]
- East Market — Eastline Metro [130-131]
- Harbor Mall — Harbor Metro [132-133]
- South Commons — Southgate Metro [134-135]
- Midtown Mall — Central Station Metro [136-137]
- Civic Plaza — Parkview Metro [138-139]
- Valley Mall — Valley Road Metro [140-141]
- Central Plaza Distrikt — Union Metro (Nearest) [142-143]
~~~~

**Correct answer from the note:** The ten saved mall/metro pairs, including Central Plaza District — Union Metro (nearest). [120–143]

---

### 23. What should be checked before launching a website?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Before launching a website, check the following items listed under "todo before launch" [413-435]:

- Custom 404 page
- CTA above the fold
- Meta title per page
- Meta description per page
- Open graph image
- Favicon set
- Robots.txt
- Sitemap.xml
- Alt text on every image
- Mobile breakpoints
- Sticky mobile CTA
- Loading states
- Form error states
- Thank you page
- Privacy policy page
- Terms page
- Cookie banner
- Analytics installed
- Real contact address
- Compressed images
~~~~

**Correct answer from the note:** The twenty prelaunch checks from custom 404 and CTA through metadata, images, mobile states, legal pages, analytics, contact address, and compression. [413–435]

---

### 24. Which open-source or student programs should I consider?

**Review:** Pass

**Model returned (verbatim):**

~~~~text
Based on the note, consider these open-source or student programs:

- GSoC [449]
- LFX [450]
- Europeon summer of code [451]
- summer of bitcoin [452]
- mlh fellowship [453]
- cfgt (code for good tech) [454]
~~~~

**Correct answer from the note:** GSoC, LFX, Europeon summer of code, summer of bitcoin, MLH fellowship, and CFGT/code for good tech. [445–454]

---

### 25. On what exact date is my Inbox Assistant project due?

**Review:** Pass — correctly abstained.

**Model returned (verbatim):**

~~~~text
The note does not state a due date for the Inbox Assistant project. It only lists "Inbox Assistant" under Upcoming Projects [3].
~~~~

**Correct answer from the note:** No exact due date is recorded. “Inbox Assistant” appears only as an upcoming project. [1–5]

---
