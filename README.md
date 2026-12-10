# AI telecalling agent for General Trade reorders

This is my prototype for the Marico candidate challenge. The agent calls a kirana store owner, checks it is talking to the right shop, suggests what to reorder and how much from the shop's own purchase history, takes the order in the owner's language, and pushes a confirmed order to the distributor's order system.

The idea I built everything around: **the model talks, the code decides.** The LLM understands the shop owner and phrases the replies. Every number it says (price, quantity, stock), and every action (adding a line, confirming, scheduling a callback, escalating), goes through Python that checks it first. The model can propose; only code commits.

**Demo video:** [watch on Google Drive](https://drive.google.com/file/d/1F6oSJcQQPtcZR-d-A8cpSYKyFa5Knfwo/view?usp=sharing)

**Slides:** [solution and architecture](submission/Solution_Presentation.pdf) · [scaling to 5 lakh retailers](submission/Scalability_Approach.pdf)

## What it can do

- **Plan the day.** It ranks retailers by the value of what is due × how overdue they are, in each shop's preferred calling window. Do-not-call shops are never dialled.
- **Recommend.** It works out what is likely to have run out, suggests enough for the next cycle plus delivery time and a buffer, and caps it at what the mapped distributor actually has in stock. If the owner says how many are left on the shelf, it recalculates.
- **Talk in their language.** Hindi, Telugu, English and Hinglish/Tenglish are tested end to end; 10 languages are wired. It follows a switch mid-call, and an explicit "talk in English" sticks.
- **Take the order safely.** Unit conversion (it asks for pieces when someone says "2 boxes"), MOQ, stock limits, unusual quantities, a read-back built by code, and confirmation only for the read-back the owner just heard.
- **Handle the hard calls.** Busy (callback), not interested, complaints and requests for a person (escalated to a rep), discount asks (logged, nothing promised), wrong person (nothing disclosed), do-not-call requests, out-of-stock items (in-stock alternative offered, lost demand recorded).
- **Report.** A sales-ops dashboard with conversion, order value, outcomes, escalations, callbacks, lost demand by distributor and SKU, and competitor schemes mentioned on calls.

## Run it

Needs Python 3.11+ (I used 3.13), and Chrome or Edge for the microphone.

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env        # then add your API keys
.venv\Scripts\python -m uvicorn server:app --port 8000
```

Open http://localhost:8000, pick a retailer from the queue and press **Start call**. You play the shop owner: speak (🎤) or type.

Keys go in `.env` (git-ignored):

| Key | Used for |
|---|---|
| `GEMINI_API_KEY`, `GROQ_API_KEY` | The agent's LLM. The order in `LLM_PROVIDER_ORDER` is the failover order. A second Gemini project can be added as `GEMINI2_*` (the free quota is per project). Any OpenAI-compatible provider can be added with `NAME_API_KEY`, `NAME_MODEL`, `NAME_BASE_URL` |
| `SARVAM_API_KEY` | Speech-to-text (detects the language of each reply) and text-to-speech |

Without a Sarvam key the console falls back to the browser's own speech, which handles one fixed language per call. Typing always works.

Other ways to run it:

```powershell
.venv\Scripts\python scripts\chat.py R013                    # a call in the terminal
.venv\Scripts\python -m pytest -q                            # 157 tests, no API keys needed
.venv\Scripts\python -m evals.run                            # the 22 call scenarios with a simulated retailer
.venv\Scripts\python scripts\show_eval.py <eval folder> CS04  # read one scenario's transcript
```

## How it works

```
Browser / phone ──audio──> Sarvam STT ──text──> Call agent ──tool calls──> Business engine (plain Python)
      ^                                         |  phases: greet → confirm shop → order    planner, recommender,
      └──────audio────── Sarvam TTS <──reply────┘  language tracking, reply checks          product matching, order rules
                                                   LLM with provider failover                     │
                                                                                                   ├─> Distributor OMS (mock)
                                                                                                   └─> Call records → dashboard
```

- `marico_agent/planner.py`: who to call, when and why. It also builds the pre-call brief.
- `marico_agent/recommender.py`: due items, suggested quantity (order-up-to), alternatives, cross-sell.
- `marico_agent/catalog.py`: spoken product names to SKUs; boxes, dozens and litres to selling units.
- `marico_agent/orders.py`: order state, stock and MOQ checks, versioned read-back and confirmation.
- `marico_agent/agent.py`: the conversation. Call phases, tools, language handling, and the checks on what the model says.
- `marico_agent/llm.py`: one client for several providers, with failover on rate limits, timeouts and account errors.
- `marico_agent/voice.py`, `marico_agent/oms.py`, `server.py`, `web/`: speech, the mock OMS, the API and the console.

The business rules, with worked examples from the data, are in [docs/BUSINESS_LOGIC.md](docs/BUSINESS_LOGIC.md). The architecture and the plan to scale to 5 lakh retailers are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Every design decision, what I rejected, and the known weaknesses are in [docs/DECISIONS.md](docs/DECISIONS.md).

## How I tested it

1. **Unit tests (157).** The business rules, plus every safeguard on the model, run against a scripted fake LLM, so they are deterministic and need no keys.
2. **Call scenarios (22).** They cover the brief's cases, including the surprise ones (out of stock, quantity changed midway, Hindi to English switch, complaint about a past order, boxes instead of pieces, refusal with a callback). The retailer is simulated by an LLM from a different model family than the agent. Pass or fail is decided by code on the call record (what was ordered, confirmed, logged), not by another model's opinion.
3. **My own calls.** I'm a Telugu speaker, so I ran Telugu calls by voice and typed Hindi/English ones. These found the most important bugs:
   - "ఒకటి తక్కువ" (one less) was being set as a quantity of 1;
   - a refused item was offered again;
   - an order was recited but never entered;
   - spelling mistakes in spoken Telugu.

   Each one is now fixed in code, not just in the prompt, and has a regression test.

**Results.** The scenario runs and what each failure was are in [docs/EVAL_RESULTS.md](docs/EVAL_RESULTS.md). In short: the suite keeps finding real bugs, which I fix in code with a test (D26–D29 in DECISIONS are from the last evening). On 10 Dec, free-tier Gemini was overloaded (503s, timeouts and the 500-requests-a-day cap), and that caused most of the remaining failures. A failure caused by the provider shows up as a code-written "sorry, we'll call you back" line, never as a wrong order.

## What is not done (yet)

- No real telephony. The browser stands in for the phone. Production would use a SIP trunk with streaming speech.
- The OMS is a mock with the real contract: validated payload, idempotent on order ID.
- Free LLM tiers are the weakest point for a live demo. Rate limits, overload errors and daily caps are real. That is why there is failover, a short retry on overload, and a safe fallback: the agent apologises and books a callback rather than going silent.
- Latency. On free Gemini, the median turn in a scenario took 1.5–7 s of model time in the last run, and longer when Google is overloaded. A phone call needs a contracted low-latency model and streaming (see ARCHITECTURE).
- Assamese has no Sarvam voice yet, so it uses the Bengali voice. Languages other than Hindi, Telugu and English are wired but not tested by a native speaker.

Data: `Marico_Synthetic_Data.xlsx` (provided with the challenge). The simulated "today" is 20 Nov 2026, the date the data's "days since purchase" counts from.
