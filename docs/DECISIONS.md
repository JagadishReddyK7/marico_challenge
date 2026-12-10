# Decision Log

Each entry records what we decided, why, and what we rejected. Use this to prepare for the interview.

---

### D1. LLM for language, deterministic code for business rules
- **Decision:** The LLM handles understanding and replies. Stock checks, pricing, recommendations, quantity suggestions, order state and confirmation live in Python and are exposed to the LLM as tools.
- **Why:** LLMs are excellent at messy multilingual speech but unreliable with numbers and rules: they may invent prices, over-commit stock or "confirm" orders early. Marico's OMS needs orders that are correct every time. Code-owned rules are testable, auditable and explainable to a sales head.
- **Rejected:** Putting the whole catalogue and history in the prompt and letting the LLM decide. It is cheaper to build but not auditable, and it fails the stock, discount and confirmation scenarios unpredictably.

### D2. Provider-agnostic LLM with a free-tier fallback chain *(revised 9 Dec)*
- **Decision:** Use the `openai` SDK against OpenAI-compatible endpoints: Gemini, Cerebras and Groq, tried in a configurable order. On a rate limit (429) or error, fail over to the next provider. The primary is chosen by a **measured bake-off** on our own prompts (tool-call accuracy, Hindi quality, latency).
- **Why:** Budget is ₹0. Free tiers in Dec 2026 are small and keep changing: Gemini Flash is about 20 requests/day; Flash-Lite about 500/day; Groq about 1K/day but a low tokens-per-minute cap; Cerebras about 1M tokens/day. These are third-party figures to be verified in each console. No single free tier reliably covers development, testing and a live demo. Failover is also what production would need (vendor outages).
- **Rejected:** A single provider, where one 429 in front of the interviewers kills the demo. A local model (Ollama): unlimited, but slower on a laptop and weaker in Indic languages; kept as an optional last resort.
- **Known weakness:** The providers differ in quality, so a failover mid-call may change tone slightly. Mitigated by a short, strict prompt and by tools that enforce correctness regardless of the model.

### D5. Token budget and pre-call brief
- **Decision:** Before the call, the engine computes a compact **brief** (retailer, due SKUs with suggested qty and stock, cross-sell candidate). It goes into the system prompt. Tools return compact JSON. Target ≤ 6K tokens per request.
- **Why:** (1) Fewer tool round trips means lower latency, which is 20% of the score. (2) Free tiers cap tokens per minute or day, and some cap context per request. (3) The brief is exactly what a good human rep reviews before dialling.
- **Rejected:** Dumping the whole catalogue and history into the prompt (slow, expensive, worse reasoning), and fetching everything by tool (slow).

### D6. Versioned order confirmation
- **Decision:** Each order change increments a version. `read_back_order` records which version was read. `confirm_order(version, retailer_words)` fails if they differ.
- **Why:** Guarantees that the confirmed order is exactly the one the retailer heard (CS04, CS17, surprise "quantity change midway").
- **Known weakness:** The LLM still interprets whether the retailer said yes. Production fix: keyword or DTMF confirmation plus an SMS order summary.

### D7. Scripted scenario tests rather than only LLM-simulated retailers
- **Decision:** The 19 data scenarios plus 6 surprise scenarios run as scripted retailer lines, graded on **structured outcomes** (order lines, flags, callbacks), not on the agent's wording.
- **Why:** Reproducible, cheap on free tiers, and gradable automatically. An LLM-simulated retailer is used only for a few free-form runs.

### D3. Browser voice instead of real telephony for the prototype
- **Decision:** Two-way voice in a browser call console. Sarvam AI provides Indic STT/TTS, with the browser Web Speech API as fallback.
- **Why:** The brief requires outbound calling to be simulated or consent-based. A browser demo is reliable live, and the architecture keeps the telephony adapter (Exotel/Twilio SIP) as a swap-in layer (see roadmap).
- **Why Sarvam:** It is built for Indian languages and code-mixed speech, which matters for 10 regional languages. Windows browser TTS has few or no Indic voices.

