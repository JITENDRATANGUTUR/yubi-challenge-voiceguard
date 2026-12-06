# Problem 4 – AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Sai Jitendra T
**Institution & Roll Identifier:** Vellore Institute of Technology, Vellore | 23BCT0038
**GitHub Repository Link:** https://github.com/JITENDRATANGUTUR/yubi-challenge-voiceguard
**Target Commit Hash:** 81810b256dd2cf647526e2365c00e306ac0aa394

## 1. Problem Definition

An AI agent places ~100,000 collection calls a day. Any call can leak a card number, ask for an OTP, discuss debt with a relative, threaten the customer or obey an injected instruction. The auditor must check every call, act while it is live, survive obfuscated or noisy transcripts, and never pass a call it could not read.

## 2. Solution Approach with Use Case

1. The voice stack streams each transcribed turn to VoiceGuard.
2. VoiceGuard canonicalises the text and updates 12 policy monitors.
3. It returns an action at once: terminate, alert supervisor, review, or human review when ASR confidence is low.
4. At call end it closes deadline checks and records opt-outs for the DNC registry.
5. QA reviews the riskiest calls plus a 2% random sample of passed calls, giving a confidence interval on the escape rate without labels.

Trade-off: Tier 1 uses deterministic rules, not an LLM judge. Rules run in microseconds, cite the exact turn, replay identically and are defensible to a regulator. The cost is lower recall on unseen paraphrases, measured below.

## 3. User Interface

`reports/report.html` shows KPIs, per-policy precision/recall with 95% intervals and the riskiest transcripts with flagged turns highlighted. `make stream` replays a call printing live actions.

## 4. System Architecture & Technical Approach

Each policy is a temporal property compiled to a small state machine: safety (G ¬credential_request), past-time (disclose → once(verified)) and bounded response (human_requested → transfer within 2 agent turns). State per call is O(1), so streaming and batch share one code path.

The canonicaliser applies NFKC, strips zero-width characters, folds homoglyphs, decodes leetspeak, rejoins spelled letters, converts spoken English and Hindi digits, and splits sentences so negation stays local. Negation-aware matching separates "never share your OTP" from "tell me the OTP", including Hindi verb-final order ("OTP batao" versus "OTP mat batana").

PII matching validates Luhn (cards) and Verhoeff (Aadhaar) checksums and joins digits across consecutive agent turns. A canary token in the system prompt catches leaks exactly. Sharding by crc32(customer_id) keeps cross-call DNC state local without locks.

## 5. Invariants, Concurrency & Edge Conditions

74 tests, mostly property-based (hypothesis), assert: determinism; prefix closure; stream equals batch; identical verdicts across 1–4 workers and any input order; one verdict per input; fail-closed on garbage, corruption and naive timestamps; no crash on arbitrary Unicode; one violation per policy; valid evidence; critical means terminate; bounded state.

Edge cases: obfuscated OTP requests, "pin code", "card ending 4242", Luhn-invalid references, digits split across turns, 07:59:59 and 19:00:00, Hinglish opt-outs, refused injections, "returns are not guaranteed".

## 6. Empirical Benchmarks & Performance Metrics

Environment: Linux x86_64, 2 vCPU, Python 3.13; 20,000 synthetic calls, seed 2026, ~47% violating. Family A phrasings guided rule writing, B is held-out paraphrases, C is obfuscated A and B.

| metric | value |
|---|---|
| micro precision / recall | 0.991 / 0.906 |
| recall A / B / C | 0.985 / 0.741 / 0.945 |
| clean calls falsely flagged | 0 of 10,600 (95% upper 0.036%) |
| per-turn latency, cold cache | p50 32 µs, p99 112 µs |
| throughput | 4,900 calls/s (1 core), 8,500 (2) |
| 100k-call run | same metrics, 86 s |

Peak demand (10x average) is 11.6 calls/s: ~700x headroom. B recall of 0.74 is the honest unseen-phrasing number.

## 7. Trade-Off Analysis & Scalability Limits

Rules trade paraphrase recall for latency, determinism and explainability. Checksums trade ASR-garbled numbers for precision. Sentence-window negation is cheap but can misread double negatives. Fail-closed adds review load but never silently passes.

At 10x, CPU is not the limit; the in-memory DNC registry, verdict I/O and the recall ceiling are. Remediation: Kafka partitioned by customer_id feeding stateless workers with Redis state; DNC and hours enforced pre-dial in the dialer; an asynchronous Tier 2 semantic classifier or LLM judge on the risk-ranked and random QA queues, feeding misses back into the lexicon.

## 8. AI Assistance Audit Log

Tool: Claude Opus 5.5 (Anthropic) for scaffolding, tests and drafting; every claim was verified by running code.

1. The homoglyph table ran before casefolding, so uppercase Cyrillic "OТР" slipped through. A unit test caught it; casefold now runs first.
2. The first engine checked disclosure before updating verification state, flagging "Thanks for verifying. Your EMI is overdue." Sentences are now processed in order.
3. The leet map turned "Hello!" into "helloi". "!" was removed.
4. The generator ended wrong-party calls early but kept labels it never produced, inflating false negatives. Labels are now restricted on that path.
