# Test Plan

## Approach: test each layer as soon as it's built, and keep re-running the earlier layers

```
            ▲ fewer, slower, human
  L5  Demo rehearsal      (you, live, surprise scenarios, timed)
  L4  Exploratory voice   (you, as a real shopkeeper: Hindi, English, Telugu)
  L3  Scenario suite      (25 scripted calls, auto-graded on outcomes, real LLM)
  L2  Agent guard tests   (code guards, fake LLM, no network)   ← 13 tests
  L1  Engine unit tests   (business rules, no LLM)              ← 26 tests
            ▼ many, fast, automatic
```

**Rules**
1. **L1 and L2 run after every code change** (`pytest`, about 3 s, free). Never commit with a red test.
2. **L3 runs after any change to the prompt, tools or agent loop.** The prompt is code: a fix for one scenario can silently break another. This is the main regression net.
3. **Every bug found in L3–L5 gets a test in the lowest layer that can catch it.** Example: "identity confirmed on Hello" became an L2 test. A bug should only ever be found once.
4. **Grade outcomes, not wording.** L3 checks the structured record: order lines, flags, callbacks, DNC. Wording varies between runs; the order must not.
5. **LLMs are non-deterministic,** so a scenario passes only if it passes **3 runs out of 3** (key scenarios) or 2 of 2 (others). A single pass can be luck.

## L3: Scenario suite (to build)
- 19 data scenarios (CS01–CS19) plus 6 surprise scenarios, each defined as:
  `retailer_id`, scripted retailer lines, **pass checks on the call record**.
- Example (CS04, quantity changed): final order has the SKU at **15**; `order_version` > first read-back version; status confirmed.
- Example (CS03, out of stock): no out-of-stock SKU in the order lines; `unfulfilled_demand` contains it.
- Runs on **Gemini** (to save the Cerebras quota) and prints a scorecard: pass/fail, time per turn, tokens, provider failovers.
- Weakness: scripted lines can't react to what the agent says. That's what L4 covers.

## L4: Exploratory testing (you, about 45 min in total)
Run calls as a real shopkeeper would, **trying to break it**:
- Telugu end to end (only you can judge naturalness: rate 1–5 and note awkward lines)
- Hindi → English → Hindi mid-order
- Interrupt, change your mind twice, give a vague quantity, ask a price question, ask for a discount, complain
- Voice-specific: background noise, fast speech, numbers ("pandrah" vs "pachaas", 15 vs 50)

Log each issue in `docs/TEST_LOG.md`: what you said, what happened, what you expected, severity.

## L5: Demo rehearsal
- Draw 3 surprise scenarios at random, run them live by voice, time the whole demo.
- Repeat until it passes 3 times in a row. Record the best run as the **backup video**.

## Exit criteria (when we stop adding features)
- L1/L2 all green; L3 ≥ 23/25 with failures understood and documented; the 6 surprise scenarios 3/3 each.
- Telugu rated ≥ 4/5 by you; median voice turn latency < 3 s.
