"""Agent guards that must hold whatever the LLM does. No network: a fake LLM is injected."""
import pytest

from marico_agent.agent import Call, TurnLog, detect_language, speakable
from marico_agent.data import load
from marico_agent.llm import LLMReply


class FakeLLM:
    """Returns pre-scripted assistant messages, so guard logic is tested deterministically."""
    def __init__(self, replies):
        self.replies = list(replies)

    def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
        msg = self.replies.pop(0) if self.replies else {"role": "assistant", "content": "ok"}
        return LLMReply(msg, "fake", "fake", 0.0, 0, 0, [])


@pytest.fixture(scope="module")
def store():
    return load()


def test_dnc_retailer_cannot_be_called(store):
    with pytest.raises(PermissionError):
        Call(store, "R001", llm=FakeLLM([]))


def test_identity_cannot_be_confirmed_before_retailer_answers(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    c.transcript.append(TurnLog("retailer", "Hello?"))
    assert c.tool_confirm_identity(True)["code"] == "NOT_YET_ASKED"
    c.transcript.append(TurnLog("retailer", "haan ji"))
    assert c.tool_confirm_identity(True)["ok"]


def test_cs15_history_not_in_prompt_before_identity(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    assert "DUE ITEMS" not in c.system_prompt()
    c.identity_verified = True
    assert "DUE ITEMS" in c.system_prompt()


def test_order_tools_refuse_before_identity(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    assert c.tool_set_item(quantity=5, unit="piece", sku="P001")["code"] == "IDENTITY_NOT_CONFIRMED"


def test_boxes_via_tool_ask_for_pieces(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    c.identity_verified = True
    r = c.tool_set_item(quantity=10, unit="boxes", product_query="parachute coconut oil 500 ml")
    assert r["code"] == "UNIT_NEEDS_CLARIFICATION" and not c.order.lines


def test_false_order_placed_claim_is_never_spoken(store):
    lie = {"role": "assistant", "content": "Aapka order place ho gaya hai, dhanyavaad!"}
    c = Call(store, "R003", llm=FakeLLM([lie, lie]))     # lies, and lies again on the corrective retry
    c.identity_verified = True
    turn = c.respond("haan confirm")
    assert "ho gaya" not in turn.text


def test_hangup_infers_outcome_from_code_state(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    c.identity_verified = True
    c.tool_set_item(quantity=2, unit="piece", sku="P001")      # draft, never confirmed
    rec = c.hangup()
    assert rec["outcome"]["outcome"] == "dropped" and rec["order"]["status"] == "draft"


@pytest.mark.parametrize("text,expected", [
    ("Actually let's talk in English. Saffola oats are finished.", "en-IN"),
    ("Haan ji, 500 ml ke 15 bhej do", "hi-IN"),
    ("नमस्ते जी, स्टॉक कम है", "hi-IN"),
    ("Sare andi, 10 pampandi", "te-IN"),
    ("నమస్కారం గారు", "te-IN"),
])
def test_language_detection(text, expected):
    assert detect_language(text, "Hindi") == expected


def test_speakable_strips_leaked_tool_json():
    assert speakable('Done ji!{"outcome":"order_placed"}\n- **bye**') == "Done ji! bye"


# ---- regressions from the candidate's Telugu test (9 Dec) ------------------------
from marico_agent.agent import next_retailer_language


@pytest.mark.parametrize("text,current,expected", [
    ("50 ml, 20 pieces.", "te-IN", "te-IN"),                       # neutral: must NOT switch (bug)
    ("yes do it", "te-IN", "te-IN"),
    ("no not now", "te-IN", "te-IN"),
    ("livon rate entha?", "te-IN", "te-IN"),                       # bug: went English
    ("haa cheyandi", "en-IN", "te-IN"),
    ("Actually English lo matladandi. Can you give some discount?", "te-IN", "en-IN"),   # explicit request
    ("Okay send 6 of the 1 kg. Also I need Livon serum 100 ml, 5 pieces.", "hi-IN", "en-IN"),
    ("Can you give some discount?", "hi-IN", "en-IN"),
    ("Haan ji, 500 ml ke 15 bhej dijiye", "en-IN", "hi-IN"),
    ("Hindi mein baat karo", "en-IN", "hi-IN"),
])
def test_language_is_sticky_and_switches_only_on_evidence(text, current, expected):
    assert next_retailer_language(text, current, "Telugu" if current == "te-IN" else "Hindi") == expected


def _call_with_order(store, replies):
    c = Call(store, "R013", llm=FakeLLM(replies))
    c.identity_verified = True
    c.transcript += [TurnLog("retailer", "Hello?"), TurnLog("retailer", "avunu andi, Saffola Gold 12, Set Wet 8 pampandi")]
    c.tool_set_item(quantity=12, unit="piece", sku="P007")
    c.tool_set_item(quantity=8, unit="piece", sku="P014")
    c._cross_sell_nudged = True     # read-back mechanics only; the D27 cross-sell nudge has its own tests
    return c


def test_read_back_is_spoken_even_if_model_skips_lines(store):
    rb_call = {"role": "assistant", "content": "", "tool_calls": [
        {"id": "t1", "type": "function", "function": {"name": "read_back_order", "arguments": "{}"}}]}
    lazy = {"role": "assistant", "content": "Shall I place the order?"}      # the observed bug
    c = _call_with_order(store, [rb_call, lazy])
    turn = c.respond("no not now")
    assert "Saffola Gold 5 litre x 12" in turn.text and "Set Wet Hair Gel 250 g x 8" in turn.text


def test_confirm_refused_until_retailer_heard_read_back(store):
    c = _call_with_order(store, [])
    v = c.tool_read_back_order()["version"]
    assert c.tool_confirm_order("yes")["code"] == "READ_BACK_NOT_HEARD"   # not spoken yet
    c._ensure_read_back_spoken("Saffola Gold 5 litre 12, Set Wet 8, total Rs 10,640. Confirm?")
    c.transcript.append(TurnLog("agent", "..."))
    assert c.tool_confirm_order("yes")["code"] == "READ_BACK_NOT_HEARD"   # retailer hasn't replied
    c.transcript.append(TurnLog("retailer", "yes confirm"))
    assert c.tool_confirm_order("yes confirm")["ok"]


def test_change_after_spoken_read_back_needs_new_read_back(store):
    c = _call_with_order(store, [])
    v = c.tool_read_back_order()["version"]
    c._ensure_read_back_spoken("Saffola Gold 12, Set Wet 8")
    c.transcript += [TurnLog("agent", "..."), TurnLog("retailer", "make set wet 5")]
    c.tool_set_item(quantity=5, unit="piece", sku="P014")
    assert not c.tool_confirm_order("yes")["ok"]


# ---- regressions from the first scenario-suite run (10 Dec, 00:00) -----------------
def test_opening_turn_offers_no_tools(store):
    seen = {}

    class Spy(FakeLLM):
        def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
            seen.setdefault("calls", []).append((tools and [x["function"]["name"] for x in tools], tool_choice))
            seen["tools"] = tools
            return super().chat(messages, tools, temperature)
    c = Call(store, "R003", llm=Spy([{"role": "assistant", "content": "Namaste ji"}]))
    c.start()
    assert seen["tools"] is None


def test_end_call_refused_before_retailer_answers(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    c.transcript.append(TurnLog("retailer", "Hello?"))
    assert c.tool_end_call("wrong_person")["code"] == "TOO_EARLY" and not c.ended


def test_duplicate_tool_call_in_same_turn_not_repeated(store):
    rb = lambda i: {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"t{i}", "type": "function", "function": {"name": "read_back_order", "arguments": "{}"}}]}
    c = _call_with_order(store, [rb(1), rb(2), {"role": "assistant", "content": "Saffola 12, Set Wet 8. Confirm?"}])
    turn = c.respond("bas itna hi")
    codes = [t["result"].get("code") for t in turn.tools]
    assert codes == ["OK", "DUPLICATE_CALL"] or codes[1] == "DUPLICATE_CALL"


def test_speakable_strips_leaked_xml_markup():
    assert speakable("क्या यह Friends Provisions है? </parameter </function </invoke") == "क्या यह Friends Provisions है?"


def test_identity_phase_forces_confirm_identity_only(store):
    seen = {}

    class Spy(FakeLLM):
        def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
            seen.setdefault("calls", []).append(([x["function"]["name"] for x in tools] if tools else None, tool_choice))
            return super().chat(messages, tools, temperature)
    idc = {"role": "assistant", "content": "", "tool_calls": [{"id": "i1", "type": "function", "function": {
        "name": "confirm_identity", "arguments": '{"status": "unclear"}'}}]}
    c = Call(store, "R003", llm=Spy([{"role": "assistant", "content": "Namaste, kya yeh Friends Provisions hai?"},
                                     idc, {"role": "assistant", "content": "Main Ravi, Marico se. Friends Provisions?"}]))
    c.start()
    turn = c.respond("kaun bol raha hai?")
    assert seen["calls"][0] == (None, "auto")                              # greeting: no tools
    assert seen["calls"][1] == (["confirm_identity"], "required")          # identity: forced, alone
    assert seen["calls"][2] == (None, "auto")                              # unclear: just ask again
    assert c.identity_verified is None and "Ravi" in turn.text


# ---- regressions from the model bake-off (10 Dec, 00:30) ---------------------------
def _tc(name, args="{}", i="x"):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": i, "type": "function", "function": {"name": name, "arguments": args}}]}


def test_cs17_stale_read_back_cannot_confirm(store):
    """Observed (qwen, CS17): read-back of 'Saffola x 5' was spoken, the retailer said 'make it 3',
    the model SAID '3 pieces' without set_item, retailer said yes, and 5 was confirmed.
    Confirmation must follow a read-back in the agent's LAST turn, not any earlier one."""
    phantom = {"role": "assistant", "content": "Theek hai, Saffola Gold 3 piece, total Rs 2,264. Confirm kar doon?"}
    c = _call_with_order(store, [_tc("read_back_order", i="a"), {"role": "assistant", "content": "Confirm?"},
                                 phantom, phantom,                          # ignores the correction, too
                                 _tc("confirm_order", '{"retailer_words": "haan"}', i="b"),
                                 {"role": "assistant", "content": "ok"}])
    c.respond("bas itna hi")                       # read-back spoken (code appends exact lines)
    heard = c.respond("Saffola 3 hi kar do")       # phantom change, no set_item
    c.respond("haan kar do")
    # The safety property: the phantom "3" was never spoken; code read back the REAL order instead, and a
    # confirmation (if any) is of exactly what the retailer heard last.
    assert "3 piece" not in heard.text and "Saffola Gold 5 litre x 12" in heard.text
    if c.order.status == "confirmed":
        assert all(f"x {q}" in heard.text for q in c.order.lines.values())


def test_asking_to_confirm_without_read_back_triggers_correction(store):
    """Observed (qwen, T1/H2/CS04): the model recited an order and asked 'confirm?' without
    set_item/read_back_order, so the retailer's yes could never be honoured. Code asks again."""
    phantom = {"role": "assistant", "content": "Aapka order: Saffola Gold 5 litre 12, Set Wet 8. Confirm kar doon?"}
    c = _call_with_order(store, [phantom, _tc("read_back_order"), {"role": "assistant", "content": "Confirm karein?"}])
    turn = c.respond("bas itna hi")
    assert [t["tool"] for t in turn.tools] == ["read_back_order"]
    assert c.read_back_spoken_version == c.order.version


def test_confirm_evidence_comes_from_transcript_not_model(store):
    """confirm_order without retailer_words (observed BAD_ARGUMENTS) uses the retailer's actual words."""
    c = _call_with_order(store, [])
    c.tool_read_back_order()
    c._ensure_read_back_spoken("Saffola Gold 5 litre 12, Set Wet 8, total. Confirm?")
    c.transcript += [TurnLog("agent", "..."), TurnLog("retailer", "haan confirm karo")]
    r = c.tool_confirm_order()
    assert r["ok"] and c.order.confirmation_utterance == "haan confirm karo"


# ---- regressions from the candidate's second Telugu call (10 Dec, 00:50) ----------
from marico_agent.agent import is_plain_yes


@pytest.mark.parametrize("text,expected", [
    ("avnu andi", True), ("avnu", True), ("haan ji", True), ("జీ", False), ("Yes, speaking.", True),
    ("అవును అండి", True), ("हाँ जी", True), ("andi", False), ("ji", False), ("haan ji boliye kya chahiye", False),
    ("ledu andi", False), ("no", False),
])
def test_plain_yes(text, expected):
    assert is_plain_yes(text) is expected


def test_plain_yes_confirms_identity_in_code(store):
    """Observed: qwen marked 'avnu andi' as unclear twice. Code decides a plain yes."""
    c = Call(store, "R013", llm=FakeLLM([{"role": "assistant", "content": "Namaskaram"},
                                         {"role": "assistant", "content": "Saffola Gold 12 pampamantara?"}]))
    c.start()
    turn = c.respond("avnu andi")
    assert c.identity_verified is True and turn.tools[0]["args"]["decided_by"] == "code"


def test_explicit_language_request_locks(store):
    c = _call_with_order(store, [{"role": "assistant", "content": "Sure."}, {"role": "assistant", "content": "Ok."}])
    c.respond("english lo matladandi")
    c.respond("saffola gold ayipoyiindhi andi. konni ekkuva kavali eesari")
    assert c.retailer_language == "en-IN"


def test_misspelled_telugu_claim_is_caught(store):
    c = _call_with_order(store, [])
    assert c._claims_unplaced_order("సరే అండి, ఆరడర్ కనెక్ట్ చేశాను. ధన్యవాదాలు అండి.")


def test_ignored_correction_falls_back_to_code_read_back(store):
    """Model asks to confirm an order it never entered and ignores the forced correction:
    code reads the REAL order back, then asks the question."""
    phantom = {"role": "assistant", "content": "Saffola 16, Livon 12, total Rs 15792, ఆరడర్ కన్ఫర్మ్ చేయమంటారా?"}
    c = _call_with_order(store, [phantom, phantom])
    turn = c.respond("eesariki odhu andi")
    assert "Saffola Gold 5 litre x 12" in turn.text and "15792" not in turn.text
    assert turn.text.index("Saffola Gold 5 litre x 12") < turn.text.index("?")
    assert c.read_back_spoken_version == c.order.version


def test_confirmed_order_cannot_be_cancelled_or_ended_as_no_order(store):
    c = _call_with_order(store, [])
    c.tool_read_back_order()
    c._ensure_read_back_spoken("Saffola Gold 5 litre 12, Set Wet 8. Confirm?")
    c.transcript += [TurnLog("agent", "..."), TurnLog("retailer", "haa confirm")]
    assert c.tool_confirm_order()["ok"]
    lie = {"role": "assistant", "content": "సరే అండి, ఆర్డర్ రద్దు చేశాను."}
    c.llm = FakeLLM([lie, lie])
    turn = c.respond("eesariki odhu andi")
    assert "రద్దు" not in turn.text and any(i["escalate"] for i in c.outcomes["issues"])
    c.tool_end_call("no_order")
    assert c.outcomes["end"]["outcome"] == "order_placed"


# ---- regressions from suite run qwen-fix1 (10 Dec, 01:00) ---------------------------
from marico_agent.agent import is_clear_confirmation


@pytest.mark.parametrize("text,expected", [
    ("Haan ji, pakka kar do. Thank you.", True), ("Yes, confirm that. Thanks! Bye.", True), ("haa confirm", True),
    ("సరే అండి, పంపండి", True), ("हाँ जी, कर दो", True), ("okay", True),
    ("Nahi nahi, 10 nahi, 15 kar do.", False), ("haan, but add oats also", False), ("okay inko 5 extra kuda pampandi", False),
    ("eesariki odhu andi", False), ("ruko, ek minute", False), ("haan 12 kar do", False), ("कितना हुआ?", False),
])
def test_clear_confirmation(text, expected):
    assert is_clear_confirmation(text) is expected


def _heard_read_back(c):
    c.tool_read_back_order()
    text = c._ensure_read_back_spoken("Saffola Gold 5 litre 12, Set Wet 8, total Rs 10,640. Shall I confirm?")
    c.transcript.append(TurnLog("agent", text))


def test_okay_to_a_cross_sell_question_does_not_confirm(store):
    c = _call_with_order(store, [{"role": "assistant", "content": "Livon 3 add karoon?"}])
    c.tool_read_back_order()
    c._ensure_read_back_spoken("Saffola Gold 5 litre 12, Set Wet 8. Livon Serum bhi try karenge?")
    c.transcript.append(TurnLog("agent", "Saffola Gold 5 litre 12, Set Wet 8. Livon Serum bhi try karenge?"))
    c.respond("okay")
    assert c.order.status == "draft"


def test_code_confirms_plain_yes_after_read_back(store):
    """Observed CS04/CS05: the model said 'confirmed' without calling confirm_order."""
    c = _call_with_order(store, [{"role": "assistant", "content": "Dhanyavaad!"}])
    _heard_read_back(c)
    turn = c.respond("Haan ji, pakka kar do. Thank you.")
    assert c.order.status == "confirmed" and turn.tools[0]["args"]["decided_by"] == "code"


def test_change_after_read_back_is_not_auto_confirmed(store):
    c = _call_with_order(store, [{"role": "assistant", "content": "Theek hai"}])
    _heard_read_back(c)
    c.respond("Nahi nahi, 10 nahi, 15 kar do.")
    assert c.order.status == "draft"


@pytest.mark.parametrize("text", ["Your order for 6 pieces of Parachute Coconut Oil 500 ml is confirmed. Thank you, bye.",
                                  "हो गयै जी, Parachute Coconut Oil 500 ml, 15 piece कन्फर्म हो गयै।"])
def test_claims_without_order_word_are_caught(store, text):
    c = _call_with_order(store, [])
    assert c._claims_unplaced_order(text)


def test_unrecorded_do_not_call_promise_is_caught(store):
    c = _call_with_order(store, [])
    assert c._claims_unrecorded_dnc("जी, खेद है। आपका नंबर हटा दिया गया है, अब कॉल नहीं आएगा।")
    c.tool_set_do_not_call("asked")
    assert not c._claims_unrecorded_dnc("आपका नंबर हटा दिया गया है")


def test_hangup_after_wrong_person_records_wrong_person(store):
    c = Call(store, "R003", llm=FakeLLM([]))
    c.transcript += [TurnLog("retailer", "Hello?"), TurnLog("agent", "?"), TurnLog("retailer", "galat number")]
    c.tool_confirm_identity("wrong_person")
    assert c.hangup()["outcome"]["outcome"] == "wrong_person"


# ---- regressions from suite run qwen-fix2 (10 Dec, 01:00) ---------------------------
@pytest.mark.parametrize("said,reply,kind", [
    ("Pichli baar Saffola Gold 9 ke badle 5 hi aaye!", "मैं माफ़ी माँगता हूँ। हमारे ज़िम्मेदार अधिकारी इस बात का हल करेंगे।", "complaint"),
    ("mujhe apne regular salesman se baat karni hai", "जी, हमारा सेल्समैन जल्द ही आपसे बात करेगा।", "human_request"),
])
def test_promised_follow_up_is_always_recorded(store, said, reply, kind):
    """Observed CS06/CS10: a human follow-up promised, nothing logged. The model ignores the
    correction here too, so code records the escalation itself."""
    c = _call_with_order(store, [{"role": "assistant", "content": reply}] * 2)
    c.respond(said)
    assert any(i["type"] == kind and i["escalate"] for i in c.outcomes["issues"])


# ---- regressions from the candidate's first VOICE test (10 Dec, 01:40) -------------
from marico_agent.agent import has_quantity


@pytest.mark.parametrize("text,expected", [
    ("5 unnay inko 10 kavali", True), ("Saffola Gold 5 litre ఎంత ఉంది?", False), ("total Rs 1,680. Confirm?", False),
    ("Parachute 200 ml 15 pieces", True), ("call me at 5 pm", False), ("ఈసారి 12 పంపమంటారా?", True),
])
def test_has_quantity(text, expected):
    assert has_quantity(text) is expected


def test_quantity_reply_forces_a_tool_call(store):
    """Observed: '5 unnay inko 10 kavali' -> 'సరే అండీ', nothing entered. First round must be a tool call."""
    seen = []

    class Spy(FakeLLM):
        def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
            seen.append(tool_choice)
            return super().chat(messages, tools, temperature)
    c = _call_with_order(store, [])
    c.llm = Spy([_tc("record_shelf_stock", '{"sku": "P007", "quantity": 5}'),
                 _tc("set_item", '{"sku": "P007", "quantity": 10, "unit": "piece"}', i="y"),
                 {"role": "assistant", "content": "సరే అండీ, 10."}])
    turn = c.respond("5 unnay inko 10 kavali")
    assert seen[0] == "required" and c.order.lines["P007"] == 10
    assert turn.tools[0]["result"]["on_hand"] == 5 and "suggested_qty" in turn.tools[0]["result"]


def test_no_forced_tool_for_pack_size_only(store):
    seen = []

    class Spy(FakeLLM):
        def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
            seen.append(tool_choice)
            return super().chat(messages, tools, temperature)
    c = _call_with_order(store, [])
    c.llm = Spy([{"role": "assistant", "content": "Sare andi"}])
    c.respond("Saffola Gold 5 litre bagane amudu avuthundi")
    assert seen[0] == "auto"


def test_thats_all_forces_read_back(store):
    """Observed: 'inka emi vaddu' ignored, the agent kept offering the next SKU."""
    c = _call_with_order(store, [_tc("read_back_order"), {"role": "assistant", "content": "ఆర్డర్ కన్ఫర్మ్ చేయమంటారా?"}])
    turn = c.respond("inka emi vaddu")
    assert turn.tools[0]["tool"] == "read_back_order" and "Saffola Gold 5 litre x 12" in turn.text


# ---- regressions from the candidate's Telugu VOICE call (10 Dec, 02:10) ------------
@pytest.mark.parametrize("text,expected", [
    ("లేదండి, ఒకటి తక్కువ పంపించండి.", True), ("ek aur bhejo", True), ("two more please", True),
    ("haan kar do", False), ("వద్దండి, అవసరం లేదు.", False),
])
def test_quantity_words(text, expected):
    assert has_quantity(text) is expected


def _offered(c, text):
    c.transcript.append(TurnLog("agent", text))


def test_refusal_is_remembered_and_blocks_reoffer(store):
    """Observed: Hair Gel refused, re-offered with another number, then a Set Wet trial pitched."""
    c = _call_with_order(store, [])
    c.order.remove_line("P014")                        # Hair Gel not in the order
    _offered(c, "Set Wet Hair Gel 250 g గతసారి 15 తీసుకున్నారు, ఈసారి 8 పంపమంటారా అండి?")
    reoffer = {"role": "assistant", "content": "సరే. Set Wet Hair Gel 250 g 5 పంపమంటారా?"}
    c.llm = FakeLLM([reoffer, reoffer])                 # model insists, ignores the correction too
    turn = c.respond("వద్దండి, అవసరం లేదు.")
    assert "P014" in c.declined
    assert "Hair Gel" not in turn.text and "Saffola Gold 5 litre x 12" in turn.text   # code moved to the read-back
    assert c.brief.cross_sell.label.startswith("Set Wet") and not c._cross_sell_allowed()   # same-brand pitch blocked


def test_no_stock_is_not_a_refusal(store):
    c = _call_with_order(store, [{"role": "assistant", "content": "12 pampamantara?"}])
    c.order.remove_line("P014")
    _offered(c, "Set Wet Hair Gel 250 g మీ దగ్గర ఎంత ఉంది?")
    c.respond("ఆ లేదండి, స్టాక్ అయిపోయింది.")
    assert not c.declined


def test_tool_argument_aliases_accepted(store):
    c = _call_with_order(store, [])
    c.transcript.append(TurnLog("retailer", "Livon 9 pampandi"))
    r = c._run_tool("set_item", {"item": "Livon Serum 50 ml", "quantity": 9}, set())
    assert r["ok"] and c.order.lines["P013"] == 9


def test_less_cannot_be_added(store):
    """Observed: 'ఒకటి తక్కువ పంపించండి' -> set_item(1, mode=add) turned 9 into 10."""
    c = _call_with_order(store, [])
    c.transcript.append(TurnLog("retailer", "లేదండి, ఒకటి తక్కువ పంపించండి"))
    assert c.tool_set_item(quantity=1, sku="P007", mode="add")["code"] == "DIRECTION_MISMATCH"
    assert c.tool_set_item(quantity=11, sku="P007", mode="set")["ok"] and c.order.lines["P007"] == 11


def test_unknown_tool_args_are_dropped(store):
    c = _call_with_order(store, [])
    r = c._run_tool("record_shelf_stock", {"sku": "P007", "quantity": 2, "unit": "piece"}, set())
    assert r["ok"] and r["on_hand"] == 2


def test_observed_misspellings_fixed_before_tts():
    assert speakable("మీ ఆరడర్ లో Saffola, మొతం Rs 8,200. ఆరడర్ కనెరమ్ చేయమంటారా?") == \
        "మీ ఆర్డర్ లో Saffola, మొత్తం Rs 8,200. ఆర్డర్ కన్ఫర్మ్ చేయమంటారా?"
    assert speakable("ऑर्डर कनफरम कर दूँ?") == "ऑर्डर कन्फर्म कर दूँ?"


# ---- regressions from the candidate's second Telugu VOICE call (10 Dec, 02:30) -----
from marico_agent.agent import relative_change


@pytest.mark.parametrize("text,expected", [
    ("1 తక్కువ పంపండి.", -1), ("ఒకటి తక్కువ ఇవ్వండి", -1), ("okati takkuva", -1), ("2 kam kar do", -2),
    ("two more please", 2), ("rendu ekkuva", 2), ("12 పంపండి", None), ("5 unnay inko 10 kavali", None),
    ("Saffola Gold 5 litre takkuva", None),
])
def test_relative_change(text, expected):
    assert relative_change(text) == expected


def test_one_less_than_proposal_is_resolved_by_code(store):
    """Observed twice: 'ఈసారి 9 పంపమంటారా?' -> '1 తక్కువ పంపండి' -> model set 1. Code sets 9 - 1 = 8."""
    c = _call_with_order(store, [{"role": "assistant", "content": "సరే అండి, 8."}])
    c.transcript.append(TurnLog("agent", "Parachute Advansed Jasmine 200 ml గతసారి 12 తీసారు, ఈసారి 9 పంపమంటారా?"))
    turn = c.respond("1 తక్కువ పంపండి.")
    assert c.order.lines["P004"] == 8 and turn.tools[0]["args"]["decided_by"] == "code"


def test_model_setting_the_delta_is_rejected(store):
    c = _call_with_order(store, [])
    c.transcript.append(TurnLog("retailer", "1 తక్కువ పంపండి"))
    r = c.tool_set_item(quantity=1, sku="P007", mode="set")          # P007 is 12 in the order
    assert r["code"] == "DIRECTION_MISMATCH" and "11" in r["message"]


def test_one_less_when_product_named_in_previous_turn(store):
    """Live replay: product named in the agent's PREVIOUS turn, the proposal without the name."""
    c = _call_with_order(store, [{"role": "assistant", "content": "సరే అండి, 8."}])
    c.transcript += [TurnLog("agent", "సరే అండి. Parachute Advansed Jasmine 200 ml మీ దగ్గర ఎంత ఉంది?"),
                     TurnLog("retailer", "2 ఉన్నాయండి."),
                     TurnLog("agent", "సరే అండి. గతసారి మీరు 12 తీసుకున్నారు, ఈసారి 9 పంపమంటారా?")]
    c.respond("1 తక్కువ పంపండి.")
    assert c.order.lines["P004"] == 8


def test_repeated_read_back_of_unchanged_order_still_counts(store):
    """Bug 02:45: second read-back of the SAME version was not spoken/counted, so 'confirm' never worked."""
    c = _call_with_order(store, [_tc("read_back_order", i="a"), {"role": "assistant", "content": "Confirm?"},
                                 _tc("read_back_order", i="b"), {"role": "assistant", "content": "ఆర్డర్ కన్ఫర్మ్ చేయమంటారా అండి?"},
                                 {"role": "assistant", "content": "ధన్యవాదాలు"}])
    c.respond("bas itna hi")
    turn = c.respond("ఇంకేమీ వద్దు")
    assert "Saffola Gold 5 litre x 12" in turn.text
    c.respond("కన్ఫర్మ్ చేయండి.")
    assert c.order.status == "confirmed"


class DownLLM:
    def chat(self, *a, **k):
        raise RuntimeError("All LLM providers failed: gemini: rate limited; groq: rate limited; cerebras: HTTP 402")


def test_all_providers_down_after_code_confirmation_still_thanks(store):
    """Observed 02:55: 'కన్ఫర్మ్ చేయండి' -> code confirmed, then every provider failed and the call crashed."""
    c = _call_with_order(store, [])
    _heard_read_back(c)
    c.llm = DownLLM()
    turn = c.respond("కన్ఫర్మ్ చేయండి.")
    assert c.order.status == "confirmed" and "కన్ఫర్మ్ అయింది" in turn.text


def test_all_providers_down_mid_call_books_callback(store):
    c = _call_with_order(store, [])
    c.llm = DownLLM()
    turn = c.respond("Livon 10 pampandi")
    assert c.outcomes["callbacks"] and "కాల్ చేస్తాను" in turn.text


# D26: a quantity nobody said never enters the order (final suite CS11, CS18).
@pytest.mark.parametrize("said", ["Parachute 500 ml last time se thoda zyada bhej dena.",
                                  "Parachute 500 ml ke ... [noise] ... piece bhej do"])
def test_unheard_quantity_is_rejected(store, said):
    c = _call_with_order(store, [])
    c.transcript += [TurnLog("agent", "Saffola Oats 1 kg pichli baar 7 liye the, is baar 6 rakh loon?"),
                     TurnLog("retailer", said)]
    r = c.tool_set_item(quantity=7, sku="P001")
    assert r["code"] == "QUANTITY_NOT_HEARD" and "P001" not in c.order.lines


def test_heard_quantities_are_accepted(store):
    c = _call_with_order(store, [])
    c.transcript += [TurnLog("agent", "Parachute kitne bhejun?"), TurnLog("retailer", "Nahi, 7 nahi. 9 bhej do.")]
    assert c.tool_set_item(quantity=9, sku="P001")["ok"]
    c.transcript += [TurnLog("agent", "Parachute Coconut Oil 500 ml ke 9 ho gaye. Saffola Oats 1 kg is baar 6 bhejun?"),
                     TurnLog("retailer", "haan theek hai")]
    assert c._offered_sku() == "P010"                        # pack size disambiguates same-name products
    assert c.tool_set_item(quantity=6, sku="P010")["ok"]     # answering the agent's own proposal
    c.transcript.append(TurnLog("retailer", "పది పంపండి"))       # a number in words: trusted
    assert c.tool_set_item(quantity=10, sku="P001")["ok"]


def test_proposal_for_another_product_does_not_ground_a_quantity(store):
    c = _call_with_order(store, [])
    c.transcript += [TurnLog("agent", "Saffola Oats 1 kg is baar 6 bhejun?"), TurnLog("retailer", "haan, aur Parachute bhi")]
    assert c.tool_set_item(quantity=6, sku="P001")["code"] == "QUANTITY_NOT_HEARD"


# D27: the planned cross-sell is offered once before the first read-back (final suite CS14).
def _fresh_order(store, rid="R003"):
    c = Call(store, rid, llm=FakeLLM([]))
    c.identity_verified = True
    c.transcript += [TurnLog("agent", "Parachute Coconut Oil 500 ml is baar 7 bhejun?"), TurnLog("retailer", "Haan ji, 8 bhej do.")]
    assert c.tool_set_item(quantity=8, sku="P001")["ok"]
    return c


def test_read_back_waits_for_one_cross_sell_pitch(store):
    c = _fresh_order(store)
    assert c.brief.cross_sell is not None
    assert c.tool_read_back_order()["code"] == "CROSS_SELL_FIRST"
    assert c.tool_read_back_order()["ok"]           # only once: never a loop


def test_no_cross_sell_nudge_after_pitch_or_thats_all(store):
    c = _fresh_order(store)
    label = store.products[c.brief.cross_sell.sku]
    c.transcript += [TurnLog("agent", f"{label.name} {label.pack_size} try karenge?"), TurnLog("retailer", "nahi, abhi nahi")]
    assert c.tool_read_back_order()["ok"]
    c2 = _fresh_order(store)
    c2.transcript.append(TurnLog("retailer", "bas itna hi"))
    assert c2.tool_read_back_order()["ok"]


def test_garbled_answer_to_a_proposal_does_not_take_the_proposal(store):
    """CS18 rerun: the agent proposed 7, the reply lost its number; 7 was written."""
    c = _call_with_order(store, [])
    c.transcript += [TurnLog("agent", "Parachute Coconut Oil 500 ml pichli baar 6 liye the, is baar 7 bhej dein kya?"),
                     TurnLog("retailer", "Parachute 500 ml ke ... [noise] ... piece bhej do")]
    assert c.tool_set_item(quantity=7, sku="P001")["code"] == "QUANTITY_NOT_HEARD"
    c.transcript += [TurnLog("agent", "Maaf kijiye, Parachute 500 ml ke 7 bhejun?"), TurnLog("retailer", "haan ji bhej do")]
    assert c.tool_set_item(quantity=7, sku="P001")["ok"]


class _ReadBackThenDown:
    """The model fetches the read-back, then every provider fails before it can speak (CS12 rerun)."""
    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
        self.calls += 1
        if self.calls == 1:
            return LLMReply({"role": "assistant", "content": "", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "read_back_order", "arguments": "{}"}}]},
                "fake", "fake", 0.0, 0, 0, [])
        raise RuntimeError("All LLM providers failed: fake")


def test_outage_after_read_back_speaks_only_the_read_back(store):
    c = _call_with_order(store, [])
    c.llm = _ReadBackThenDown()
    turn = c.respond("bas itna hi")
    assert "Saffola Gold 5 litre x 12" in turn.text and "కాల్ చేస్తాను" not in turn.text
    assert not c.outcomes.get("callbacks")


def test_confirmed_order_is_never_followed_by_confirm_question(store):
    c = _call_with_order(store, [])
    _heard_read_back(c)
    c.respond("కన్ఫర్మ్ చేయండి.")
    assert c.order.status == "confirmed"
    c._read_back_this_turn = True        # the model fetched a read-back after confirming
    assert c._ensure_read_back_spoken("ధన్యవాదాలు అండి.") == "ధన్యవాదాలు అండి."


# D28: the asked-about product line wins when the retailer gives only a size (final-suite CS12 rerun).
def test_size_answer_keeps_the_product_line_the_agent_asked_about(store):
    c = _call_with_order(store, [])
    c.transcript += [TurnLog("retailer", "Parachute ki chhoti bottle 10 bhej do."),
                     TurnLog("agent", "जी, Parachute Coconut Oil में 200 ml चाहिए या 100 ml वाली छोटी पैक?"),
                     TurnLog("retailer", "200 ml wali.")]
    r = c.tool_set_item(quantity=10, product_query="Parachute Advansed Jasmine 200 ml")
    assert r["code"] == "CHECK_VARIANT" and "P002" in r["message"]
    assert c.tool_set_item(quantity=10, sku="P002")["ok"]


def test_variant_named_by_retailer_is_allowed(store):
    c = _call_with_order(store, [])
    c.transcript += [TurnLog("agent", "Parachute Coconut Oil 500 ml is baar 7 bhejun?"),
                     TurnLog("retailer", "Nahi, Jasmine wala 200 ml 10 bhej do")]
    assert c.tool_set_item(quantity=10, sku="P004")["ok"]


class _RecordingLLM:
    """Scripted replies; remembers the tool_choice of every request."""
    def __init__(self, replies):
        self.replies, self.choices = list(replies), []

    def chat(self, messages, tools=None, temperature=0.3, tool_choice="auto"):
        self.choices.append(tool_choice)
        msg = self.replies.pop(0) if self.replies else {"role": "assistant", "content": "ok"}
        return LLMReply(msg, "fake", "fake", 0.0, 0, 0, [])


def test_order_in_the_identity_answer_still_forces_a_tool(store):
    """Final suite CS03: identity and '8 pieces Aloe Vera' in one breath; the demand was never recorded."""
    idc = {"role": "assistant", "content": "", "tool_calls": [{"id": "i1", "type": "function", "function": {
        "name": "confirm_identity", "arguments": '{"status": "confirmed"}'}}]}
    llm = _RecordingLLM([idc, {"role": "assistant", "content": "Aloe Vera stock mein nahi hai."}])
    c = Call(store, "R019", llm=llm)
    c.transcript.append(TurnLog("retailer", "Hello?"))
    c.transcript.append(TurnLog("agent", "Namaste ji, kya main Om General Store se baat kar raha hoon?"))
    c.respond("Haan ji, Om General Store. Humein 8 pieces Parachute Aloe Vera 200 ml chahiye.")
    assert c.identity_verified and "required" in llm.choices[1:]


def test_repeated_outages_book_one_callback(store):
    c = _call_with_order(store, [])
    c.llm = DownLLM()
    c.respond("Livon 10 pampandi")
    c.respond("sare, malli cheyandi")
    assert len(c.outcomes["callbacks"]) == 1


@pytest.mark.parametrize("text,expected", [
    ("Nahi, humein 10 pieces chahiye, aur 5% extra discount mil sakta hai?", None),   # final suite CS08
    ("1 తక్కువ పంపండి", -1), ("ఒకటి తక్కువ", -1), ("two more please", 2), ("2 aur zyada bhejo", 2),
    ("teen piece kam karo", -3), ("10 percent extra do", None),
])
def test_relative_change_needs_the_number_next_to_more_or_less(text, expected):
    from marico_agent.agent import relative_change
    assert relative_change(text) == expected