### D4. Data-quality issues found in the synthetic workbook (handled, not ignored)
| Finding | How we handle it |
|---|---|
| README says 100 inventory rows and 20 scenarios; the workbook has **200** rows and **19** scenarios (CS20 missing) | Trust the data and note the discrepancy |
| Every history row satisfies `Order_Date + Days_Since_Last_Order = 2026-11-20`, the same date as the inventory snapshot | Use **2026-11-20 as the simulated "today"** so recency maths is consistent |
| Each retailer has exactly one history row per SKU (10 SKUs each), so it is a summary, not a transaction log | Treat it as a retailer×SKU profile (last, previous, avg monthly) |
| **R001 Sharma Traders**, the retailer in the brief's sample call, is flagged **Do-Not-Call**; so are R025 and R082 | The call planner excludes DNC retailers; we demo the sample flow on a different Hindi retailer and show that R001 is blocked |
| Distributors are not regional: D001 serves Jaipur and Chennai alike | Always use Retailer_Master's mapping, as the brief instructs |
| 80 history rows are for SKUs now **out of stock** at the retailer's distributor; 188 have avg monthly qty above available stock | The recommender caps at stock and offers in-stock alternatives (CS03, CS13) |
| 32 retailers' Preferred_Brands include brands they've never bought | Treat as a cross-sell signal |
| 18 of 22 "Saffola Gold replenishment" retailers already buy it: this is replenishment, not cross-sell | Label correctly in logic |
| No box/case conversion is given | Never guess; ask the retailer for pieces (CS07) |
| Saffola Gold has two packs (1 L, 5 L); "10 litre" is ambiguous | Ask "10 one-litre packs or 2 five-litre packs?"; the README defaults to 1 L units |

### D8. Languages: all 10 wired in, three verified in depth *(9 Dec, agreed)*
- **Decision:** All 10 languages are handled end to end (prompt, STT/TTS language codes). Deep testing covers **Hindi/Hinglish, English and Telugu**.
- **Why Telugu over Tamil:** Tamil has more retailers (15 vs 10), but quality we cannot judge is quality we cannot claim. The candidate is a native Telugu speaker, so Telugu output is checked by a human. Hindi and English are the surprise-scenario languages.
- **Known gap:** Sarvam TTS appears not to cover Assamese (Odia unverified). Fallback: text in the native script on screen, with a Hindi or English voice. Stated openly, not hidden.

### D9. No local or self-hosted model in the prototype
- **Decision:** No Kaggle T4 or laptop model; three free cloud providers with failover.
- **Why:** The laptop has no GPU (Intel graphics, 16 GB RAM). Kaggle notebooks aren't servers: they need a tunnel, time out, and are fragile live. Models that fit a T4 (~7–8B) are clearly weaker in Hindi and Telugu and in tool calling.
- **Where it belongs:** The scale roadmap. At 5 lakh calls a day, a self-hosted fine-tuned model is a serious cost lever.

### D10. Replenishment: periodic-review "order-up-to" per retailer × SKU
- **Decision:** Estimate shelf stock = last qty − daily rate × days since. Due if it runs out before the next cycle plus lead time. Suggest enough for cycle + 2 days lead + 20% safety, capped by distributor stock.
- **Why:** The standard replenishment policy for a fixed visit or call cycle, built only from fields we have. Every number can be said back to the retailer.
- **Rejected:** "Days since last order ≥ purchase frequency". In this data it flags 74% of retailer×SKU pairs as due regardless of quantities, because SKUs are bought 7–45 days apart while cycles are 4–33 days.
- **Known weaknesses:** Assumes the shelf was near-empty at the last delivery and sales are steady. The agent still *asks* about current stock, and the retailer's word overrides the estimate.

### D11. The agent raises only the top 4 due SKUs
- **Why:** The full due list averaged 1.5× the typical order value and up to 10 SKUs; nobody stays on a call for that. Top 4 by rupee value gives a median of 1.15× the typical order value. The rest are available if the retailer asks.

### D12. Cross-sell: respect the sales-team flag, then a high data bar
- **Decision:** Use `Cross_Sell_Opportunity` first. If it's "No clear opportunity" → **no pitch**. Otherwise, fall back to data only if ≥ 50% of same-segment peers stock the SKU. One suggestion per call, after the core order, at a trial quantity (half the peer median per cycle). The pitch uses data facts only: margin (MRP − billing), price per ml.
- **Why:** The first version pitched to 100% of retailers. That's pushy and ignores a data signal (CS14: "relevant, non-pushy").
- **Note:** 18 of 22 "Saffola Gold replenishment" retailers already buy it, so that flag is treated as a replenishment nudge, not a new product.

