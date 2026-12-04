# 01 — Generative AI use cases for the bank

## Why generative AI here

Customers ask the contact centre the same questions every day — "what is the ATM charge?", "why is my balance
lower?" — and the answers live in long policy PDFs or in the statement. Generative AI can answer in plain
language, 24×7, **if** it is restricted to approved sources and to the customer's own data. Where an answer would
create a financial commitment or a regulatory judgement, a human must stay in charge.

## Candidate use cases

| # | Use case | Value | Data needed | Risk if wrong | Decision |
|---|---|---|---|---|---|
| 1 | **Policy & product Q&A (RAG)** — answer questions about fees, charges, account terms, loans, disputes, privacy from approved documents, with citations | Deflects a large share of contact-centre FAQs; consistent answers; instant updates when a policy changes (re-ingest) | Approved policy documents in Azure Blob (`bank-policies`); no customer data | Wrong fee or time limit → mis-selling complaint, regulatory breach, customer loss (e.g. missing the 3-day zero-liability window) | **Implemented** (a) |
| 2 | **Explain my recent transactions** — plain-language summary of the signed-in customer's own recent transactions | Fewer "what is this debit?" calls; financial literacy | The caller's own accounts and transactions, fetched through tool calls under the caller's identity | Leaking another customer's data (privacy breach); inventing a transaction (loss of trust) | **Implemented** (b) |
| 3 | Complaint / dispute triage — classify incoming complaints and draft a reply for an agent | Faster routing, SLA compliance | Complaint text, product, history | Misrouted fraud case; tone issues | Future; human-in-the-loop only |
| 4 | Agent assist — suggest next-best answer and policy snippet to a contact-centre agent | Shorter handle time; the human sends the reply | Policy documents, call transcript | Agent over-trusts a wrong suggestion | Future (same RAG pipeline, internal audience) |
| 5 | Document intake summarisation — summarise uploaded salary slips / statements for a loan officer | Faster underwriting prep | Customer documents (PII-heavy) | Wrong income figure → bad credit decision; bias | Not now — high risk, needs model risk validation |

## What we implemented and why

* **(a) Policy & product Q&A via RAG** — highest volume, lowest data risk (no customer data in the prompt),
  answers can be grounded and cited. Retrieval over documents uploaded by ADMINs to Azure Blob Storage; answers
  only from retrieved context, otherwise "I could not find this in the bank's documents".
* **(b) Plain-language explanation of the logged-in customer's recent transactions** — high value and a good test
  of safe tool use: the model never receives data up front; it must call `get_recent_transactions(account_id)`,
  and the service checks ownership before executing the call.

## What generative AI must NOT do in this bank

| Never | Control |
|---|---|
| Move money, approve or reject transfers, loans, limit increases, refunds or waivers | Action-request guardrail refuses; the model has **no** write tools; the system prompt forbids it |
| Give personal investment, tax or legal advice, or say whether a customer is eligible for a product | Advice guardrail + system prompt scope; disclaimer on every reply |
| Reveal another customer's data, or full account/card numbers | Tools run with the caller's identity (403 → `ACCESS_DENIED`), output masking of foreign account numbers and PII |
| Answer from its own general knowledge about the bank's fees or rules | Grounding rule, similarity threshold, JSON schema with mandatory citations, "no source → no answer" |
| Make credit, fraud or KYC decisions | Out of scope; such decisions stay with authorised staff and rule engines |
| Store or log raw personal data | PII masked before the model and before logs/audit |
| Pretend to be human | Disclaimer "AI-generated", escalation path to a human on request or low confidence |
