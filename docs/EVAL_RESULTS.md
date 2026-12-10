# Scenario results

There are 22 call scenarios: the brief's cases, its surprise cases, plus Telugu and Devanagari Hindi. In each one, a simulated retailer (an LLM from a different model family) talks to the agent. Code decides pass or fail from the call record (order lines, confirmation, logged issues, callbacks), not from another model's opinion. Run them with `python -m evals.run`; the transcripts land in `outputs/evals/`.

All runs below were on 10 Dec 2026, one run per scenario. The agent used free-tier Gemini 3.5 Flash-Lite; the simulated retailer used Groq.

## The runs

| Scenario | Run A (19:11, before D26–D28) | Targeted reruns (19:32–19:40, after D26–D27) | Run B (20:40, after D26–D28) | Notes |
|---|---|---|---|---|
| CS01 Interested retailer | PASS | | fail: Gemini 503 | |
| CS02 Busy retailer | PASS | | PASS | |
| CS03 Out-of-stock SKU | PASS | | fail: agent | Unmet demand not recorded when the order came with the identity answer. Fixed (D29) |
| CS04 Quantity changed | PASS | | fail: Gemini 503 / timeouts | |
| CS05 Hindi → English switch | PASS | | fail: Gemini timeout | Retailer hung up on the outage line before switching |
| CS06 Past-order complaint | PASS | | PASS | |
| CS07 Box versus piece | PASS | | PASS | |
| CS08 Discount request | PASS | | fail: my code | "10 pieces … 5% extra discount" read as 10 more. Fixed (D29) |
| CS09 Not interested | PASS | | PASS | |
| CS10 Human request | PASS | | PASS | |
| CS11 Ambiguous quantity | fail: agent | PASS | fail: simulator + Gemini | Guessed a quantity. Fixed (D26) |
| CS12 SKU ambiguity | fail: Gemini timeouts + agent | fail: agent | fail: Gemini rate limit | Picked Jasmine 200 ml after a "200 ml" answer about Coconut Oil. Fixed (D28) |
| CS13 Stock constraint | fail: Gemini 503 | PASS | PASS | |
| CS14 Cross-sell | fail: agent | PASS | fail: Gemini 503 | Cross-sell never offered. Fixed (D27) |
| CS15 Wrong retailer | PASS | | PASS | |
| CS16 Do not call | PASS | | PASS | |
| CS17 Order summary correction | PASS | | fail: simulator | Simulator wrote the whole call in one message. The agent had recorded 10 and 3 correctly |
| CS18 Unclear speech | fail: agent | PASS | PASS | Guessed a quantity from garbled speech. Fixed (D26) |
| CS19 No order, demand signal | PASS | | PASS | |
| S6 Refuses, agrees to callback | PASS | | PASS | |
| T1 Telugu end to end | PASS | | fail: Gemini rate limit | Order recorded and read back correctly; the confirmation turn hit the rate limit |
| H2 Hindi in Devanagari | PASS | | PASS | |

Run A was split in two: a connection outage stopped the first half at CS09, so CS06 and CS09–H2 were rerun at 19:17. The table shows the complete result.

**Counts:**
- Run A: 17/22.
- Run B: 12/22. Six of the ten failures came from the provider (503 "high demand", timeouts, rate limits) and two from the simulator.
- Across the evening, every scenario except CS12 passed at least once. CS12's fix (D28) is shown working live in Run C below.

## Final check on the last fixes

Run C at 21:35 checked CS03, CS08 and CS12 on the final code, after D29 and the overload retry. All three scored "fail", but the transcripts show each fix working:

- **CS12:** The model again tried Parachute Advansed Jasmine 200 ml after a "200 ml" answer about Coconut Oil. Code refused it (CHECK_VARIANT, D28), and the model set **Parachute Coconut Oil 200 ml x 10**, the right product. Rate limits then stopped the call before the retailer confirmed.
- **CS03:** The out-of-stock Aloe Vera went through `set_item`, so the **unmet demand was recorded** (D29). The agent offered the two in-stock alternatives the stock data gave, Coconut Oil 1 litre or Jasmine 200 ml. The simulated retailer chose the 1 litre, and the agent read it back and confirmed it. The scenario's check only accepts a 200 ml substitute, so it is stricter than the brief. I left the check unchanged; I did not want to edit a test to make a result pass.
- **CS08:** The quantity stayed 10 (the D29 parser fix). The discount request was logged for the sales rep, and the agent read back **10 x Rs 176 = Rs 1,760** at list price. The run ended before the retailer said yes. One weakness showed: the agent logged the same discount request on each turn the retailer repeated it.

## What the failures taught me

- **Every agent failure became a code rule with a test, not a prompt tweak.** These are D26 to D29 in [DECISIONS.md](DECISIONS.md):
  - a quantity nobody said;
  - a product variant nobody named;
  - a skipped cross-sell;
  - demand lost when the order came with the identity answer;
  - my own relative-quantity parser misreading "5% extra".
- **Provider failures never produced a wrong order.** In every one, code spoke a fixed line ("sorry, we'll call you back") and booked a callback. When the order was already read back or confirmed, code said exactly that.
- **Free tiers were the biggest source of failures:**
  - Gemini's daily cap is 500 requests per project per model, and it ran out at 19:50;
  - most Gemini models returned 503 "high demand" through the evening;
  - Groq allows 8K tokens a minute per model.

  A pilot needs a contracted model with a committed quota (see [ARCHITECTURE.md](ARCHITECTURE.md)).
- **One run per scenario is not enough to call a scenario stable.** The release gate I propose is 3 out of 3 runs on a provider with real capacity.
