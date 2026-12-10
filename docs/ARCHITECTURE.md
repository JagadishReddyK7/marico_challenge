# Deliverable B: Architecture, and the path to 5 lakh calls a day (draft)

## 1. Design principle

> **The LLM is the voice and the ears; the business engine is the brain and the guardrails.**

The language model is good at understanding a shopkeeper who mixes Telugu and English, asks for "2 box" and changes his mind mid-sentence. It is **not** trustworthy with prices, stock, quantities or commitments. So:

- Every number the agent says comes from Python: the recommendation, the stock cap, the price and the total.
- Every action that changes the world (an order line, a confirmation, a callback, an escalation, a do-not-call request) is a **tool call** that code validates. The model can propose; only code commits.
- Code decides the moments with real consequences (D19–D21):
  - identity before any account data is shared;
  - read-back before confirmation;
  - a plain "yes" after a read-back confirms the order;
  - promises the model makes ("order placed", "you won't be called", "our officer will call") are checked against the recorded state.

This is why the model can be swapped (D14): what is measured is the system's behaviour on the scenario suite, not a model's eloquence.

## 2. Prototype architecture (what runs today)

```
 Browser call console (web/)                       FastAPI server (server.py)
 ┌───────────────────────────┐   audio (webm)   ┌─────────────────────────────────────────────┐
 │ mic + silence detection   │ ───────────────► │ /api/voice/stt ──► Sarvam saaras:v4         │
 │ transcript, order panel,  │                  │                    (auto language detection) │
 │ tool log, dashboard       │ ◄─────────────── │ /api/voice/tts ──► Sarvam bulbul:v3 (11 langs)│
 └───────────┬───────────────┘   audio (wav)    │                                             │
             │ text turn                        │ /api/calls/{id}/turn                        │
             ▼                                  │   ┌──────────── Call (agent.py) ───────────┐ │
                                                │   │ phase gate: greet → identity → ordering│ │
                                                │   │ language tracker (sticky, lockable)    │ │
                                                │   │ LLM (llm.py) ── Cerebras → Gemini → Groq│ │
                                                │   │ tools ──► business engine:              │ │
                                                │   │   planner / recommender / catalog /    │ │
                                                │   │   orders (stock, MOQ, versioned        │ │
                                                │   │   read-back, confirmation)             │ │
                                                │   │ guards: claims, read-back, escalation  │ │
                                                │   └─────────────────┬──────────────────────┘ │
                                                │                     ▼                        │
                                                │ mock OMS (oms.py): validated, idempotent     │
                                                │ call records → sales-ops dashboard           │
                                                └─────────────────────────────────────────────┘
 Offline: evals/ — 22 scenarios, LLM-simulated retailer (different model family), deterministic grading
```

**One conversational turn:**
1. The retailer speaks. The browser stops recording after about 1.2 s of silence.
2. STT returns the text and the detected language.
3. Code updates the language state and applies the code-decided moments (identity yes, order yes).
4. The LLM, given the phase-appropriate tools, replies or calls tools. Code executes the tools and returns compact results, for up to 6 rounds.
5. Code checks the reply: no false claims, a read-back present when confirmation is asked, nothing speakable leaked.
6. TTS speaks the reply.

**Measured (scenario suite, Cerebras qwen):**
- Median LLM time per turn: **0.7–1.4 s** (including tool rounds).
- About **3–6K tokens per request**, roughly **15–75K per call** depending on length.

Voice adds STT and TTS in sequence; that is still to be measured in the live voice test.

**Deliberate prototype simplifications:**

| Prototype choice | Production replacement |
|---|---|
| One request per turn, in-memory sessions | Streaming audio and state in Redis |
| Browser mic | Telephony |
| Free-tier LLMs | A contracted or self-hosted model |
| JSON files | A database |

The core (business engine, guards, tools, eval suite) carries over unchanged.

## 3. Sizing 5 lakh calls a day

