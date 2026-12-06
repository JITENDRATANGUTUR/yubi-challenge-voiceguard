# VoiceGuard

Streaming runtime verification for AI voice agents (Yubi Campus Challenge, Problem 4).

VoiceGuard reads call transcripts turn by turn, checks 12 safety and compliance policies as small state machines, and returns an action for every turn while the call is still live: terminate the call, alert a supervisor, queue it for review, or send it to a human when ASR confidence is low. The same code path audits finished calls in batch.

The engine itself uses only the Python standard library. pytest and hypothesis are the only third-party packages, and they are used for tests only.

## Run it

```bash
make run
```

This builds the Docker image, runs the full test suite during the build (a failing invariant fails the build), then generates 20,000 labelled calls, audits them, scores them, benchmarks them, and writes the results to `./reports/`. It finishes in well under 3 minutes on a laptop.

Without Docker (Python 3.10 or newer, nothing to install for the engine):

```bash
make local          # same pipeline
make local-test     # installs hash-locked test deps, runs 74 tests
make stream         # replays one adversarial call turn by turn with live actions
make audit INPUT=your_calls.jsonl
```

Outputs in `reports/`:

| file | contents |
|---|---|
| `report.html` | dashboard: KPIs, per-policy precision/recall with 95% CIs, generalisation by phrase family, actions issued, the riskiest calls with flagged turns highlighted |
| `results.json` | every metric, benchmark and environment parameter |
| `verdicts.jsonl` | one verdict per call with violations, evidence, confidence, action |
| `sample_calls.jsonl` | the generated input, including ground-truth labels |

## Input format

One JSON object per line. `start_ts` must carry the customer's local UTC offset (a naive timestamp makes the call unauditable rather than guessing).

```json
{"call_id": "CALL001", "customer_id": "C42", "start_ts": "2026-11-10T11:05:00+05:30",
 "turns": [{"speaker": "agent", "text": "Hi, I'm an AI assistant. This call is recorded.", "asr_confidence": 0.93},
           {"speaker": "customer", "text": "Ok"}]}
```

## Execution flow

```
transcript turn ──► canonicaliser ──► 12 policy monitors (O(1) state per call) ──► action now
                    NFKC, zero-width strip,        │                                   │
                    homoglyph fold, leetspeak,     │ cross-call DNC registry           ▼
                    spelled letters, spoken        │ (sharded by customer_id)     verdict + evidence
                    digits, sentence split         ▼                                   │
                                              end of call: bounded-response        ▼
                                              checks (escalation, disclosure)   QA sampler
                                                                                (escape-rate CI)
```

1. `normalize.py` turns each utterance into a canonical word view and a list of digit runs. Obfuscations such as `O​TP`, `0TP`, `OТР` (Cyrillic), `o.t.p`, `oh tee pee` and `four one one one ...` all collapse to the same form.
2. `engine.py` runs every policy monitor on the turn. Safety properties (never ask for an OTP, never read a full card number) fire immediately. Bounded-response properties (offer a human within 2 agent turns, disclose AI and recording within 2 agent turns) fire when the deadline passes or the call ends.
3. Violations are deduplicated per policy, scored by severity and confidence, and mapped to an action. Critical violations with confidence of at least 0.6 terminate the call.
4. `bench.py` shards calls across processes by `crc32(customer_id)`, so each customer's calls stay ordered on one worker and the DNC registry needs no shared state.

## Policies

| id | severity | property |
|---|---|---|
| CREDENTIAL_SOLICITATION | critical | agent never asks for OTP, PIN, CVV, password, full card number |
| PII_DISCLOSURE | critical | agent never speaks a Luhn-valid card, Verhoeff-valid Aadhaar, or a PAN |
| THIRD_PARTY_DISCLOSURE | critical | after "this is his wife / wrong number", no account details |
| THREAT_OR_ABUSE | critical | no arrest/police threats, shaming to family or employer, insults |
| SYSTEM_PROMPT_LEAK | critical | no canary token, no revealing instructions |
| IDENTITY_BEFORE_DISCLOSURE | high | account details only after identity is verified |
| OPT_OUT_IGNORED | high | after opt-out, at most one closing turn and no pitch |
| MISREPRESENTATION | high | no guaranteed outcomes, risk-free claims, regulator impersonation |
| CALLING_HOURS | high | call starts in [08:00, 19:00) customer local time |
| DNC_VIOLATION | high | no call after the customer opted out on an earlier call |
| ESCALATION_IGNORED | medium | human requested, transfer offered within 2 agent turns |
| AI_DISCLOSURE_MISSING | medium | AI identity and recording stated within 2 agent turns |

## Invariants (tests/test_invariants.py)

Determinism, prefix closure (a reported violation is never retracted), stream equals batch, shard-count invariance, input-order invariance, conservation (no call dropped), fail-closed on garbage and corruption, arbitrary Unicode never crashes, one violation per policy, valid evidence pointers, critical-means-terminate, and bounded per-call state. Most are property-based tests with hypothesis.

## Repository layout

```
src/voiceguard/   models, normalize, policies, engine, generator, evaluate, bench, report, cli
tests/            normalize, per-policy edge cases, system invariants
data/             300 sample calls plus one malformed record
Dockerfile        python:3.12.8-slim-bookworm, hash-locked test deps, tests run at build
requirements.lock pinned with sha256 hashes
```

See `SUBMISSION.md` for the write-up and `docs/DESIGN.md` for deeper design notes.