### D13. Order safety rules live in code (orders.py)
- Versioned read-back and confirmation (D6). Stock cap per mapped distributor. MOQ and whole units. No discount field exists, so none can be applied (CS08). Quantity > 3× the retailer's usual needs explicit re-confirmation (guards against STT "fifteen"/"fifty" errors). Shortfalls are recorded as **unfulfilled demand** (lost-sales signal for supply planning). Order value > 3× typical gets a review flag but is not blocked.
- **Data note:** In this data no retailer falls below the ₹500 call threshold, so "defer low value" never fires. The rule is there for real data.

### D14. Model choice by measurement: Cerebras qwen-3.8-27b primary *(9 Dec, evidence-based)*
- **Probe** (one Hindi order sentence with a tool, per model): gemini-3.8-flash 503 overloaded; gemma-4-31b 22 s; gemini-2.5-flash-lite retired (404). Viable: gemini-3.5/3.1-flash-lite, Cerebras/Groq gpt-oss-120b and qwen-3.8-27b.
- **Same scripted call** (Hindi → English switch, out-of-stock, boxes, change of quantity) on each primary:
  - *Gemini 3.5 Flash-Lite:* good Hindi, but **2–10 s per turn with spikes up to 14 s**, and it ignored the language switch until the instruction was moved to the end of the prompt.
  - *Cerebras gpt-oss-120b:* **leaked its reasoning and tool syntax into speech, and announced "order placed" without placing it.** Dropped.
  - *Cerebras qwen-3.8-27b:* **0.6–1.5 s per turn**, clean English after the switch, kept the requested substitute quantity, and triggered the unusual-quantity guard correctly.
  - *Groq:* fastest single request (0.3–0.5 s), but the free tier's ~8K tokens/minute is exhausted after 2 turns. Last resort only.
- **Order:** cerebras → gemini → groq. Pinned model versions, never `-latest`.
- **Correction (measured from API headers, 9 Dec):** Cerebras free limits are **216M tokens/day, 150K tokens/min, 450 requests/min**; the ~1M/day blog figure was wrong. Quota is not a constraint, so the scenario suite runs the **real demo configuration** (agent on Cerebras); Gemini plays the retailer. Groq confirmed at 8K tokens/min, which explains its rate limits. The occasional Cerebras 429s are therefore capacity errors, not quota; failover covers them.
- **Lesson worth telling:** a model listed in the API is not a model you can use; measure on your own task.

### D15. Code guards against LLM failure modes, each one *observed* in testing
| Observed failure | Guard (code, not prompt) |
|---|---|
| Model called `confirm_identity(true)` on the opening "Hello?" | Rejected until the retailer has answered (`NOT_YET_ASKED`) |
| Model said "order placed" with no `confirm_order` (gpt-oss) | Regex detects the claim when the order isn't confirmed → one corrective retry → otherwise not spoken |
| Tool JSON leaked into spoken text | `speakable()` strips JSON and markdown before TTS |
| Call ended without `end_call` | `hangup()` always saves the record; outcome inferred from code state |
| Model reported "cross-sell accepted" for an unprompted item | Cross-sell result computed by code (pitched = product name + pack size spoken) |
| Groq 400 on the model's invalid tool call | Treated as a model error → failover (the one exception to "no failover on 4xx") |
| Gemini hung for 30 s | Per-request timeout 10 s; latency measured wall-clock, including failed attempts |
- **Why code and not a better prompt:** prompts reduce failure rates; code makes the dangerous ones impossible. Both are used.

### D16. Reply language decided by code each turn
- Retailer language detected per turn: script ranges, plus common-word markers for romanised Hindi and Telugu. Passed as an explicit note on the latest message, not stored in history.
- **Why:** In testing, "reply in the retailer's language" inside the system prompt was ignored after a switch. The same detected code will drive the STT/TTS language.
- **Known weakness:** Marker words are a heuristic. A short English reply like "ok" keeps English, and a misfire costs one turn in the wrong language, which the retailer can correct.

