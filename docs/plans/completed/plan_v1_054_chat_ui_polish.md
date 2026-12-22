# V1_054 — Chat UI polish

## Phase 1 — Composer submission

- [x] Find the submit state transition and establish the existing draft preservation behavior on rejected submissions. `PromptInput` and `ChatComposer` clear only after `onSubmit` resolves, while `ChatWorkspace` awaits the entire stream; `false` and thrown submissions already preserve the draft.
- [x] Clear the draft when a chat submission is accepted, then verify success and failure paths. `ChatWorkspace` accepts the request before awaiting the stream; the new pending-response test passes. Existing composer tests cover rejected commands and ingest failures retaining drafts.

## Phase 2 — Sidebar scrolling

- [x] Identify the sidebar scroll container and current scrollbar styling. Expanded and collapsed primary nav elements in `Sidebar.tsx` use `overflow-y-auto` with the browser's default scrollbar and arrow behavior.
- [x] Show a thin, arrowless scrollbar only during scrolling; verify pointer and keyboard navigation. Both nav states retain native `overflow-y-auto` and keyboard focusable links; scroll events reveal the 4px thumb for 700 ms, and WebKit arrow buttons are disabled. Targeted scroll-state test passed.

## Phase 3 — Model menu

- [x] Compare menu entries with current backend capabilities and available brand assets. The backend exposes `everyday` and `reasoning`, backed by Nemotron 3.5 Lightning 30B and Nemotron 3.5 Super VL 120B; frontend labels omit the version and sizes, and the menu uses Lucide Sparkles/BrainCircuit instead of a provider mark. Use the NVIDIA brand icon from Simple Icons, cached locally.
- [x] Render the correct model labels and original provider logos; verify disabled states and model selection. Frontend and backend now name the two configured Nemotron 3.5 models, the menu uses a local NVIDIA brand icon, and selection uses the stable profile ID. The menu selection and disabled-state tests passed.

## Phase 4 — Usage gauge and closeout

- [x] Show actual usage inside the circular usage gauge with a clear unit and accessible label. Both sidebar gauges display the rounded weekly percent used, and the trigger exposes the same value to assistive technology. The sidebar gauge test passed.
- [x] Run targeted frontend tests, lint, typecheck, and build; update the design documentation and sprint evidence. Affected Vitest files passed `49/49`; frontend lint passed with one existing `postcss.config.mjs` warning; typecheck, production build, and two Chromium cases on a fresh server passed. Backend capability test was skipped because the integration database fixture is unavailable; changed Python files compiled.
  - The first Playwright invocation reused an older server on port 3001, yielding one label-selection failure in 37 cases. The same case and the usage-gauge case passed against the new build served on port 3011.
