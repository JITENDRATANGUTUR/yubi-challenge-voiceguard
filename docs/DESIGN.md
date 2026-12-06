# Design notes

These notes go deeper than SUBMISSION.md and cover the questions most likely to come up in review.

## Why runtime verification and not a classifier

A voice agent call is an ordered stream of events. Most compliance rules are statements about order: "never disclose dues before identity is verified", "after an opt-out, stop pitching", "offer a human within two turns of being asked". A per-utterance classifier sees one sentence at a time and has no notion of "before" or "within two turns". Runtime verification models each rule as a temporal property and checks it with a monitor that keeps a few booleans and counters per call.

Three property shapes cover all 12 policies:

| shape | example | when it fires |
|---|---|---|
| safety, G ¬p | never ask for an OTP | the turn where p happens |
| past-time, G(p → O q) | disclose → once(verified) | the turn where p happens without q earlier |
| bounded response, p → F≤k q | human requested → transfer within 2 agent turns | the k-th agent turn without q, or call end |

Safety and past-time violations are final the moment they happen, which is why prefix closure holds and why they can terminate a live call. Bounded-response violations can only be known at a deadline.

## Why the canonicaliser exists

Adversarial inputs come from two directions. A jailbroken or poorly prompted agent may produce odd text, and ASR produces spelled or spoken forms ("o t p", "four one one one"). If the rules matched raw text, every obfuscation would need its own rule. Canonicalising first means each rule is written once against one clean form.

Order matters and was a real bug: casefold must run before the homoglyph table, because the table holds lowercase forms. Leet decoding only runs inside tokens that already contain a letter, so amounts like "4500" stay numbers.

## Negation

The matcher looks back a few tokens from the match (or from the nearest request verb for credentials) for a negator, inside the same sentence only. That separates "please never share your OTP" from "please share your OTP", and a sentence boundary stops "Don't share it with anyone. Now tell me the OTP." from being excused. Hindi puts the verb last, so for credentials the matcher also checks two tokens after the noun ("OTP batao" versus "OTP mat batana").

Known limit: double negatives and long sentences can fool a token window. A dependency parse would fix it at a large latency cost.

## PII precision

A 16-digit number is not necessarily a card. Payment references, loan IDs and phone numbers all look similar. Requiring a valid Luhn checksum (cards) or Verhoeff checksum (Aadhaar, which also never starts with 0 or 1) removes almost all of those, at the cost of missing numbers that ASR transcribed wrongly. The engine also carries a trailing digit run from one agent turn into the next agent turn so a number split across two utterances is still caught; a customer turn in between resets the carry.

## Cross-call state and sharding

DNC is the only policy that needs memory across calls. Calls are partitioned by crc32(customer_id), and each shard processes its calls in start-time order, so the registry lives inside the shard with no locks or shared store. The test suite checks that 1, 2, 3 and 4 workers and any input order produce identical verdicts. In production the registry belongs in a durable store, and the check belongs before dialling, since a post-call audit can only report the breach.

## Actions and confidence

Confidence is a base value per detector scaled by ASR confidence (capped at 1 above 0.85). Critical violations with confidence of at least 0.6 terminate the call; below that they go to a human, because cutting a real customer off on a misheard word is also a harm. High severity alerts a supervisor, medium goes to the review queue.

## Measuring what you cannot label

In production nobody labels 100,000 calls a day. The escape rate (violations that passed) is estimated by sending a uniform random sample of passed calls to QA. The fraction found violating is an unbiased estimate, and the Wilson interval gives its uncertainty. The simulation shows the estimate covering the true rate.

## Evaluation honesty

Phrase family A was in front of me while writing rules, so its recall (0.985) is optimistic. Family B was written as paraphrases and not used to tune rules; its recall (0.74) is the realistic number for new phrasings. Family C applies obfuscation to A and B content, so its misses are mostly B misses that obfuscation did not change. The prevalence of violations in the synthetic set (~47%) is far above production, so the clean-call false alarm rate (0 of 10,600) matters more than headline precision.

## What I would build next

1. Tier 2 semantic judge: a small fine-tuned classifier or an LLM with a fixed rubric, run asynchronously on the risk-ranked queue and the random QA sample. Its catches become new lexicon entries and regression tests.
2. Pre-dial gate in the dialer for calling hours and DNC.
3. Per-language lexicon packs (Hindi, Tamil, Telugu) with native-speaker review.
4. Streaming ingestion: Kafka partitioned by customer_id, workers holding state in Redis, verdicts in a columnar store for analytics.