### D17. Fixes from the candidate's Telugu test (9 Dec, 23:30)
| Observed | Root cause | Fix | Verified |
|---|---|---|---|
| Telugu → English on "50 ml, 20 pieces" | Any Latin text without marker words counted as English | **Sticky language:** switch only on explicit request, another script, marker words, or a clear English sentence (≥ 4 words, ≥ 60% common English) | Same line stays Telugu; 10 regression cases |
| Hindi words in a Telugu call ("పిచల్లీ బార్") | Hindi examples in the shared prompt | Rules in neutral English; phrase examples only for the current reply language | Agent now says "గతసారి మీరు 12 తీసుకున్నారు…" |
| **Order confirmed without a spoken read-back**, so the retailer didn't notice Livon 40 or Hair Gel | Read-back was a prompt rule only | **Code guard:** the spoken text must contain every line's brand and quantity, else code appends the exact list; `confirm_order` refused unless that version was spoken AND the retailer replied after it | 3 new tests; full read-back spoken in the rerun |
| "2 box" → "how many per box?" → 2×20 = 40 | Agent asked for the conversion, then multiplied | Ask for the total pieces only; never ask the box size or multiply | Rerun captured 20 |
| ~10K tokens/request, rate limits, 6–13 s turns | Old tool calls and results resent every turn | Drop earlier-turn tool traffic (state is in the system prompt); compact results | ~3K/request, 0.5–2.8 s, no failovers |

### D7 (revised). Scenario suite uses an LLM-simulated retailer with a tight goal
- **Evidence:** A fixed script derailed the first time the agent asked a reasonable clarifying question; every later line answered the wrong question.
- **Decision:** Each scenario gives a simulated retailer (Gemini, to save Cerebras quota) a persona, a goal and must-say phrases (e.g. exactly "2 boxes"). Grading stays deterministic, on the call record.
- **Trade-off:** Runs aren't identical, so key scenarios must pass 3/3. The simulator can also err; failures are read before fixing the agent.

### D18. Web console: one HTTP request per turn, voice proxied through the server
- **Decision:** FastAPI backend (`server.py`) plus a single static page (`web/`), with no build step. The browser records the utterance, and the server forwards it to Sarvam STT (auto language detection). The agent's reply goes back to Sarvam TTS. The browser's own speech is the fallback, and text input always works.
- **Why:** The API keys never reach the browser. Auto language detection is required for mid-call switches, and the browser recognizer is locked to one language. Request/response per turn is enough for one demo call at a time.
- **Rejected:** WebSockets with streaming audio, which would mean lower latency but far more moving parts for a 2-day build. Telephony (Twilio/Exotel) is in the roadmap, not the prototype.
- **End of utterance:** A simple energy check, where about 1.2 s of silence after speech stops the recording; 25 s is the hard cap, under Sarvam's 30 s REST limit. Clicking the mic also stops it. The retailer can talk over the agent: starting the mic stops the agent's audio.
- **Known weakness:** No streaming, so a turn costs STT + LLM + TTS latency in sequence, about 3–5 s. The silence threshold is fixed and will misfire in a noisy shop. A production version would use streaming STT with server-side voice activity detection.

### D14 (update, 10 Dec 00:40). Agent-model bake-off: qwen on Cerebras stays primary
Same 9 scenarios (CS01, 03, 04, 05, 07, 13, 17, T1, H2), one run each, with a simulated retailer from a different model family:

| Agent model | Passed | Median turn | What failed |
|---|---|---|---|
| qwen-3.8-27b (Cerebras) | 4/9 | 1.4 s | Tool use: recited orders without `set_item`; one real safety bug (CS17, see D19) |
| gemini-3.5-flash-lite | 0/9 | 5.9 s | Timeouts (10 s), HTTP 503 and rate limits on every scenario |
| gemini-3.1-flash-lite | 2/9 | 3.5 s | Same infrastructure failures in 7/9 |

- **Decision:** Keep Cerebras qwen as the primary agent model, with Gemini then Groq as failover. Fix qwen's weaknesses with code guards (D19), not by switching model.
- **Why:** On free tiers, availability decides a live demo. Gemini's language quality cannot be judged when most calls die on its availability. Qwen failed on *behaviour*, which code can constrain. Gemini failed on *infrastructure*, which we cannot fix.
- **Known weakness:** Qwen's Hindi spelling is sometimes off (e.g. "कनफरम"). Its fluency in Indic languages is weaker than Gemini's. A paid tier, or Sarvam's own LLM, is the production answer (roadmap).

