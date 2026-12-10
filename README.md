# Marico AI Sales Agent: General Trade telecalling prototype

A voice agent calls kirana and general-trade retailers. It recommends what to reorder, takes the order in the retailer's language, and pushes a structured order to the distributor's order-management system (OMS).

**Design principle:** the LLM is the *voice and ears*, and the Python business engine is the *brain and guardrails*. Every number the agent says, and every order it books, comes from code: replenishment, stock, prices, minimum order quantity (MOQ) and confirmation. The model cannot invent a price or confirm an order the retailer never heard.

## Run it

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env          # then add free-tier keys (see below)
.venv\Scripts\python -m uvicorn server:app --port 8000
```
Then open http://localhost:8000. Use Chrome or Edge for microphone access. API docs are at `/docs`.

| Key in `.env` | Used for | Free tier |
|---|---|---|
| `CEREBRAS_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY` | Agent LLM, with automatic failover in `LLM_PROVIDER_ORDER` | yes |
| `SARVAM_API_KEY` | Indic speech-to-text (auto language detection) and text-to-speech | trial credits |

Without Sarvam, the console falls back to the browser's speech recognition and voice. Text input always works.

### Other entry points
```powershell
.venv\Scripts\python scripts\chat.py R013                    # interactive call in the terminal
.venv\Scripts\python -m pytest -q                            # unit + guard tests (no LLM needed)
.venv\Scripts\python -m evals.run --surprise                 # scenario suite with an LLM-simulated retailer
.venv\Scripts\python scripts\show_eval.py <eval dir> CS04    # read a scenario transcript
```

## What's where

| Path | What it does |
|---|---|
| `marico_agent/data.py` | Loads and validates the Excel data (products, retailers, history, distributor stock) |
| `marico_agent/recommender.py` | Replenishment (order-up-to policy), alternatives, cross-sell selection |
| `marico_agent/planner.py` | Whom to call today, when, why; do-not-call and low-value deferral; pre-call brief |
| `marico_agent/catalog.py` | Spoken product → SKU resolution; units (box / dozen / litre) → selling units |
| `marico_agent/orders.py` | Order state: stock caps, MOQ, anomaly checks, versioned read-back and confirmation |
| `marico_agent/agent.py` | Conversation loop: call phases, tools, language handling, guards on LLM behaviour |
| `marico_agent/llm.py` | OpenAI-compatible client with failover across free providers |
| `marico_agent/voice.py` | Sarvam STT/TTS |
| `marico_agent/oms.py` | Mock distributor OMS (validation, idempotent intake) |
| `server.py`, `web/` | FastAPI backend, call console, sales-ops dashboard |
| `evals/` | Scenario suite (core and surprise scenarios from the brief) with deterministic grading |
| `docs/DECISIONS.md` | Every design decision: why, what was rejected, known weakness |
| `docs/BUSINESS_LOGIC.md` | When to call, what and how much to recommend, cross-sell, escalation |

Simulated "today" is **2026-11-20**, the date the data's `Days Since Purchase` column is relative to (DECISIONS D4).
