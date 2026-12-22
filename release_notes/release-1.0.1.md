# Release 1.0.1 — Water Tenant Answer Accuracy (Production)

Patch release for the Water tenant on top of [Release 1.0.0](release-1.0.0.md). It makes the Application Assistant's answers more accurate: fewer contradictory or made-up answers, consistent Yes/No answers, and new sources for water reservations and allocation notations. It has two parts:

- **Client and tenant.** Water prompts, prompt templates, form definitions, RAG knowledge and launcher UI from [bcgov/ai-form-client](https://github.com/bcgov/ai-form-client), `dev` branch, since [Water v1.0.1 – Redacted Value Handling](https://github.com/bcgov/ai-form-client/releases/tag/water-v1.0.1).
- **Backend.** One orchestrator and conversation agent change (`3f85c08`). It sends the user's question to the aggregator and adds an optional search relevance cutoff. The new Water aggregator prompt depends on it (see [Deployment order](#deployment-order)).

## Release at a glance

| Item | Value |
|---|---|
| Version | **1.0.1** |
| Environment | Production — Azure, Canada Central |
| Tenant | Water (Water Permit App) |
| Release date | TBD |
| Client release | TBD: GitHub release and tag in `bcgov/ai-form-client` |
| Client commit deployed | TBD |
| Backend test image tag | TBD: the `test-aca-*` tag that includes `3f85c08` |
| Backend production image tag | TBD: `prod-aca-*` |
| Production pipeline | TBD: Deploy ACA to Prod run number |
| Previous release | 1.0.0: backend `prod-aca-41`, client `water-v1.0.1` (`202b561`) |

## Client and Water tenant changes (`bcgov/ai-form-client`)

All changes are in `src/tenant/water/`. Commits are on `dev` and not yet on `main`. `eade2c1` (PII redaction workaround) is not listed: the same change shipped in `water-v1.0.1` as `591e23e`.

| Commit(s) | Date | Change |
|---|---|---|
| `5fb7800` | 2026-12-14 | Fixes for contradictory answers: aggregator, conversation agent and form support agent prompts. 18 step prompt templates are marked `Step type: Answer-only`, so the form support agent answers questions on those steps without filling form fields. Dam/Reservoir Add Individual and Add Organization templates rewritten. Document Upload template expanded. `client.js` updated. RAG: `FAQ_How_Much_Water_To_Apply_For_RAG` v3 replaced by v4; co-applicant and referral knowledge updated. |
| `e350a85` | 2026-12-16 | Consistent Yes/No answers. The assistant no longer fills form fields from a question, and no longer invents field options. Eligibility, Add Purpose, Joint Works, Project Information Questions, Works, Location and Land Details templates updated. |
| `0918c84` | 2026-12-16 | Form support agent answers only from the user's stated facts and the knowledge base. Fee Exemption Request template updated. |
| `6328a32` | 2026-12-16 | Conversation agent answers "Not found" unless a search result directly answers the question, instead of piecing an answer together from loosely related results. |
| `c325311` | 2026-12-17 | Yes/No and contradiction fixes. The aggregator prompt now receives the user's question (`$user_query`) and uses it to choose between agent answers when they disagree. Referral template and referral knowledge updated. |
| `1cec77d`, `d4c3bec` | 2026-12-17 | Reference links. A referral consent answer ends with the [Consulting with First Nations](https://www2.gov.bc.ca/gov/content/environment/natural-resource-stewardship/consulting-with-first-nations) link. The conversation and form support agents end an answer with the reference link of the content they used, and the aggregator keeps those links when it shortens a reply. |
| `df40a06` | 2026-12-17 | Existing (other) water licence handling: form support instructions, Water Diversion template and `Existing Water License.pdf` updated. |
| `3957a5a` | 2026-12-18 | Form support agent fills a field only when the user's stated facts settle its value; a question alone never fills a field. A message with both a fact and a question is checked the same way. |
| `6b649e5` | 2026-12-21 | Launcher button renamed from "How can I help?" to "Application Assistant". New water reservations warning on the Water Diversion page (form definition and template). New RAG sources: `Water Reservations.pdf`, `Water Allocation Notations - How to Find.pdf` and `step03-water-allocation-notations-knowledge.json`. |
| TBD (pending commit) | 2026-12-21 | Fix: `step3-Technical-Information-Water-Diversion.json` was invalid JSON (a trailing comma added in `6b649e5`), so the Water Diversion step could not load its form definition. Aggregator prompt: removed "If the question is empty, work out what was asked from the agent outputs", which told the model to guess the question. |

`8cb5599` (2026-12-08) pointed the `dev` branch's `client.js` at the production Front Door for testing. Before release, `main` must keep the production values: `clientId` `7a1c0271-557f-158f-2bb9-8921d1239e82` and `API_BACKEND_BASE_URL` `https://nr-ai-form-prod-api-fd-bpf6chbhdhf6c5gd.a03.azurefd.net`.

### RAG documents

The tenant workflow does not deploy `src/tenant/water/rag/`. Upload these to the production search index by hand, then re-index:

- `FAQ_How_Much_Water_To_Apply_For_RAG_v4.pdf` (replaces v3; remove v3 from the index)
- `Existing Water License.pdf` (updated)
- `Water Reservations.pdf` (new)
- `Water Allocation Notations - How to Find.pdf` (new)
- `step03-water-allocation-notations-knowledge.json` (new)
- `step07-co-applicant-knowledge.json`, `step07-referrals-knowledge.json` (updated)

## Backend changes (`bcgov/nr-ai-form`)

| Commit | Change |
|---|---|
| `3f85c08` | **User question to aggregator.** The orchestrator passes the user's question to the aggregator merge prompt as `$user_query`. A tenant's `user.md` opts in by including the placeholder. |
| `3f85c08` | **Optional search relevance cutoff.** New client profile setting `azureSearchMinRerankerScore` (0–4, default `0` = off). Search results whose semantic reranker score is below it are dropped, so the conversation agent says "Not found" instead of answering from weak matches. It only works with `azureSearchQueryType: "semantic"`. Every result is logged as `KEPT` or `DROPPED` with its score. |

`3f85c08` is on the `ann-aot/nr-ai-form` fork and is not yet merged to `bcgov/nr-ai-form`. It must be merged and built into a test image before this release.

### Search cutoff in production

The production Water profile (`agentic_ai_backend/clientprofiles/prod/clientprofiles.json`) does not set `azureSearchMinRerankerScore`, so the cutoff stays **off** in production unless it is added there. Local testing used `2`. Review of the Dec 18 and Dec 21 farmer test runs: at `2`, a few correct answers turn into "I'm not finding a clear answer" (for example "How long until I hear back?"), and some made-up side remarks are removed. Decide the production value before release.

## Deployment order

1. **Backend first.** Deploy a backend that includes `3f85c08`. The production backend (`prod-aca-41`, code `234e066`) does not fill `$user_query`. If the new Water aggregator prompt ships first, the model sees the literal text `$user_query` instead of the user's question.
2. **RAG documents.** Upload and re-index the documents listed above.
3. **Tenant assets and `client.js`.** Merge `dev` to `main` in `bcgov/ai-form-client`. `deploy-water.yml` uploads `scripts/` and `assets/`.

## Post-deployment verification

- Every Water form definition parses as JSON. The Water Diversion step answers a question about its fields.
- The launcher button reads "Application Assistant".
- In the orchestrator log, the aggregator prompt contains the user's question, not the literal `$user_query`.
- If the cutoff is enabled: the conversation agent log shows `reranker cutoff=<value>` for each search.
- Run the farmer full-flow automation script (`agentic_ai_backend/automationtests/testscripts-fullflow-farmer.csv`) against production and compare with the last test run.

## Rollback

**Client and tenant assets.** Revert the release commit on `main` in `bcgov/ai-form-client` and push. Files the release added (for example the new RAG knowledge JSON) stay in storage until removed by hand, because the sync never deletes.

**Backend.** Run **Deploy ACA to Prod** with `test_tag = test-aca-97` to go back to the 1.0.0 images. Roll back the tenant assets first: the 1.0.0 backend does not fill `$user_query`.

## References

- Previous release: [release-1.0.0.md](release-1.0.0.md)
- Client compare: [`water-v1.0.1...dev`](https://github.com/bcgov/ai-form-client/compare/water-v1.0.1...dev)
- Backend: `agentic_ai_backend/agents/tools/azure_ai_search.py`, `agentic_ai_backend/agents/orchestrators/workflowcomponents/aggregator.py`, `agentic_ai_backend/agents/conversationagent/README.md` (cutoff setting)

## Sign-off

| Role | Name | Date |
|---|---|---|
| Deployed by | | |
| Prod environment approver | | |
| QA / UAT sign-off | | |