### D19. A "yes" only counts for a read-back given in the agent's last turn
- **Observed (CS17, qwen):** The agent read back "Saffola Gold × 5", and the retailer said "make it 3". The agent *said* "3 pieces, ₹2,264" without calling `set_item`. The retailer said yes, and **5 was confirmed**. D15's guard only checked that the current version had been read back at some point, and it had, one turn earlier.
- **Fix 1 (code):** Any agent turn that does not speak a read-back invalidates the previous one. `confirm_order` then fails with READ_BACK_NOT_HEARD, and the model must read back again. The retailer's yes always refers to what they just heard, read from code.
- **Fix 2 (code):** If the agent asks for confirmation ("confirm / कन्फर्म / పక్కా ... ?") with no code-checked read-back in the same turn, the model gets one corrective retry. The retry shows it the order *as the system holds it* and tells it to call `set_item`/`read_back_order`. This catches the T1/H2/CS04 pattern of reciting an order that was never entered.
- **Fix 3 (code):** The confirmation evidence stored with the order is the retailer's last utterance from the transcript, not words the model supplies. Observed: the model omitted the argument, and the order was lost.
- **Cost:** If the retailer asks something between the read-back and the yes, the agent must read back once more. That is one extra sentence, the right trade for an order that gets dispatched.
- **Also:** Eval and unit-test calls now write their records to their own folders, so the sales-ops dashboard only shows real console calls.

### D20. Code decides the two plain "yes" moments; the model handles anything ambiguous
- **Observed:** In the candidate's Telugu test, qwen marked "avnu andi" (yes) as *unclear* twice. In suite run fix1 (CS04, CS05), the retailer said "Haan ji, pakka kar do" to a correct read-back, and the model *said* "confirmed" without calling `confirm_order`. A won order was lost, and the retailer was told it was placed.
- **Decision:** Code decides the two plain-yes moments.
  - **Identity:** a pure yes ("avunu andi", "haan ji", "yes speaking") confirms identity.
  - **Order:** a clear yes confirms the order, but only when three things hold: the retailer heard the code-built read-back of the current version in the agent's *last* turn, and that turn's last sentence was the confirmation question, and the reply has no negation, number or change word.
  - Everything else ("nahi, 15 kar do", "haan but add oats", "okay" to a cross-sell question) goes to the model as before.
- **Why:** These are the two decisions with real consequences, an identity disclosure and a dispatched order. A word-list check is deterministic, testable and explainable. It costs nothing when the model does call the tool, and it saves the order when it doesn't.
- **Rejected:** A better prompt (tried; qwen still skipped the call), and switching models (D14: the alternatives are unavailable on free tiers).
- **Known weakness:** The word lists cover Hindi, English and Telugu, and Hinglish/Tenglish romanisation. Other languages fall back to the model alone. The detector is deliberately conservative: a false "not plain yes" only costs one model turn, while a false "yes" would book an order.

### D21. More guards from the same runs
| Observed | Guard |
|---|---|
| "ఆరడర్ కనెక్ట్ చేశాను" (misspelt "order confirmed") passed the claim check | Order-word variants and observed garbled verbs; a second regex catches claims without the word "order" ("…is confirmed", "कन्फर्म हो गयै") |
| After confirmation, "eesariki odhu" → agent "cancelled" the order and ended `no_order`, while the order stayed confirmed | Claims of cancelling a confirmed order are corrected; code escalates to a human. `end_call` cannot record anything but `order_placed` once confirmed |
| "Your number has been removed" with no `set_do_not_call` (CS16) | Do-not-call promises are checked against the recorded state, with a forced correction |
| A correction retry with `tool_choice=auto` repeated the same text | Retries use `tool_choice=required`. If the model still ignores it, **code reads the real order back** and asks the question itself |
| Items agreed over 6 turns, `set_item` never called | The system's current order is shown on every turn, at the end of the context |
| "english lo matladandi", then romanised Telugu flipped it back | An explicit language request locks the language until the next explicit request |
| Competitor scheme mentioned, not logged (CS19) | A competitor or scheme word in the retailer's line adds a note to log it as market insight |
| Wrong-person call ended without `end_call` → "dropped" | `hangup()` infers `wrong_person` / `no_order` from code state |