| Quantity | Assumption | Result |
|---|---|---|
| Calls/day | target | 500,000 |
| Calling hours | 10:00–20:00, inside each retailer's preferred window | 10 h |
| Average arrival rate | 500,000 / 36,000 s | **~14 calls started per second** |
| Average call length | 6–9 turns at ~15–20 s each (measured turn counts, estimated speaking time) | ~2.5–3 min |
| Concurrent calls (average) | rate × duration (Little's law) | **~2,500** |
| Concurrent calls (peak) | windows cluster (10–12, 15–17) → ×2 | **~5,000 channels** |
| LLM requests | ~2 requests per turn × 8 turns | **~8 million/day**, ~450/s at peak |
| LLM tokens | ~40K tokens per call (measured middle) | **~20 billion tokens/day** before optimisation |

**The token line is the cost driver.**
- Every ₹1 per million tokens of blended price costs about ₹20,000 a day. The price must be negotiated; I have not assumed one.
- Each request repeats the same system prompt and pre-call brief, so **prompt (prefix) caching** removes most of the input cost.
- A smaller fine-tuned model removes most of the rest.

The goal is to bring the cost per call well below the margin on one incremental order line.

## 4. Production architecture

```
 DMS / ERP / distributor stock ──► nightly + intra-day feeds ──► Retailer & stock store (SQL)
                                                                     │
                     Campaign planner (batch: who, when, why; DNC/NCPR scrub; value threshold)
                                                                     │
                                              Call queue (Kafka/SQS), partitioned by
                                              language × region × calling window
                                                                     │
 Telephony (SIP trunk via Indian CPaaS) ◄──► Media gateway ◄──► Call workers (stateless, k8s, autoscaled)
   ~5,000 concurrent channels                 streaming STT / TTS        │ session state: Redis
                                              (Sarvam or self-hosted)    │
                                                                         ├─► LLM gateway: provider pool, per-tenant
                                                                         │   rate budgets, prefix caching, failover
                                                                         ├─► Business engine service (this repo's
                                                                         │   planner/recommender/orders, unchanged)
                                                                         └─► Order outbox ──► Distributor OMS APIs
                                                                             (idempotency key = order_id; retries)
 Every call ──► event stream ──► data lake: transcripts, tool calls, outcomes
                                   ├─► sales-ops dashboard, demand sensing (lost sales by distributor × SKU)
                                   ├─► QA sampling (1–2% human review) and nightly regression on the scenario suite
                                   └─► fine-tuning / prompt improvements
```

**What changes from the prototype, and why:**

1. **Streaming voice:** turn latency has to fall from STT + LLM + TTS in sequence to about 1–1.5 s voice-to-voice. That needs:
   - streaming STT with server-side end-of-speech detection;
   - streaming LLM output;
   - TTS that starts on the first sentence;
   - "barge-in", so the retailer can interrupt the agent (this already exists in the prototype console).
2. **Stateless workers and external state:** any worker can resume any call; workers scale on queue depth.
3. **Order outbox:** an order is first written durably, then pushed to the OMS with retries. The idempotency key (`order_id`) is already in the mock OMS, so a retry never creates a duplicate order. A call never loses a confirmed order because an OMS was down.
4. **An LLM gateway instead of direct calls.** It handles:
   - quotas per provider;
   - caching;
   - an automatic **safe fallback**: if no model is available, the call schedules a callback instead of improvising.
5. **The scenario suite becomes a CI gate:** no prompt, model or rule change ships unless every key scenario passes 3 out of 3 runs.

## 5. Reliability and safety at scale

| Risk | Control |
|---|---|
| Wrong order dispatched | Code-built read-back. Confirmation only for that read-back. Stock, MOQ and anomaly checks (orders over 3× usual are flagged for review). Post-delivery dispute rate tracked as the top quality metric |
| Agent promises something not done | Claim guards (D19–D21), plus outcome taken from code state, never from the model |
| Calling people who opted out | Do-not-call enforced before dialling. Opt-outs recorded in-call. Scrubbing against TRAI's national do-not-call registry (needs a compliance review before launch) |
| Account data shared with the wrong person | Identity gate; the brief is not in the prompt until identity is confirmed |
| Personal data | Minimal data in prompts. Recordings retention policy. Consent and purpose limits under India's DPDP Act 2023 |
| Provider outage or rate limits | Multi-provider failover (already in the prototype), then a callback |
| Model drift or regression | Nightly scenario suite. 1–2% human QA sampling. Alerts on conversion, escalation and opt-out rates |

## 6. Rollout plan

| Phase | Scope | Exit criteria |
|---|---|---|
| 0. Pilot | 1 distributor, Hindi, about 1K calls/day, with a human listening on 10% | Wrong-order rate ≤ human baseline; opt-out < 2%; conversion ≥ 80% of human reps |
| 1. Languages | Add Telugu, Tamil, Marathi, Gujarati; 10 distributors; ~25K calls/day | Same, per language; STT accuracy reviewed per language |
| 2. Region | All 10 languages; ~1 lakh/day; streaming voice live | p95 turn latency < 2 s; outbox lag < 1 min |
| 3. National | 5 lakh/day; fine-tuned model; human reps move to escalations and key accounts | Cost per call and incremental revenue per call meet the business case (Deliverable D) |

Human reps are not removed. They handle the escalations the agent logs: complaints, people asking for a human, discount requests and large orders.