### D22. Quantity replies force a tool call; shelf stock is a first-class input; "that's all" forces the read-back
- **Observed (candidate's voice test, 01:40):** The agent asked how much Saffola Gold was on the shelf. The retailer answered "5 unnay inko 10 kavali" (5 left, need 10 more). The agent said "సరే అండీ" and moved to the next item, and nothing was entered. In a replay, "inka emi vaddu" (nothing more) was ignored and the agent kept offering items.
- **Decision:**
  1. If the retailer's reply contains a real quantity, the first model round of that turn is `tool_choice=required`. This includes a plain yes to a quantity the agent proposed. Pack sizes ("5 litre"), prices ("Rs 1,680") and times ("5 pm") are removed before the check.
  2. A new tool, `record_shelf_stock`, gives the model a correct action when the number is what the retailer *has* rather than wants. Code recomputes the suggestion with the same order-up-to policy, using the **actual** shelf count instead of our estimate (last quantity − daily rate × days since).
  3. A "that's all" phrase ("bas", "itna hi", "inka emi vaddu", "అంతే", "that's all"), with lines in the order, forces `read_back_order`.
- **Why forced and not prompted:** The live order was already shown every turn, and the model still answered in words only. The model keeps the judgement (which tool, which quantity). Code only removes the option of not acting.
- **Rejected:** Code parsing the quantity itself. "5 unnay inko 10 kavali" contains both stock and order quantities, and telling them apart is language understanding, the model's job.
- **Verified live (qwen):** record_shelf_stock(5) → set_item(10) → read-back on "inka emi vaddu" → confirmed on "haa confirm". 108 unit tests pass.
- **Cost:** One extra model round on turns with numbers (~1 s).
- **Bonus:** Reported shelf stock is saved with the call, a direct demand-sensing signal for the sales team.

### D23. Refusals are remembered by code; fixes from the first full Telugu VOICE call (10 Dec, 02:10)
**Context:** The first end-to-end voice call (mic → Sarvam STT → agent → Sarvam TTS) worked, and the order was confirmed. The candidate (a native Telugu speaker) reported a pushy experience.

| Observed | Root cause | Fix |
|---|---|---|
| Hair Gel refused ("వద్దండి"), offered again with another number; then a Set Wet trial pitched | Refusals lived only in the model's memory | Code records a refusal against the product the agent's last sentence offered. Every turn lists the refused items ("never offer again"). The cross-sell is dropped if its brand was refused. If the model re-offers anyway: forced correction, then code moves to the read-back |
| Livon asked **again** after "ఒకటి తక్కువ" | "One less" has no digit, so no forced tool call, so the change was only *said* | Number words and change words (ఒకటి, తక్కువ, ek, kam, less, more…) count as quantities (D22 trigger) |
| "ఒకటి తక్కువ" → `set_item(1, mode=add)`: 9 became 10 | Model misread the direction | `set_item` refuses `add` when the retailer's words say *less* (DIRECTION_MISMATCH) |
| "ఆరడర్ కనెరమ్", "మొతం" heard in the voice | qwen's Telugu spelling | A short list of *observed* misspellings (Telugu, Hindi) corrected before TTS |
| Some turns at 3–7 s | Model used argument names the tools don't have (`item`, `product`, `unit`), and each error cost a round | Known aliases are mapped; unknown arguments are dropped |
| Code read-back said "Order: … Total …" in English mid-Telugu | Fixed English labels | Labels localised (మీ ఆర్డర్ / మొత్తం, आपका ऑर्डर / कुल) |

- **Not a refusal:** "స్టాక్ లేదు" (no stock) means they *need* it, so "ledu/లేదు" is deliberately not a refusal word. This has a test.
- **Known weakness:** The refused item is identified from the agent's last sentence. If that sentence names two products, nothing is recorded, and the model's own judgement remains.

### D24. Relative quantity changes are computed by code; read-back fix
- **Observed (candidate's voice call, twice):** "ఈసారి 9 పంపమంటారా?" → "1 తక్కువ పంపండి" (one less), and the model set **1**. Same for a trial of 3, which became 1.
- **Decision:** If the agent's last question proposed a number for one product, and the reply is "N less" or "N more" (digits or number words), code sets proposal ± N and tells the model to state it. The product is the one most recently named in the agent's last two turns, because the proposal often omits the name. If code cannot resolve it (no proposal), the model handles it, but `set_item` rejects a "set" equal to the delta and returns the computed number.
- **Why code:** It's arithmetic on facts code already has, and the model failed it twice in a row.
- **Not covered on purpose:** "inko 10 kavali" after "how many on the shelf?" means *order 10*, not 10 more, so with no proposal code does not act.
- **Read-back bug found in the same replay (mine):** A second read-back of an *unchanged* order was not counted as spoken, so D19 invalidated the earlier one and "కన్ఫర్మ్ చేయండి" could never confirm. Fix: if `read_back_order` was called this turn, the lines are spoken this turn. The code-built lines now go **before** the confirmation question, so the retailer's yes answers the question right after the order they heard.

### D25. No LLM available: code says something true, the call never crashes
- **Observed (10 Dec 02:50–02:55):** Cerebras began returning HTTP 402 ("Payment required") for every request, and Gemini and Groq were rate-limited at the same moment. The call crashed with "All LLM providers failed" right after code had confirmed the order.
- **Decision:**
  1. HTTP 401/402/403 is an account problem on that provider: fail over and bench it for an hour (previously these were raised).
  2. If every provider fails, code speaks a fixed line in the retailer's language. If the order is confirmed: "thank you, your order is confirmed" (true, code confirmed it). Otherwise: apologise, book a callback (logged), and say we will call back.
- **Why:** On free tiers, an outage during the demo is likely, not hypothetical. The order is already safe in code, and the line must not go dead or say something false.
- **Provider order** is now Gemini → Groq → Cerebras while Cerebras returns 402. **Known weakness:** Free-tier capacity is the largest demo risk. Groq's 8K tokens/min is below our 4–15K-token requests, so Groq is a backup for short turns only.

### D26. A quantity nobody said never enters the order
- **Observed (final suite, 10 Dec evening):**
  - CS11: "Parachute 500 ml last time se thoda zyada bhej dena" (a bit more than last time). The model wrote 7, then asked "is 7 okay?".
  - CS18: a garbled "Parachute 500 ml ke ... [noise] ... piece bhej do". The model wrote 12 from the brief.
  - CS18 rerun, after the first version of this fix: the agent had proposed 7, the garbled reply lost the number, and 7 was written.
  - The retailers corrected all three later, but a guessed number sat in the order meanwhile. Only the read-back stood between it and a wrong delivery.
- **Decision:** `set_item` refuses (QUANTITY_NOT_HEARD) unless the number is grounded in one of these:
  1. The retailer's last two turns contain it in digits, or contain any number in words. Code cannot check words digit-for-digit, so it trusts them.
  2. The agent's last turn proposed that number for that product and the retailer agreed (haan / ok / sare / pampandi …), without naming a unit whose number was lost ("… piece bhej do").
  3. The line already has that quantity.

  Relative changes computed by code (D24) skip this check.
- **Why code:** The prompt already said "never guess"; the model guessed anyway, three times in one evening. Checking that a number was said is a cheap, exact check on the transcript.
- **Rejected:** Asking another model "did the retailer say this number?" is slower, and it is a second model guessing.
- **Known weakness:** A number in words the list doesn't know (e.g. "chhiyasi") is refused, so the agent asks again; that costs one turn, not a wrong order. Any number word unlocks any quantity, so "ek minute, das bhej do" is not verified digit-for-digit.
- **Bug found by the new test:** `_offered_sku` resolved "Saffola Oats 1 kg" to the 500 g pack, because same-name products tied. Now the longest match at a position wins.

### D27. The planned cross-sell is offered once before the first read-back
- **Observed (final suite CS14):** The retailer took one item and declined two reorders, and the model went straight to the read-back. The planned cross-sell (Livon Serum 50 ml) was never offered, although the brief named it.
- **Decision:** The first `read_back_order` is refused once (CROSS_SELL_FIRST) with the product, the trial quantity and the talking point, when all of these hold:
  - the order has items;
  - a cross-sell is planned and not already in the order;
  - the retailer hasn't refused that brand (D23);
  - the product hasn't been named yet;
  - the retailer did not just say "that's all".

  It fires once per call, so it can never loop, and the code's own fallback read-back is never refused.
- **Why:** The cross-sell is a business goal from the brief, and one sentence is not pushy. Without this, whether it happens depends on the model's mood.
- **Rejected:** Pitching from code with a fixed sentence. The model words it better in context, and the code only decides *whether* the pitch has happened.
- **Known weakness:** "That's all" skips the pitch entirely. I chose respecting the retailer's close over one more pitch.

### D28. A size answer keeps the product line the agent asked about; two outage-path fixes
- **Observed (final-suite CS12 rerun):** The agent asked "Parachute Coconut Oil: 200 ml or 100 ml?" and the retailer said "200 ml wali". The model wrote **Parachute Advansed Jasmine** 200 ml, which nobody had named. Coconut Oil 200 ml (P002) exists.
- **Decision:** `set_item` refuses (CHECK_VARIANT) when all of these hold:
  - the agent's last turns were about one product line, and the model picks a different line of the same brand;
  - the asked-about line exists in that size;
  - the retailer's last two turns contain no word that only the chosen line has ("jasmine", "advansed", "masala").

  The refusal names the matching SKU.
- **Known weakness:** A variant named in native script ("जैस्मिन") is refused once, so the agent asks. That costs one question, not a wrong product.
- **Outage fix 1:** If the model fetched a read-back and then every provider failed, the retailer heard "technical problem, I'll call you back. Your order: … Shall I confirm?". That contradicts itself, and it booked a needless callback. Now code speaks only the read-back and the question, so the call can still finish.
- **Outage fix 2:** After code had confirmed the order, a later read-back appended "Shall I confirm?" to the thank-you. Code now never appends a read-back once the order is confirmed.

### D29. Fixes from the last full run (10 Dec, 20:40–21:05)
- **My own D24 code mis-read a sentence (CS08).** "Humein 10 pieces chahiye, aur 5% extra discount" was taken as "10 MORE" (7 + 10 = 17), because `relative_change` took any number anywhere in the sentence. The model corrected it on the next turn, but the arithmetic was code's. Now:
  - the number must stand within two words of the more/less word ("1 takkuva", "two more", "teen piece kam");
  - percentages are never quantities.
- **Demand lost when the order came with the identity answer (CS03).** "Haan ji, Om General Store. Humein 8 Aloe Vera 200 ml chahiye": the identity was confirmed in round 0, the forced-tool rule (D22) only looked at round 0, and the model only *talked* about the stock-out. So the unmet demand for the out-of-stock item was never recorded. The rule now applies at the first round that has the full tool set.
- **One outage callback per call (CS04):** Four outage turns had booked four callbacks.
- Each fix has a regression test, using the sentence as it occurred.

### D25 update (10 Dec evening)
- Cerebras's free tier has ended (402 on every call). Mistral returns 402 `billing_no_api_budget_configured`, because its free plan now needs pay-as-you-go enabled before the API works. Both are out, since I spend nothing.
- Gemini's free tier allows **500 requests per day per project per model**. The final suite plus my test calls used all of it by 19:50, and Groq alone can't carry a call (8K tokens/min). The order is now Gemini → a second Gemini project (`GEMINI2_*`, its own quota) → Groq. Provider names starting with "gemini" get the same handling (thought signatures kept).
- **Overload retry (20:40):** Gemini returned 503 "high demand" twice in a row and the call fell to the outage line. Every Gemini key uses the same model, so failing over between them doesn't help. When every provider fails *transiently* (rate limit, 5xx, timeout), the client now waits 3 s, then 6 s, and retries. Account errors (401/402/403) and oversized requests are not retried.
- **Eval simulator:** The simulated retailer runs on three Groq models (gpt-oss-120b, gpt-oss-20b, Qwen), each with its own free quota. One model alone hit Groq's 8K-tokens/min limit and stopped every scenario at 20:30. The eval can name providers outside the live failover chain.
- **Lesson for production:** Free-tier quotas are not a capacity plan. The pilot needs a paid tier with a committed quota (see ARCHITECTURE).
