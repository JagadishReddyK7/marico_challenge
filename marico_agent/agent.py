"""One outbound sales call: prompt, tools, call state, and the turn loop.

Key design choices (see docs/DECISIONS.md):
- The LLM sees a fresh system prompt every turn containing the pre-call brief, the
  CURRENT order (from code) and the call state. Truth lives in code; the model never
  has to "remember" the order.
- Privacy by construction (CS15): until confirm_identity(true), the prompt holds only
  the shop name; purchase history is not in the model's context, so it cannot leak.
- Every commitment goes through a tool backed by the business engine (orders.py etc.).
"""
from __future__ import annotations

import inspect
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from . import config
from .catalog import resolve_product, to_selling_units
from .data import DataStore
from .llm import LLM
from .orders import Order
from .planner import CallBrief, call_brief
from .recommender import alternatives, suggest_for_shelf_stock

AGENT_NAME = "Ravi"
MAX_TOOL_ROUNDS = 6
HISTORY_CHAR_BUDGET = 9000  # ~2.5K tokens of dialogue kept verbatim (free-tier context/TPM limits)

# Unicode script ranges -> language codes (BCP-47 style, as used by Indic STT/TTS).
SCRIPTS = [
    ((0x0900, 0x097F), {"Marathi": "mr-IN"}, "hi-IN"),       # Devanagari: Hindi or Marathi
    ((0x0980, 0x09FF), {"Assamese": "as-IN"}, "bn-IN"),      # Bengali script: Bengali or Assamese
    ((0x0A80, 0x0AFF), {}, "gu-IN"),
    ((0x0B00, 0x0B7F), {}, "od-IN"),
    ((0x0B80, 0x0BFF), {}, "ta-IN"),
    ((0x0C00, 0x0C7F), {}, "te-IN"),
    ((0x0C80, 0x0CFF), {}, "kn-IN"),
    ((0x0D00, 0x0D7F), {}, "ml-IN"),
]


# Romanised Hindi / Telugu are common in typed or STT text. A few very frequent function
# words separate them from English well enough to steer the reply language. This is a
# heuristic, chosen because it is deterministic, free and instant; a misfire only
# changes the reply language, and the retailer can correct it.
HINGLISH_MARKERS = {"hai", "hain", "nahi", "nahin", "kar", "karo", "kardo", "dijiye", "bhej", "bhejo", "bhejna",
                    "ka", "ke", "ki", "ko", "haan", "han", "ji", "aap", "mera", "mere", "theek", "thik", "wala", "wale",
                    "kitna", "kya", "aur", "bhi", "abhi", "yeh", "ye", "woh", "kal", "mein", "hoon", "raha", "rahe",
                    "chahiye", "accha", "acha", "bhai", "baad", "phir", "boliye", "bataiye", "dena", "lena", "sirf"}
TELUGU_MARKERS = {"andi", "garu", "kavali", "ledu", "ledhu", "undi", "undhi", "cheppandi", "pampandi", "pampu", "sare",
                  "avunu", "avnu", "kaadu", "enti", "ela", "inka", "chala", "konchem", "emi", "meeru", "nenu", "ivvandi",
                  "ivvu", "vaddu", "odhu", "oddu", "bagundi", "entha", "cheyandi", "cheyyandi", "kuda", "kooda", "eesari",
                  "esari", "ayipoyindi", "aipoyindi", "alane", "chesthunnaru", "unnayi", "levu", "kanna", "ekkuva",
                  "takkuva", "tarvata", "repu", "ippudu", "malli", "matladandi", "cheyyi", "teesuko", "pettandi"}
# Language-neutral tokens (units, brands, trade words used in every language): excluded
# when deciding whether a sentence is "English".
NEUTRAL_WORDS = {"ml", "l", "ltr", "litre", "liter", "litres", "kg", "g", "gm", "piece", "pieces", "pcs", "pc", "box",
                 "boxes", "pack", "packs", "packet", "dozen", "parachute", "saffola", "livon", "setwet", "set", "wet",
                 "nihar", "gold", "active", "oats", "serum", "gel", "oil", "coconut", "jasmine", "aloe", "vera", "honey",
                 "deo", "deodorant", "marico", "rs", "rupees", "masala", "cream", "hair", "peanut", "butter", "advansed",
                 "stock", "order", "rate", "price", "mrp", "total", "ok", "okay", "hello", "hi", "sir", "madam"}
ENGLISH_WORDS = {"the", "a", "an", "is", "are", "am", "was", "were", "be", "i", "you", "we", "he", "she", "it", "this",
                 "that", "these", "to", "of", "in", "on", "for", "and", "or", "but", "not", "no", "yes", "please", "can",
                 "could", "will", "would", "shall", "should", "give", "send", "need", "want", "have", "has", "do", "does",
                 "did", "make", "take", "more", "less", "some", "any", "all", "only", "also", "actually", "let", "lets",
                 "talk", "speak", "english", "what", "how", "much", "many", "change", "cancel", "call", "later", "after",
                 "before", "now", "today", "tomorrow", "busy", "sorry", "thanks", "thank", "fine", "good", "sure", "right",
                 "just", "my", "your", "me", "them", "there", "here", "then", "so", "if", "about", "again", "same", "last",
                 "time", "next", "week", "finished", "done", "discount", "offer", "quality", "complaint", "wrong",
                 "problem", "with", "from", "at", "by", "as", "why", "when", "where", "which", "who", "don't", "dont",
                 "nothing", "everything", "enough", "little", "bit", "already", "still", "remove", "add", "instead"}
SWITCH_REQUESTS = [  # explicit "talk in X" requests win over everything else
    (re.compile(r"\b(in english|english\s*(lo|mein|me|la|il|madhe|alli)|speak english|talk english)\b", re.I), "en-IN"),
    (re.compile(r"\b(in hindi|hindi\s*(mein|me|lo|la))\b", re.I), "hi-IN"),
    (re.compile(r"\b(in telugu|telugu\s*(lo|mein|me))\b", re.I), "te-IN"),
]
LANG_NAMES = {"hi-IN": "Hindi", "mr-IN": "Marathi", "bn-IN": "Bengali", "as-IN": "Assamese", "gu-IN": "Gujarati",
              "od-IN": "Odia", "ta-IN": "Tamil", "te-IN": "Telugu", "kn-IN": "Kannada", "ml-IN": "Malayalam",
              "en-IN": "English"}


def detect_language(text: str, preferred: str) -> str:
    counts: dict[str, int] = {}
    latin = 0
    for ch in text:
        o = ord(ch)
        if ch.isascii() and ch.isalpha():
            latin += 1
            continue
        for (lo, hi), by_pref, default in SCRIPTS:
            if lo <= o <= hi:
                code = by_pref.get(preferred, default)
                counts[code] = counts.get(code, 0) + 1
    if counts and max(counts.values()) >= latin * 0.3:
        return max(counts, key=counts.get)
    words = re.findall(r"[a-z]+", text.lower())
    if words:
        if sum(w in TELUGU_MARKERS for w in words) / len(words) >= 0.15:
            return "te-IN"
        if sum(w in HINGLISH_MARKERS for w in words) / len(words) >= 0.2:
            return "mr-IN" if preferred == "Marathi" else "hi-IN"
    return "en-IN"


# Per-language style examples, sent ONLY for the current reply language (observed bug:
# Hindi examples in the shared prompt leaked Hindi into Telugu calls).
# Telugu phrasing to be validated by a native speaker (the candidate).
PHRASEBOOK = {
    "Hindi": '"नमस्ते जी, मैं Marico से Ravi बोल रहा हूँ।" / "पिछली बार आपने 12 लिए थे, इस बार 10 भेज दूँ?" / "ऑर्डर कन्फर्म कर दूँ?"',
    "Telugu": '"నమస్కారం అండి, నేను Marico నుండి Ravi మాట్లాడుతున్నాను." / "గతసారి మీరు 12 తీసుకున్నారు, ఈసారి 10 పంపమంటారా?" / '
              '"సరే అండి." / "ఆర్డర్ కన్ఫర్మ్ చేయమంటారా అండి?" (use అండి for politeness, not a bare గారు)',
    "English": '"Last time you took 12; shall I send 10 this time?" / "Shall I confirm the order?"',
}


READ_BACK_WORDS = {"Hindi": ("आपका ऑर्डर:", "कुल"), "Telugu": ("మీ ఆర్డర్:", "మొత్తం"), "English": ("Your order:", "Total")}
CONFIRMED_THANKS = {"Hindi": "धन्यवाद जी, आपका ऑर्डर कन्फर्म हो गया है।",
                    "Telugu": "ధన్యవాదాలు అండి, మీ ఆర్డర్ కన్ఫర్మ్ అయింది.",
                    "English": "Thank you, your order is confirmed."}
OUTAGE_LINE = {"Hindi": "माफ़ कीजिए जी, अभी तकनीकी दिक्कत है। मैं थोड़ी देर में आपको दोबारा कॉल करूँगा।",
               "Telugu": "క్షమించండి అండి, ఇప్పుడు సాంకేతిక సమస్య ఉంది. కొద్దిసేపట్లో మళ్ళీ కాల్ చేస్తాను.",
               "English": "Sorry, we have a technical problem right now. I will call you back shortly."}
CONFIRM_QUESTION = {   # appended by code when it forces a read-back itself
    "Hindi": "ऑर्डर कन्फर्म कर दूँ?",
    "Telugu": "ఆర్డర్ కన్ఫర్మ్ చేయమంటారా అండి?",
    "English": "Shall I confirm the order?",
}
CONFIRMED_CHANGE = {   # retailer wants to change/cancel after confirmation: humans handle that
    "Hindi": "आपका ऑर्डर कन्फर्म हो चुका है। बदलाव के लिए हमारे प्रतिनिधि आपको कॉल करेंगे।",
    "Telugu": "మీ ఆర్డర్ ఇప్పటికే కన్ఫర్మ్ అయింది అండి. మార్పు కోసం మా ప్రతినిధి మీకు కాల్ చేస్తారు.",
    "English": "Your order is already confirmed. Our representative will call you about the change.",
}
# Pure "yes" replies to the identity question (observed: qwen marked Telugu "avnu andi" as unclear
# twice). Courtesy words alone ("andi", "ji") do not count: at least one real YES word is needed.
YES_WORDS = {"avunu", "avnu", "aunu", "avun", "ha", "haa", "haan", "han", "haanji", "haji", "yes", "yeah", "yep",
             "yup", "speaking", "correct", "right", "sahi", "అవును", "అవునండి", "అవునండీ", "హా", "హాఁ",
             "हाँ", "हां", "हा", "हाँजी", "जी", "ji"}
COURTESY_WORDS = {"andi", "andii", "ji", "sir", "garu", "bhai", "అండి", "అండీ", "గారు", "जी", "साहब", "boss", "speaking"}


def is_plain_yes(text: str) -> bool:
    words = re.findall(r"[^\s,.!?।]+", (text or "").lower())
    return 0 < len(words) <= 4 and all(w in YES_WORDS or w in COURTESY_WORDS for w in words) \
        and any(w in YES_WORDS - {"ji", "जी", "speaking"} for w in words)


# A clear YES to "shall I confirm?" (D20). Deliberately conservative: any negation, change word or
# number means "not a plain yes" and the model handles it (e.g. "nahi, 15 kar do", "haan, but add oats").
_CONFIRM_YES = re.compile(r"\b(haan|han|haa|ha|ji haan|yes|yeah|yep|ok|okay|theek|thik|pakka|confirm|kar do|kardo|"
                          r"done|sure|avunu|avnu|aunu|sare|sari|cheyandi|pampandi)\b|हाँ|हां|ठीक|पक्का|कन्फर्म|कर दो|"
                          r"అవును|సరే|హా|కన్ఫర్మ్|చేయండి|పంపండి", re.I)
_NOT_PLAIN = re.compile(r"\d|\b(nahi|nahin|na|no|not|don'?t|mat|but|lekin|par|wait|ruko|ruk|change|badlo|aur|add|plus|"
                        r"extra|kam|zyada|less|more|minus|remove|hatao|cancel|ledu|vaddu|odhu|oddu|kaadu|inko|takkuva|"
                        r"ekkuva|kakunda|kani|instead|one|two|three|four|five|six|seven|eight|nine|ten|dozen)\b|"
                        r"नहीं|नही|मत|लेकिन|पर |रुको|बदल|और|कम|ज़्यादा|ज्यादा|हटा|कैंसल|"
                        r"లేదు|వద్దు|కాదు|కానీ|ఇంకో|తక్కువ|ఎక్కువ|మార్చ|తీసేయ", re.I)


def is_clear_confirmation(text: str) -> bool:
    return bool(_CONFIRM_YES.search(text or "")) and not _NOT_PLAIN.search(text or "")


_SIZE_OR_PRICE = re.compile(r"(rs\.?|₹|रु|రూ)\s*[\d,]+(\.\d+)?|\d+(\.\d+)?\s*(ml|g|gm|gms|kg|l|ltr|litre|liter|"
                            r"लीटर|ग्राम|లీటర్|గ్రాము)\b|\d{1,2}(:\d{2})?\s*(am|pm|baje|బజే|గంట)", re.I)


# "That's all" (D22): the retailer closes the list; the agent must stop offering items and read back.
_THATS_ALL = re.compile(r"\b(bas|bas itna|itna hi|aur kuch nahi|kuch aur nahi|that'?s all|nothing else|no more|"
                        r"inka emi vaddu|inkem vaddu|inka em vaddu|inkemi vaddu|inka emi oddu|inkem oddu|anthe|ante chalu|"
                        r"chaalu|chalu)\b|बस|इतना ही|और कुछ नहीं|అంతే|ఇంకేమీ వద్దు|ఇంక ఏమీ వద్దు|చాలు", re.I)


# Quantities spoken as words, and relative changes (observed: "ఒకటి తక్కువ పంపించండి" = "send one less"
# had no digit, so nothing forced the model to act and the change was only *said*). "do" is NOT
# here: in Hindi it is mostly "give" ("kar do").
_QTY_WORDS = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|dozen|ek|teen|char|chaar|"
    r"paanch|panch|chhe|saat|aath|nau|das|barah|pandrah|bees|okati|rendu|moodu|mudu|nalugu|aidu|aaru|edu|enimidi|"
    r"tommidi|padi|iravai|less|more|extra|kam|zyada|jyada|takkuva|ekkuva|inko|half)\b|"
    r"एक|तीन|चार|पांच|पाँच|छह|सात|आठ|नौ|दस|बीस|दर्जन|कम|ज़्यादा|ज्यादा|"
    r"ఒకటి|ఒక్క|రెండు|మూడు|నాలుగు|ఐదు|ఆరు|ఏడు|ఎనిమిది|తొమ్మిది|పది|ఇరవై|డజన్|తక్కువ|ఎక్కువ|ఇంకో|ఇంకొక", re.I)


def has_quantity(text: str) -> bool:
    """A quantity (digits or number/change words), not a pack size ("5 litre"), price ("Rs 1,680") or time ("5 pm")."""
    t = _SIZE_OR_PRICE.sub(" ", text or "")
    return bool(re.search(r"\d", t) or _QTY_WORDS.search(t))


# Spoken cardinal numbers (no "more/less" words). Used only to decide whether the retailer said SOME number
# in words, which code cannot check digit-for-digit (D26). Missing a word costs one repeat question, not an order.
_CARDINAL = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|hundred|dozen|half|ek|teen|char|chaar|paanch|panch|"
    r"chhe|chhah|saat|aath|nau|das|gyarah|barah|terah|chaudah|pandrah|solah|satrah|atharah|unnis|bees|pachchis|"
    r"tees|chalis|pachas|sau|okati|rendu|moodu|mudu|nalugu|aidu|aaru|edu|enimidi|tommidi|padi|padakondu|"
    r"pannendu|padihenu|iravai|muppai|nalabhai|yabhai|vanda)\b|"
    r"एक|दो|तीन|चार|पांच|पाँच|छह|छः|सात|आठ|नौ|दस|ग्यारह|बारह|तेरह|चौदह|पंद्रह|पन्द्रह|सोलह|बीस|पच्चीस|तीस|"
    r"चालीस|पचास|सौ|दर्जन|ఒకటి|ఒక్క|రెండు|మూడు|నాలుగు|ఐదు|ఆరు|ఏడు|ఎనిమిది|తొమ్మిది|పది|పదకొండు|"
    r"పన్నెండు|పదిహేను|ఇరవై|ముప్పై|నలభై|యాభై|వంద|డజన్", re.I)


# Agreement to a proposed number, and a unit word whose number was lost ("... [noise] ... piece bhej do").
_AGREE = re.compile(r"\b(haan|han|ha|haa|ji haan|ok|okay|theek|thik|sahi|yes|yeah|avunu|sare|sari|bhej do|bhejo|"
                    r"pampandi|pampu|chalega|done|alage|alaage)\b|हाँ|हां|ठीक|सही|भेज दो|भेजो|అలాగే|సరే|అవును|ఓకే|పంపండి|పంపు", re.I)
_UNIT_WORD = re.compile(r"\b(piece|pieces|pcs|peti|box|boxes|dabba|packet|packets|bottle|bottles|carton|case)\b|"
                        r"पीस|पेटी|डिब्बा|पैकेट|బాక్స్|పీస్|పీసులు|ముక్కలు|ప్యాకెట్", re.I)


def spoken_numbers(text: str) -> set[int]:
    """Digit quantities in an utterance, with pack sizes, prices and times removed ("Parachute 500 ml 9" -> {9})."""
    return {int(n) for n in re.findall(r"\d+", _SIZE_OR_PRICE.sub(" ", text or ""))}


_DECREASE = re.compile(r"\b(less|kam|takkuva|minus|reduce|ghata|ghatao)\b|कम|घटा|తక్కువ|తగ్గించ", re.I)

# Relative changes to a PROPOSED quantity, resolved by code (D24). Observed twice in the candidate's voice
# call: "1 తక్కువ పంపండి" after "ఈసారి 9 పంపమంటారా?" -> the model set 1 instead of 8.
_NUM_WORDS = {"one": 1, "ek": 1, "okati": 1, "ఒకటి": 1, "ఒక్కటి": 1, "एक": 1, "two": 2, "rendu": 2, "రెండు": 2, "दो": 2,
              "three": 3, "teen": 3, "moodu": 3, "mudu": 3, "మూడు": 3, "तीन": 3, "four": 4, "char": 4, "chaar": 4,
              "nalugu": 4, "నాలుగు": 4, "चार": 4, "five": 5, "paanch": 5, "panch": 5, "aidu": 5, "ఐదు": 5, "पांच": 5,
              "पाँच": 5}
_INCREASE = re.compile(r"\b(more|extra|zyada|jyada|ekkuva)\b|ज़्यादा|ज्यादा|ఎక్కువ", re.I)


def relative_change(text: str) -> int | None:
    """'1 takkuva' -> -1, 'two more' -> +2, 'ఒకటి తక్కువ' -> -1. None if not a relative change.
    The number must stand within two words of the more/less word (final suite CS08: "10 pieces chahiye,
    aur 5% extra discount" was read as 10 MORE). Percentages are never quantities."""
    t = re.sub(r"\d+(\.\d+)?\s*(%|percent|pratishat)", " ", _SIZE_OR_PRICE.sub(" ", text or ""), flags=re.I)
    down, up = bool(_DECREASE.search(t)), bool(_INCREASE.search(t))
    if down == up:
        return None
    words = [w for w in re.split(r"[\s,.!?।;:]+", t) if w]
    direction = _DECREASE if down else _INCREASE
    for i, w in enumerate(words):
        if not direction.search(w):
            continue
        for x in words[max(0, i - 2): i] + words[i + 1: i + 3]:
            n = int(x) if x.isdigit() else _NUM_WORDS.get(x.lower())
            if n:
                return -n if down else n
    return None


# A refusal of the item just offered (D23). "ledu/లేదు" is NOT here: "stock ledu" means they NEED it.
_REFUSAL = re.compile(r"\b(vaddu|vaddandi|oddu|odhu|odu|nahi chahiye|nahin chahiye|mat bhejo|no thanks|not needed|"
                      r"don'?t need|don'?t want|no|nahi|nahin|avasaram ledu)\b|వద్దు|వద్దండి|అవసరం లేదు|"
                      r"नहीं चाहिए|नही चाहिए|मत भेजो|ज़रूरत नहीं|जरूरत नहीं", re.I)


# Retailer mentions competition or a scheme -> the model is told to log it (CS19: it did not).
_MARKET_SIGNAL = re.compile(r"\b(dabur|bajaj|emami|patanjali|fortune|dhara|hul|unilever|clinic plus|navratna|"
                            r"keo karpin|scheme|offer|free|discount|competitor|competition)\b|स्कीम|ऑफर|फ्री|"
                            r"స్కీమ్|ఆఫర్|ఫ్రీ", re.I)

REPEAT_PLEASE = {   # safe fallback line when the model produced nothing speakable
    "Hindi": "माफ़ कीजिए जी, एक बार फिर से बताइए?",
    "Telugu": "క్షమించండి అండి, మళ్ళీ ఒకసారి చెప్తారా?",
    "English": "Sorry, could you please say that again?",
}


def next_retailer_language(text: str, current: str, preferred: str) -> str:
    """Sticky language tracking (observed bug: '50 ml, 20 pieces' flipped a Telugu call
    to English). Switch only on strong evidence; otherwise keep the current language.
      1. explicit request ("English lo matladandi", "in Hindi please")
      2. an Indian script, or romanised Telugu/Hindi marker words
      3. a clearly English sentence: >= 4 non-neutral words, >= 60% common English words
    Short or neutral replies ("yes do it", "no not now", "50 ml, 20 pieces") never switch."""
    for pattern, code in SWITCH_REQUESTS:
        if pattern.search(text):
            return code
    if any(not ch.isascii() and ch.isalpha() for ch in text):
        return detect_language(text, preferred)
    words = [w for w in re.findall(r"[a-z']+", text.lower()) if w not in NEUTRAL_WORDS]
    if not words:
        return current
    if sum(w in TELUGU_MARKERS for w in words) / len(words) >= 0.15:
        return "te-IN"
    if sum(w in HINGLISH_MARKERS for w in words) / len(words) >= 0.2:
        return "mr-IN" if preferred == "Marathi" else "hi-IN"
    if len(words) >= 4 and sum(w in ENGLISH_WORDS for w in words) / len(words) >= 0.6:
        return "en-IN"
    return current


# Systematic misspellings OBSERVED from qwen in Telugu and Hindi (voice tests, suite transcripts). Fixed
# before TTS so the retailer hears the right word. Small, explicit list; grows only from observations.
SPELLING_FIXES = [
    (r"ఆరడర్|ఆర్డరు(?=\s)", "ఆర్డర్"), (r"కనెరమ్|కనఫర్మ్|కన్ఫరమ్|కన్ఫమ్|కనెక్ట్(?= (చేయ|అయ|చేశా))", "కన్ఫర్మ్"),
    (r"మొతం", "మొత్తం"), (r"ఇప్పడు", "ఇప్పుడు"), (r"గతసారీ", "గతసారి"), (r"ఈసారీ", "ఈసారి"),
    (r"कनफरम|कनफर्म|कन्फरम|कंफरम", "कन्फर्म"), (r"आपकें", "आपके"), (r"आपनੇ", "आपने"), (r"धन्यवद", "धन्यवाद"),
    (r"सटॉक", "स्टॉक"), (r"बतइए", "बताइए"), (r"गयै", "गया"),
]


def fix_spelling(text: str) -> str:
    for pat, good in SPELLING_FIXES:
        text = re.sub(pat, good, text)
    return text


def speakable(text: str) -> str:
    """What reaches TTS: no leaked JSON/tool syntax, markdown or line breaks; known misspellings fixed."""
    text = fix_spelling(text)
    text = re.sub(r"\{[^{}]*\}", " ", text)
    # leaked pseudo-XML tool markup, observed from qwen: "</parameter </invoke </function"
    text = re.sub(r"</?\s*(parameter|invoke|function|tool_call|tool|arguments)\b[^>\n]*>?", " ", text, flags=re.I)
    text = re.sub(r"\((waiting|प्रतीक्षा)[^)]*\)", " ", text)   # stage directions like "(waiting)"
    text = re.sub(r"[*_#`>|]+", " ", text)
    text = re.sub(r"^\s*[-•]\s*", "", text, flags=re.M)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- tool schemas
def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


TOOLS = [
    _fn("confirm_identity", "Record whether the person is from the named shop, based on their answer.",
        {"status": {"type": "string", "enum": ["confirmed", "wrong_person", "unclear"],
                    "description": "confirmed = they said yes; wrong_person = they said it is another shop/person; "
                                   "unclear = they asked who is calling or did not answer the question"}},
        ["status"]),
    _fn("search_products", "Find catalogue products, price, pack sizes, stock. Query in English.",
        {"query": {"type": "string", "description": "e.g. 'parachute coconut oil 200 ml', 'saffola oats'"}}, ["query"]),
    _fn("record_shelf_stock", "The retailer said how many of an item they still HAVE on the shelf (not an order). "
        "Returns the recomputed suggested order quantity.",
        {"quantity": {"type": "integer"}, "sku": {"type": "string"}, "product_query": {"type": "string"}}, ["quantity"]),
    _fn("set_item", "Add or change an order line. mode=set gives the FINAL quantity; mode=add adds to it ('5 more').",
        {"sku": {"type": "string", "description": "SKU id if known, e.g. P001"},
         "product_query": {"type": "string", "description": "English product text if SKU unknown"},
         "quantity": {"type": "number"},
         "unit": {"type": "string", "description": "unit word the retailer used: piece, box, peti, dozen, litre, kg..."},
         "mode": {"type": "string", "enum": ["set", "add"]},
         "confirm_unusual": {"type": "boolean", "description": "true only after the retailer re-confirmed an unusually large number"}},
        ["quantity", "unit"]),
    _fn("remove_item", "Remove a product from the order.", {"sku": {"type": "string"}}, ["sku"]),
    _fn("read_back_order", "Get the current order to read back to the retailer before confirming.", {}, []),
    _fn("confirm_order", "Place the order. Only after the retailer clearly said yes to the read-back you just gave.",
        {"retailer_words": {"type": "string", "description": "optional: the retailer's confirming words"}},
        []),
    _fn("schedule_callback", "Retailer is busy or wants to talk later.",
        {"when": {"type": "string", "description": "time the retailer asked for, e.g. 'today after 5 PM'; empty if none"},
         "reason": {"type": "string"}}, ["reason"]),
    _fn("log_issue", "Record a complaint, a request for a human, a discount/credit request, or market insight.",
        {"type": {"type": "string", "enum": ["complaint", "human_request", "discount_request", "market_insight", "other"]},
         "details": {"type": "string"},
         "escalate": {"type": "boolean", "description": "true if a human rep must follow up"}},
        ["type", "details", "escalate"]),
    _fn("set_do_not_call", "Retailer asked never to be called again.", {"reason": {"type": "string"}}, ["reason"]),
    _fn("end_call", "End the call after saying goodbye.",
        {"outcome": {"type": "string", "enum": ["order_placed", "no_order", "callback", "escalated", "wrong_person", "do_not_call"]},
         "notes": {"type": "string"}}, ["outcome"]),
]


# ---------------------------------------------------------------- call
@dataclass
class TurnLog:
    role: str
    text: str
    language: str = ""
    tools: list[dict] = field(default_factory=list)
    provider: str = ""
    latency_s: float = 0.0
    tokens: int = 0
    failovers: list[str] = field(default_factory=list)


class Call:
    def __init__(self, store: DataStore, retailer_id: str, llm: LLM | None = None, output_dir=None):
        self.store = store
        # Where call/order records go. Evals pass their own folder so test calls never
        # reach the sales-ops dashboard (which reads config.OUTPUT_DIR/calls).
        self.output_dir = output_dir or config.OUTPUT_DIR
        self.retailer = store.retailers[retailer_id]
        if self.retailer.do_not_call:
            raise PermissionError(f"{retailer_id} is on the Do-Not-Call list: call blocked by planner rules")
        self.llm = llm or LLM()
        self.call_id = "CALL-" + uuid.uuid4().hex[:8].upper()
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.brief: CallBrief = call_brief(store, retailer_id)
        self.order = Order(store, retailer_id)
        self.identity_verified: bool | None = None
        self.messages: list[dict] = []          # dialogue + tool traffic (no system prompt)
        self.transcript: list[TurnLog] = []
        self.outcomes: dict = {"callbacks": [], "issues": [], "do_not_call": None, "end": None}
        self.language = self._lang_code(self.retailer.language)          # language of the agent's last reply (TTS)
        self.retailer_language = self.language                           # language the retailer last spoke (STT/LLM)
        self.ended = False
        self.ended_by = None
        self._ask_confirm_after_read_back = False
        self._read_back_this_turn = False
        self._cross_sell_nudged = False     # D27: one reminder per call, never a loop
        self._turn_tools: list = []
        self.declined: dict[str, str] = {}   # sku -> label: refused this call, never offered again (D23)
        self.language_locked = False   # set by an explicit "talk in X" request (see respond)
        self.read_back_spoken_version: int | None = None   # order version the retailer actually heard
        self.read_back_spoken_at = 10**9                    # transcript length right after that read-back

    # ------------------------------------------------------------ prompt
    @staticmethod
    def _lang_code(name: str) -> str:
        return {"Hindi": "hi-IN", "Marathi": "mr-IN", "Gujarati": "gu-IN", "Tamil": "ta-IN", "Telugu": "te-IN",
                "Kannada": "kn-IN", "Malayalam": "ml-IN", "Bengali": "bn-IN", "Odia": "od-IN",
                "Assamese": "as-IN"}.get(name, "en-IN")

    def _brief_text(self) -> str:
        b = self.brief
        rows = "\n".join(
            f"{s.sku} | {s.label} | last {s.last_qty} ({s.days_since}d ago), prev {s.prev_qty} | "
            f"~{s.est_on_shelf:.0f} left (est.) | suggest {s.suggested_qty} | Rs {self.store.products[s.sku].price:.0f}"
            for s in b.focus_skus) or "none"
        oos = "\n".join(
            f"{s.sku} {s.label}: OUT OF STOCK. Alternatives: " +
            ", ".join(f"{a.sku} {a.label}" for a in alternatives(self.store, b.retailer_id, s.sku))
            for s in b.out_of_stock_due) or "none"
        cs = (f"{b.cross_sell.sku} {b.cross_sell.label}, trial {b.cross_sell.trial_qty}. Why: {b.cross_sell.reason}. "
              f"Fact you may use: {b.cross_sell.talking_point}") if b.cross_sell else "none: do not pitch extra products"
        return (f"Purchase cycle ~{b.purchase_cycle_days} days; typical order Rs {b.typical_order_value_inr:,.0f}; "
                f"preferred brands: {', '.join(b.preferred_brands)}.\n"
                f"DUE ITEMS to raise (sku | product | history | shelf | suggested qty | price/unit):\n{rows}\n"
                f"DUE BUT UNAVAILABLE:\n{oos}\n"
                f"OTHER ITEMS THEY BUY (only if asked): {', '.join(b.other_regular_skus) or 'none'}\n"
                f"CROSS-SELL (max once, after main items): {cs}")

    def system_prompt(self) -> str:
        r = self.retailer
        if self.identity_verified:
            context = self._brief_text()
        else:
            context = ("IDENTITY NOT YET CONFIRMED. You know only the shop name. Do not mention any order, "
                       "purchase history or product details until confirm_identity(true).")
        order = self.order.summary()
        order_txt = ("; ".join(f"{l['sku']} {l['product']} {l['pack_size']} x{l['quantity']}" for l in order["lines"])
                     or "empty") + f" | total Rs {order['order_total_inr']:,.0f} | version {order['version']}"
        return f"""You are {AGENT_NAME}, a friendly Marico sales representative on an outbound phone call to a retailer.
Shop: {r.name}, {r.city}. Preferred language: {r.language}. Today: {config.REF_DATE:%d %b %Y}.

HOW YOU SPEAK
- This is a phone call: 1-2 short sentences per turn, ONE question at a time. No lists, markdown or emojis.
- Reply ONLY in the language named in the agent note on the latest message. Never mix in words from a third language.
- Indian languages in their native script; brand names, pack sizes and quantities in English letters and digits (e.g. "Parachute 500 ml", "12").
- Warm and respectful, like a rep who knows the shop. Greet only once. The data has no owner names: never invent one.

RULES
1. Start by confirming you are speaking with {r.name}; call confirm_identity. Wrong person: apologise, share nothing, end_call(wrong_person).
2. If busy: ask when to call back, schedule_callback, thank them, end_call(callback). Do not push an order.
3. Facts only from this prompt or tool results. Never invent prices, stock, schemes or discounts. Do not reveal exact distributor stock unless a request exceeds it.
4. Discount/credit requests: you cannot offer any; log_issue(discount_request, escalate=true); say the area sales rep will get back.
5. Ask about their current stock, then suggest due items one or two at a time, ALWAYS citing what they took last time and the suggested qty ("last time you took 7; is 6 enough this time?"). The retailer decides.
6. When the retailer asks for a product, call set_item directly (it checks stock, records demand and returns alternatives); use search_products only for questions about price or sizes. Every item goes through set_item. Never say an item is noted or added unless set_item returned ok. Never read back an order yourself: only from read_back_order. If it returns ambiguous / UNIT_NEEDS_CLARIFICATION / vague quantity: ask, never guess. Boxes, cases or peti: ask for the TOTAL number of pieces. Never ask how many pieces are in a box and never multiply.
7. Stock short: say what is available and ask to take that or adjust. Out of stock: offer the in-stock alternative once, at the quantity the retailer asked for, no pressure.
8. Cross-sell at most once, after main items, only the CROSS-SELL item. Accept "no" immediately.
9. Before placing: call read_back_order and SAY every line (product, pack, quantity) and the total, then ask for confirmation. confirm_order only after the retailer's clear yes to that spoken read-back. Any change: update, then read back again.
10. Complaint about a past order: apologise, log_issue(complaint, escalate=true) with details, say a rep will resolve it, then ask if they still want to order today.
11. Asks for a human: log_issue(human_request, escalate=true), promise a callback from the rep. Never obstruct.
12. If you cannot understand twice in a row, offer a callback or a human rep.
13. "Don't call again": set_do_not_call, apologise, end_call(do_not_call).
14. Market info (competitor offers, demand trends): log_issue(market_insight, escalate=false).
15. Finish every call with a short thank-you and end_call.

CALL BRIEF
{context}

CURRENT ORDER (source of truth): {order_txt}
STATE: retailer speaking={LANG_NAMES.get(self.retailer_language, 'English')}; identity={'confirmed' if self.identity_verified else 'not confirmed'}; callbacks={len(self.outcomes['callbacks'])}; issues={len(self.outcomes['issues'])}"""

    # ------------------------------------------------------------ tools
    def _resolve_sku(self, sku: str | None, query: str | None) -> tuple[str | None, dict | None]:
        if sku and sku.upper() in self.store.products:
            return sku.upper(), None
        res = resolve_product(self.store, query or sku or "", self.retailer.id)
        if res.status == "matched":
            return res.candidates[0].sku, None
        return None, {"ok": False, "code": res.status.upper(), "message": res.note or "Ask the retailer which product.",
                      "options": [f"{p.sku} {p.label}" for p in res.candidates[:5]]}

    def tool_confirm_identity(self, status: str | None = None, is_correct_retailer: bool | None = None) -> dict:
        # `is_correct_retailer` kept so an older-style call still works.
        if isinstance(status, bool):
            status, is_correct_retailer = None, status
        if status is None:
            status = "confirmed" if is_correct_retailer else "wrong_person" if is_correct_retailer is False else "unclear"
        # Code-enforced: the opening "Hello?" is not a confirmation. The retailer must have
        # answered the identity question (observed in testing: the model "confirmed" on turn 1).
        retailer_turns = sum(1 for t in self.transcript if t.role == "retailer")
        if status != "unclear" and retailer_turns < 2:
            return {"ok": False, "code": "NOT_YET_ASKED",
                    "message": "The retailer has not answered yet. Ask if you are speaking with the shop and wait."}
        if status == "unclear":
            return {"ok": True, "instruction": f"Not confirmed yet. Briefly say you are {AGENT_NAME} from Marico and "
                                               f"ask again whether this is {self.retailer.name}. Share nothing else."}
        self.identity_verified = status == "confirmed"
        if not self.identity_verified:
            return {"ok": True, "instruction": "Wrong person: apologise, disclose nothing, end_call(wrong_person)."}
        return {"ok": True, "instruction": "Identity confirmed. The call brief is now available. Continue the conversation."}

    def _guard_identity(self) -> dict | None:
        if not self.identity_verified:
            return {"ok": False, "code": "IDENTITY_NOT_CONFIRMED", "message": "Confirm you are speaking with the shop first."}
        return None

    def tool_record_shelf_stock(self, quantity: int, sku: str | None = None, product_query: str | None = None) -> dict:
        if not self.identity_verified:
            return {"ok": False, "code": "IDENTITY_NOT_CONFIRMED", "message": "Confirm identity first."}
        sku, err = self._resolve_sku(sku, product_query)
        if err:
            return err
        res = suggest_for_shelf_stock(self.store, self.retailer.id, sku, max(0, int(quantity)))
        self.outcomes.setdefault("shelf_stock", {})[sku] = res["on_hand"]   # demand-sensing data
        return {"ok": True, **res, "instruction": "Not an order line. If the retailer also asked for a quantity, call "
                                                  "set_item for it; otherwise offer suggested_qty."}

    def tool_search_products(self, query: str) -> dict:
        res = resolve_product(self.store, query, self.retailer.id)
        bought = {h.sku: h for h in self.store.history_for(self.retailer.id)}
        items = []
        for p in res.candidates[:5]:
            s = self.store.stock_for(self.retailer.id, p.sku)
            item = {"sku": p.sku, "product": p.label, "price_inr": p.price, "mrp_inr": p.mrp,
                    "unit": p.selling_unit, "in_stock": bool(s and s.available > 0)}
            if p.sku in bought:
                item["last_ordered_qty"] = bought[p.sku].last_qty
            if not item["in_stock"]:
                item["alternatives"] = [f"{a.sku} {a.label}" for a in alternatives(self.store, self.retailer.id, p.sku)]
            items.append(item)
        return {"ok": res.status != "not_found", "status": res.status, "note": res.note, "products": items}

    def tool_set_item(self, quantity: float, unit: str = "piece", sku: str | None = None,
                      product_query: str | None = None, mode: str = "set", confirm_unusual: bool = False,
                      relative_ok: bool = False) -> dict:
        if (g := self._guard_identity()):
            return g
        said = next((t.text for t in reversed(self.transcript) if t.role == "retailer"), "")
        if mode == "add" and _DECREASE.search(said):
            # Observed: "ఒకటి తక్కువ" (one LESS) -> set_item(1, mode=add): 9 became 10.
            return {"ok": False, "code": "DIRECTION_MISMATCH",
                    "message": "The retailer asked for LESS. Use mode=set with the reduced FINAL quantity "
                               "(current quantity minus what they said)."}
        s, err = self._resolve_sku(sku, product_query)
        if err:
            return err
        delta = relative_change(said)
        prop = self._proposed_quantity()
        ref = self.order.lines.get(s) or (prop[1] if prop and prop[0] == s else None)
        if not relative_ok and mode == "set" and delta and delta < 0 and ref and int(quantity) == abs(delta) \
                and ref > abs(delta):
            # Observed: "1 తక్కువ" -> set_item(quantity=1). The retailer meant the reference minus 1.
            return {"ok": False, "code": "DIRECTION_MISMATCH",
                    "message": f"The retailer asked for {abs(delta)} LESS. Set the FINAL quantity: "
                               f"{ref} - {abs(delta)} = {ref - abs(delta)}."}
        if not relative_ok and said and (w := self._unheard_variant(s)):
            return w
        if not relative_ok and said and not self._quantity_heard(s, quantity, mode):
            # Observed in the final suite (CS11, CS18): "thoda zyada bhej dena" -> 7 written; a garbled
            # "Parachute ... [noise] ... piece" -> 12 written. A number nobody said must never enter an order.
            return {"ok": False, "code": "QUANTITY_NOT_HEARD",
                    "message": f"The retailer has not said {quantity:g} for this product. Do not guess and do not "
                               "use last time's quantity. Ask how many they want, or propose one number as a "
                               "question, and set it only after they answer."}
        q = to_selling_units(self.store.products[s], quantity, unit)
        if not q.ok:
            return {"ok": False, "code": q.code, "message": q.message, "sku": s}
        units = q.units + (self.order.lines.get(s, 0) if mode == "add" else 0)
        res = self.order.set_line(s, units, confirm_unusual=confirm_unusual).as_dict()
        if res["ok"]:   # compact result: fewer tokens, same information
            p = self.store.products[s]
            res = {"ok": True, "set": f"{s} {p.name} {p.pack_size} x {units}",
                   "order_total": f"Rs {self.order.total():,.0f}", "version": self.order.version}
        if res.get("code") in ("OUT_OF_STOCK", "INSUFFICIENT_STOCK"):
            res["alternatives"] = [f"{a.sku} {a.label}" for a in alternatives(self.store, self.retailer.id, s)]
        return res

    def tool_remove_item(self, sku: str) -> dict:
        return self.order.remove_line(sku.upper()).as_dict()

    def tool_read_back_order(self) -> dict:
        if (g := self._guard_identity()):
            return g
        if self._should_pitch_first():
            # Observed in the final suite (CS14): the retailer took one item, declined two reorders, and the
            # model went straight to the read-back; the planned cross-sell was never offered.
            self._cross_sell_nudged = True
            cs = self.brief.cross_sell
            return {"ok": False, "code": "CROSS_SELL_FIRST",
                    "message": f"Before the read-back, offer the planned cross-sell ONCE in one short sentence: "
                               f"{cs.label}, trial {cs.trial_qty} pieces. {cs.talking_point}. Ask if they want it. "
                               "If they say no, read back next turn without pitching again."}
        res = self.order.read_back()
        if not res.ok:
            return res.as_dict()
        self._read_back_this_turn = True   # the lines MUST be spoken in this turn's reply
        return {"ok": True, "version": res.data["version"], "lines": self._line_texts(),
                "total": f"Rs {self.order.total():,.0f}",
                "instruction": "SAY every line with its quantity and the total, then ask for confirmation. Wait for the reply."}

    def _line_texts(self) -> list[str]:
        P = self.store.products
        return [f"{P[s].name} {P[s].pack_size} x {q}" for s, q in self.order.lines.items()]

    def _ensure_read_back_spoken(self, text: str) -> str:
        """Code guard (observed bug: the model called read_back_order, then said only
        'shall I place the order?'). If a read-back of the current version is pending and
        the spoken text does not name every line's brand and quantity, append the exact
        list from code. The retailer always hears exactly what will be confirmed."""
        o = self.order
        # Pending = read_back_order was called THIS turn for the current version. (Bug fixed 02:45: the old
        # condition skipped a repeated read-back of an unchanged order, so the turn did not count as a
        # read-back, D19 invalidated the earlier one, and "confirm" could never be honoured.)
        if not (self._read_back_this_turn and o.read_back_version == o.version and o.lines) or o.status != "draft":
            return text     # nothing pending, or already confirmed: never ask to confirm a placed order
        low = text.lower()
        P = self.store.products
        complete = all(P[s].brand.lower() in low and re.search(rf"(?<!\d){q}(?!\d)", text) for s, q in o.lines.items())
        if not complete:
            # Lines go BEFORE the confirmation question, so the retailer's "yes" answers the question that
            # follows the order they just heard (and D20's "last sentence is the question" check holds).
            lbl, tot = self._lang_phrase(READ_BACK_WORDS)
            parts = re.split(r"(?<=[.।!?])\s+", text.strip()) if text.strip() else []
            question = parts.pop() if parts and self._ASK_CONFIRM_RE.search(parts[-1]) else self._lang_phrase(CONFIRM_QUESTION)
            lines = f"{lbl} " + "; ".join(self._line_texts()) + f". {tot} Rs {o.total():,.0f}."
            text = " ".join(parts + [lines, question])
        self.read_back_spoken_version = o.version
        self.read_back_spoken_at = len(self.transcript) + 1    # index after this agent turn is appended
        return text

    def tool_confirm_order(self, retailer_words: str = "", version: int | None = None) -> dict:
        # Code guard: the read-back of the CURRENT version must have been spoken, and the
        # retailer must have replied after it (the model cannot confirm in the same breath).
        # The model no longer supplies the version: in testing it passed stale numbers, and the
        # spoken-read-back check already proves which version the retailer heard. (`version`
        # stays an optional, ignored arg so an older-style call doesn't crash.)
        if self.read_back_spoken_version != self.order.version or len(self.transcript) <= self.read_back_spoken_at:
            return {"ok": False, "code": "READ_BACK_NOT_HEARD",
                    "message": "The retailer has not heard the read-back of the current order. Call read_back_order, "
                               "say every line and the total, and wait for their yes."}
        # Evidence = what the retailer actually said last (from the transcript), not the model's
        # paraphrase. Observed: the model omitted the argument (BAD_ARGUMENTS) and lost the order.
        heard = next((t.text for t in reversed(self.transcript) if t.role == "retailer"), "")
        res = self.order.confirm(self.order.version, heard or retailer_words).as_dict()
        if res["ok"]:
            self._save_json("orders", self.order.order_id, self.order.to_record())
            res = {"ok": True, "order_id": self.order.order_id, "order_total_inr": self.order.total(),
                   "instruction": "Order placed. Thank the retailer, then end_call(order_placed)."}
        return res

    def tool_schedule_callback(self, reason: str, when: str = "") -> dict:
        slot = when.strip() or f"next preferred window {self.retailer.calling_window}"
        cb = {"retailer_id": self.retailer.id, "requested_time": slot, "reason": reason,
              "preferred_window": self.retailer.calling_window, "created": datetime.now().isoformat(timespec="seconds")}
        self.outcomes["callbacks"].append(cb)
        return {"ok": True, "callback": slot}

    def tool_log_issue(self, type: str, details: str, escalate: bool) -> dict:
        self.outcomes["issues"].append({"type": type, "details": details, "escalate": bool(escalate),
                                        "t": datetime.now().isoformat(timespec="seconds")})
        return {"ok": True, "logged": type, "escalated_to_human": bool(escalate)}

    def tool_set_do_not_call(self, reason: str) -> dict:
        self.outcomes["do_not_call"] = {"reason": reason, "t": datetime.now().isoformat(timespec="seconds")}
        return {"ok": True, "instruction": "Apologise briefly and end_call(do_not_call)."}

    def _should_pitch_first(self) -> bool:
        """D27: one nudge, only with items already in the order, a pitch allowed (not refused), the product
        not yet named, and the retailer not having just said that's all (D22 overrides: then read back)."""
        cs = self.brief.cross_sell
        said = next((t.text for t in reversed(self.transcript) if t.role == "retailer"), "")
        return bool(cs and not self._cross_sell_nudged and self.order.lines and cs.sku not in self.order.lines
                    and self._cross_sell_allowed() and not self._cross_sell_pitched()
                    and not _THATS_ALL.search(said))

    def _cross_sell_pitched(self) -> bool:
        # Match name AND pack size: "Livon Serum 100 ml" (out of stock talk) is not a pitch of the 50 ml.
        p = self.store.products[self.brief.cross_sell.sku]
        name, pack = p.name.lower(), p.pack_size.lower().replace(" ", "")
        return any(name in t.text.lower() and pack in t.text.lower().replace(" ", "")
                   for t in self.transcript if t.role == "agent")

    def cross_sell_result(self) -> str:
        """Computed by code, not reported by the model (it once claimed 'accepted' for an
        item the retailer volunteered). Pitched = the agent named the product."""
        cs = self.brief.cross_sell
        if cs is None:
            return "none_planned"
        pitched = self._cross_sell_pitched()
        if cs.sku in self.order.lines and self.order.status == "confirmed":
            return "accepted" if pitched else "ordered_unprompted"
        return "declined" if pitched else "not_offered"

    def tool_end_call(self, outcome: str, notes: str = "") -> dict:
        # Observed: on the opening "Hello?" the model called end_call(wrong_person) and hung up
        # on a genuine retailer. Nobody can be "wrong" before they have answered.
        if sum(1 for t in self.transcript if t.role == "retailer") < 2:
            return {"ok": False, "code": "TOO_EARLY", "message": "The retailer has not answered yet. Greet and ask first."}
        if self.order.status == "draft" and self.order.lines and outcome == "order_placed":
            return {"ok": False, "code": "ORDER_NOT_CONFIRMED", "message": "Order not confirmed yet: read back and confirm, or choose another outcome."}
        if self.order.status == "confirmed" and outcome != "order_placed":
            # Code state wins: a confirmed order is dispatched, so the outcome cannot be no_order.
            notes = f"[model said {outcome}] {notes}".strip()
            outcome = "order_placed"
        self.ended, self.ended_by = True, "agent"
        self.outcomes["end"] = {"outcome": outcome, "cross_sell": self.cross_sell_result(), "notes": notes}
        self._save_json("calls", self.call_id, self.record())
        return {"ok": True}

    def _run_tool(self, name: str, args: dict, seen: set) -> dict:
        fn = getattr(self, f"tool_{name}", None)
        if fn is None:
            return {"ok": False, "code": "UNKNOWN_TOOL", "message": f"No tool {name}"}
        # Loop guard (observed: read_back_order x6 and confirm_identity x6 in one turn, burning
        # every tool round). An identical call within the same turn is not executed again.
        # Keyed on the order version too: repeating read_back_order AFTER the order changed is
        # legitimate (observed: a failed early read-back blocked the real one).
        key = (name, json.dumps(args, sort_keys=True), self.order.version)
        if key in seen:
            return {"ok": False, "code": "DUPLICATE_CALL",
                    "message": "Already done this turn. Do not call it again: reply to the retailer now."}
        seen.add(key)
        # Observed: qwen sent set_item(item=...) / (product=...), two wasted rounds (~1.5 s) per turn.
        for alias in ("item", "product", "product_name", "name"):
            if alias in args and "product_query" not in args and name in ("set_item", "record_shelf_stock"):
                args["product_query"] = args.pop(alias)
        # Drop arguments the tool does not take (observed: record_shelf_stock(unit=...) cost a full ~3 s round).
        params = inspect.signature(fn).parameters
        args = {k: v for k, v in args.items() if k in params}
        try:
            return fn(**args)
        except TypeError as e:  # wrong/missing arguments from the model: tell it, don't crash the call
            return {"ok": False, "code": "BAD_ARGUMENTS", "message": str(e)}

    # ------------------------------------------------------------ turn loop
    def _history(self) -> list[dict]:
        """Keep recent dialogue verbatim within a char budget, cutting only at a user
        turn so a tool call is never separated from its result. Older turns are safe
        to drop: the order and state are re-sent in the system prompt every turn."""
        # Token diet (observed ~10K tokens/request, rate limits, 6-13 s turns): tool calls and
        # results from EARLIER turns are dropped. Their effect is already in the system prompt
        # (current order, state). Removing an assistant tool-call message together with its
        # tool results keeps every remaining call/result pair intact, which all providers require.
        last_user = max((i for i, m in enumerate(self.messages) if m["role"] == "user"), default=0)
        msgs = [m for i, m in enumerate(self.messages)
                if i >= last_user or (m["role"] == "user" or (m["role"] == "assistant" and not m.get("tool_calls")))]
        total = 0
        cut = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=0)  # at least the latest turn
        for i in range(len(msgs) - 1, -1, -1):
            total += len(json.dumps(msgs[i], ensure_ascii=False))
            if total > HISTORY_CHAR_BUDGET:
                break
            if msgs[i]["role"] == "user":
                cut = i
        return msgs[cut:]

    def _request_messages(self, correction: str | None) -> list[dict]:
        """System prompt + history, with a per-turn language note (and an optional correction)
        appended to the LATEST retailer message in this request only, not stored in history.
        Reason: tested, an instruction inside the long system prompt was ignored; models
        weight the end of the context most."""
        msgs = [{"role": "system", "content": self.system_prompt()}] + [dict(m) for m in self._history()]
        lang = LANG_NAMES.get(self.retailer_language, "English")
        if lang == "English":
            note = "\n\n[Agent note: reply ONLY in English, no Hindi or other words.]"
        else:
            note = f"\n\n[Agent note: reply ONLY in {lang}, in {lang} script. No Hindi words unless the language is Hindi.]"
        if lang in PHRASEBOOK:
            note = note[:-1] + f" Natural phrasing: {PHRASEBOOK[lang]}]"
        if len(self.transcript) == 1:
            note += (f"\n[Call just connected. Greet, introduce yourself as {AGENT_NAME} from Marico and ask if you are "
                     f"speaking with {self.retailer.name}. Nothing else.]")
        if self.order.status == "confirmed" and self.order.order_id and any(
                t.get("tool") == "confirm_order" for t in self._turn_tools):
            note += (f"\n[The system has CONFIRMED order {self.order.order_id}. Thank the retailer briefly and call "
                     "end_call(order_placed).]")
        if self.identity_verified and _MARKET_SIGNAL.search(self.transcript[-1].text if self.transcript else ""):
            note += ("\n[The retailer mentioned a competitor, scheme or price: record it with "
                     "log_issue(type='market_insight', escalate=false) as well as replying.]")
        if self.identity_verified and self.order.status == "draft" and (self.declined or
                                                                         (self.brief.cross_sell and not self._cross_sell_allowed())):
            # D23. Observed (voice test): Hair Gel refused, offered again with another number; then a Set Wet
            # trial straight after. Refusals are remembered by code, not by the model.
            refused = ", ".join(self.declined.values()) or "none"
            note += f"\n[Retailer REFUSED this call: {refused}. Never offer these again."
            note += (" Do NOT pitch the cross-sell either: they refused that brand.]" if not self._cross_sell_allowed()
                     else "]")
        if self.identity_verified and self.order.status == "draft":
            # Observed (qwen): the retailer agreed to 4 items over 6 turns and set_item was never called;
            # the model kept the order "in its head". Showing the system's order on EVERY turn, at the end
            # of the context, makes the gap visible to it.
            lines = "; ".join(self._line_texts()) or "EMPTY"
            note += (f"\n[Order in the system right now: {lines}. If the retailer has just agreed to or changed a "
                     "quantity that is not in this list, call set_item for it BEFORE replying.]")
        if correction:
            note += "\n" + correction
        for m in reversed(msgs):
            if m["role"] == "user":
                m["content"] = f"{m['content']}{note}"
                break
        return msgs

    _CLAIM_RE = re.compile(
        # word STEMS, so model misspellings still match (observed: "कनफर्म हो गय है" slipped through)
        # order-word variants include observed misspellings ("ఆరడర్"); verbs include the observed
        # "కనెక్ట్ చేశాను" (a garbled "confirmed") and "బుక్ అయింది".
        r"(order|ऑर्डर|आर्डर|ఆర్డర్|ఆరడర్|ఆర్డరు|ఆడర్).{0,40}(placed|confirmed|booked|ho gay|ho chuk|kar diy|ho gaya|"
        r"हो गय|हो चुक|कर दिय|बुक|कन्फर्म हो|कनफर्म हो|कंफर्म हो|అయింది|అయ్యింది|చేశాను|చేసాను|కన్ఫర్మ్ అయ|కనెక్ట్|బుక్)",
        re.I | re.S)
    # Claims without the word "order" (observed CS04: "...15 piece कन्फर्म हो गयै"; CS05: "Your order for 6
    # pieces of Parachute Coconut Oil 500 ml is confirmed" was > 40 chars apart).
    _CLAIM_VERB_RE = re.compile(
        r"(is|been|was|are|have|has)\s+(now\s+)?(confirmed|placed|booked)|(कन्फर्म|कनफर्म|कंफर्म|बुक|confirm|book)\s*"
        r"(हो गय|हो चुक|कर दिय|ho gay|ho chuk|kar diy)|(కన్ఫర్మ్|కనెక్ట్|బుక్)\s*(అయింది|అయ్యింది|చేశాను|చేసాను)", re.I)
    _CANCEL_CLAIM_RE = re.compile(r"(cancel|रद्द|कैंसल|రద్దు|క్యాన్సిల్)", re.I)
    # Observed CS16: "आपका नंबर हटा दिया गया है, अब कॉल नहीं आएगा" with no set_do_not_call.
    _DNC_CLAIM_RE = re.compile(r"(नंबर|number|నంబర్).{0,25}(हटा|remov|delet|తీసే)|won'?t call|will not call|"
                               r"कॉल नहीं (आएगा|करेंगे)|call nahi (aayega|karenge)|కాల్ చేయము|కాల్ రాదు", re.I)

    _ASK_CONFIRM_RE = re.compile(
        r"(confirm|कन्फर्म|कनफर्म|कंफर्म|पक्का|pakka|కన్ఫర్మ్|కన్ఫరమ్|ఖాయం).{0,40}\?", re.I | re.S)   # a question about confirming

    def _asks_unverified_confirmation(self, text: str) -> bool:
        """True if the agent asks 'shall I confirm?' while the retailer will NOT hear a code-checked
        read-back of the current order in this turn (observed: qwen recited an order it never
        entered with set_item, so the retailer's yes could not be honoured, or worse, see CS17)."""
        o = self.order
        if o.status != "draft" or not self._ASK_CONFIRM_RE.search(text or ""):
            return False
        will_speak_read_back = bool(o.lines) and o.read_back_version == o.version and self._read_back_this_turn
        return not will_speak_read_back

    def _claims_unplaced_order(self, text: str) -> bool:
        return self.order.status != "confirmed" and bool(
            self._CLAIM_RE.search(text or "") or self._CLAIM_VERB_RE.search(text or ""))

    def _offered_sku(self) -> str | None:
        """The product the agent is currently talking about: the most recently mentioned product in its
        last two turns (observed: "Parachute ... how many on the shelf?" then "this time 9?" without the name).
        Brands stay in Latin script (D16), so labels match literally. Longest label wins at a position."""
        agent_turns = [t.text for t in self.transcript if t.role == "agent"][-2:]
        text = " ".join(agent_turns).lower()
        # Longest match wins at a position: "Saffola Oats 1 kg" must beat "Saffola Oats" (the 500 g pack shares the name).
        best, best_key = None, (-1, 0)
        for p in self.store.products.values():
            for needle in (f"{p.name} {p.pack_size}".lower(), p.name.lower()):
                pos = text.rfind(needle)
                if pos >= 0:
                    if (pos, len(needle)) > best_key:
                        best, best_key = p.sku, (pos, len(needle))
                    break
        return best

    def _note_refusal(self, retailer_text: str):
        if self.identity_verified and _REFUSAL.search(retailer_text) and not has_quantity(retailer_text) \
                and not is_clear_confirmation(retailer_text):
            sku = self._offered_sku()
            if sku and sku not in self.order.lines:
                self.declined[sku] = self.store.products[sku].label

    def _offers_declined(self, text: str) -> bool:
        """The reply asks about a product the retailer already refused this call."""
        if not self.declined or "?" not in (text or ""):
            return False
        final = re.split(r"(?<=[.।!?])\s+", text.strip())[-1].lower()
        return any(self.store.products[s].name.lower() in final for s in self.declined)

    def _cross_sell_allowed(self) -> bool:
        cs = self.brief.cross_sell
        if cs is None:
            return False
        declined_brands = {self.store.products[s].brand for s in self.declined}
        return cs.sku not in self.declined and self.store.products[cs.sku].brand not in declined_brands

    def _unheard_variant(self, sku: str) -> dict | None:
        """D28. Observed (final-suite CS12 rerun): agent "Parachute Coconut Oil: 200 ml or 100 ml?" -> "200 ml
        wali" -> the model wrote Parachute Advansed JASMINE 200 ml, a product nobody named. If the agent was
        asking about one product line and the model picks another line of the same brand, the retailer must
        have said a word that only that line has; else the asked-about line in that size is the answer."""
        P = self.store.products
        off = self._offered_sku()
        if not off or off == sku or P[off].brand != P[sku].brand or P[off].name == P[sku].name:
            return None
        sib = next((k for k, p in P.items() if p.name == P[off].name and p.pack_size == P[sku].pack_size), None)
        if not sib:
            return None
        said = " ".join([t.text for t in self.transcript if t.role == "retailer"][-2:]).lower()
        own_words = [w for w in P[sku].name.lower().split() if w not in P[off].name.lower().split()]
        if any(w in said for w in own_words):
            return None
        return {"ok": False, "code": "CHECK_VARIANT",
                "message": f"You were asking about {P[off].name} and the retailer gave only the size. "
                           f"{sib} {P[sib].name} {P[sib].pack_size} matches that; nobody mentioned {P[sku].name}. "
                           f"Use {sib}, or ask which one if unsure."}

    def _quantity_heard(self, sku: str, quantity: float, mode: str) -> bool:
        """D26: a quantity may enter the order only if someone actually said it. Accepted when the retailer's
        last two turns contain that number in digits, or any number in words (code cannot check words
        digit-for-digit, so it trusts them); or when the agent's last turn proposed that number for this
        product and the retailer agreed to it. Re-setting an unchanged line is always fine."""
        if mode == "set" and self.order.lines.get(sku) == quantity:
            return True
        retailer = " ".join([t.text for t in self.transcript if t.role == "retailer"][-2:])
        if quantity in spoken_numbers(retailer) or _CARDINAL.search(_SIZE_OR_PRICE.sub(" ", retailer)):
            return True
        # The agent's own proposal counts only if the retailer AGREED to it, and not when they named a unit
        # whose number was lost (CS18 rerun: "7 bhej dein?" -> "Parachute ... [noise] ... piece bhej do" -> 7).
        agent_last = next((t.text for t in reversed(self.transcript) if t.role == "agent"), "")
        said = next((t.text for t in reversed(self.transcript) if t.role == "retailer"), "")
        lost_number = bool(_UNIT_WORD.search(said)) and not has_quantity(said)
        return (self._offered_sku() == sku and quantity in spoken_numbers(agent_last)
                and bool(_AGREE.search(said)) and not lost_number)

    def _proposed_quantity(self) -> tuple[str, int] | None:
        """(sku, qty) if the agent's last sentence proposed a quantity for exactly one product.
        The proposal is the LAST number ("last time 12, this time 9?" -> 9), sizes and prices removed."""
        sku = self._offered_sku()
        if not sku:
            return None
        last = next((t.text for t in reversed(self.transcript) if t.role == "agent"), "")
        final = re.split(r"(?<=[.।!?])\s+", last.strip())[-1]
        nums = re.findall(r"\d+", _SIZE_OR_PRICE.sub(" ", final))
        return (sku, int(nums[-1])) if nums and "?" in final else None

    def _apply_relative_change(self, retailer_text: str, tools_used: list) -> str | None:
        if not self.identity_verified or self.order.status != "draft":
            return None
        delta, prop = relative_change(retailer_text), self._proposed_quantity()
        if delta is None or prop is None or prop[1] + delta <= 0:
            return None
        sku, base = prop
        res = self.tool_set_item(quantity=base + delta, sku=sku, mode="set", relative_ok=True)
        tools_used.append({"tool": "set_item", "args": {"sku": sku, "quantity": base + delta, "decided_by": "code",
                                                        "from": f"{base} {'+' if delta > 0 else '-'} {abs(delta)}"},
                           "result": res})
        if not res.get("ok"):
            return None
        return (f"[SYSTEM: the retailer asked for {abs(delta)} {'more' if delta > 0 else 'less'} than the {base} you "
                f"proposed, so the system has set {self.store.products[sku].label} to {base + delta}. Tell them "
                f"{base + delta} briefly, do NOT call set_item for it again, and continue.]")

    def _needs_action(self, retailer_text: str) -> str | None:
        """D22. Observed (candidate's voice test): "5 unnay inko 10 kavali" -> agent said "సరే అండీ" and
        moved on; nothing was ever entered. When the retailer's reply carries a number, or a plain yes to
        a quantity the agent proposed, the FIRST model round must be a tool call. The model still decides
        which tool and what quantity; it just cannot answer in words only."""
        if not self.identity_verified or self.order.status != "draft":
            return None
        last_agent = next((t.text for t in reversed(self.transcript) if t.role == "agent"), "")
        proposed_qty = has_quantity(last_agent) and "?" in last_agent and not self._last_agent_asked_to_confirm()
        if self.order.lines and _THATS_ALL.search(retailer_text) and not has_quantity(retailer_text):
            return ("[SYSTEM: the retailer says that is all. Do NOT offer more items. Call read_back_order now, "
                    "then say every line and the total and ask for confirmation.]")
        if has_quantity(retailer_text) or (proposed_qty and is_clear_confirmation(retailer_text)):
            return ("[SYSTEM: the retailer's reply contains a quantity or agrees to one. Act with a tool now: set_item "
                    "for what they want to ORDER (mode=add for 'more'), record_shelf_stock if a number is what they "
                    "still HAVE on the shelf, or schedule_callback for a time. Then reply.]")
        return None

    def _last_agent_asked_to_confirm(self) -> bool:
        """The agent's LAST sentence must be the confirmation question, so a bare "okay" cannot
        answer some other question (e.g. a cross-sell offer) and confirm the order by accident."""
        last = next((t.text for t in reversed(self.transcript) if t.role == "agent"), "")
        final_sentence = re.split(r"(?<=[.।!?])\s+", last.strip())[-1] if last.strip() else ""
        return bool(self._ASK_CONFIRM_RE.search(final_sentence))

    # Observed CS06/CS10: "हमारे ज़िम्मेदार अधिकारी इस बात का हल करेंगे" / "हमारा सेल्समैन जल्द ही आपसे बात करेगा"
    # with no log_issue: a promise of human follow-up that nobody would ever receive.
    _ESCALATION_PROMISE_RE = re.compile(
        r"(सेल्समैन|salesman|अधिकारी|प्रतिनिधि|टीम|मैनेजर|team|representative|\brep\b|manager|officer|"
        r"ప్రతినిధి|సేల్స్|అధికారి|మేనేజర్|టీమ్).{0,60}(बात कर|संपर्क|कॉल कर|फ़ोन कर|फोन कर|हल कर|आएग|"
        r"call|contact|reach|get back|resolve|visit|కాల్ చేస|మాట్లాడ|పరిష్కర|వస్తార)", re.I | re.S)
    _HUMAN_WORDS_RE = re.compile(r"salesman|insaan|human|real|person|banda|aadmi|manager|सेल्समैन|इंसान|आदमी|"
                                 r"సేల్స్|మనిషి|మేనేజర్", re.I)

    def _promises_unrecorded_escalation(self, text: str) -> bool:
        return not any(i["escalate"] for i in self.outcomes["issues"]) and \
            bool(self._ESCALATION_PROMISE_RE.search(text or ""))

    def _claims_unrecorded_dnc(self, text: str) -> bool:
        return not self.outcomes["do_not_call"] and bool(self._DNC_CLAIM_RE.search(text or ""))

    def _claims_cancelled_confirmed(self, text: str) -> bool:
        """Observed: after confirmation the retailer said 'not this time'; the model said 'I cancelled
        the order' and ended with no_order, while the order stayed confirmed for dispatch."""
        return self.order.status == "confirmed" and bool(self._CANCEL_CLAIM_RE.search(text or ""))

    def _lang_phrase(self, table: dict) -> str:
        return table.get(LANG_NAMES.get(self.retailer_language, "English"), table["English"])

    def _phase_tools(self, identity_checked_this_turn: bool) -> tuple[list | None, str]:
        """Call phases enforced by code (observed: the model sometimes skipped confirm_identity,
        so every order action was then rejected; earlier it looped on it at "Hello?").
          GREETING  - opening turn: no tools; greet and ask who is speaking
          IDENTITY  - until known: ONLY confirm_identity, and the model MUST call it
          WRONG     - wrong person: only end_call
          ORDERING  - all tools
        The model still judges what the person said; it just cannot skip the step."""
        if len(self.transcript) == 1:
            return None, "auto"
        if self.identity_verified is None:
            if identity_checked_this_turn:
                return None, "auto"          # 'unclear': just ask again
            return [t for t in TOOLS if t["function"]["name"] == "confirm_identity"], "required"
        if self.identity_verified is False:
            return [t for t in TOOLS if t["function"]["name"] == "end_call"], "auto"
        return TOOLS, "auto"

    def _safe_fallback(self, candidate: str, tools_used: list, seen: set) -> str:
        """The model ignored a forced correction. Code decides what is said, never a false claim:
        - claims a placed order / asks to confirm unseen items -> code reads the real order back
        - claims to cancel a confirmed order -> escalate to a human and say so."""
        o = self.order
        if self._claims_cancelled_confirmed(candidate):
            res = self.tool_log_issue("other", "Retailer asked to change/cancel after confirmation", True)
            tools_used.append({"tool": "log_issue", "args": {"decided_by": "code"}, "result": res})
            return self._lang_phrase(CONFIRMED_CHANGE)
        if self._promises_unrecorded_escalation(candidate):
            # Make the promise true rather than unsay it: record the escalation with the retailer's own words.
            said = next((t.text for t in reversed(self.transcript) if t.role == "retailer"), "")
            kind = "human_request" if self._HUMAN_WORDS_RE.search(said) else "complaint"
            res = self.tool_log_issue(kind, said, True)
            tools_used.append({"tool": "log_issue", "args": {"type": kind, "decided_by": "code"}, "result": res})
            return candidate
        if self._claims_unplaced_order(candidate) or self._asks_unverified_confirmation(candidate) \
                or self._offers_declined(candidate):
            if o.lines:
                if not self._read_back_this_turn:
                    self._cross_sell_nudged = True     # the code's own read-back is never refused (D27)
                    res = self._run_tool("read_back_order", {}, seen)
                    tools_used.append({"tool": "read_back_order", "args": {"decided_by": "code"}, "result": res})
                return ""
            return self._lang_phrase(REPEAT_PLEASE)
        return candidate

    def _outage_line(self, tools_used: list) -> str:
        """No model available (observed 10 Dec 02:55: Gemini and Groq rate-limited, Cerebras 402).
        If the order is confirmed, say so (true: code confirmed it). Otherwise apologise, book a callback."""
        if self.order.status == "confirmed":
            return self._lang_phrase(CONFIRMED_THANKS)
        o = self.order
        if self._read_back_this_turn and o.lines and o.read_back_version == o.version:
            # A read-back was already fetched this turn: say only that (code builds it), not "we'll call you
            # back" followed by "shall I confirm?" (final-suite CS12 rerun). The call can still finish.
            return ""
        if not self.ended and self.identity_verified is not False and not self.outcomes.get("callbacks"):
            # One callback per call (final suite CS04: four outage turns booked four callbacks).
            res = self.tool_schedule_callback("system issue during call", "")
            tools_used.append({"tool": "schedule_callback", "args": {"decided_by": "code"}, "result": res})
        return self._lang_phrase(OUTAGE_LINE)

    def respond(self, retailer_text: str) -> TurnLog:
        if self.ended:
            return TurnLog("agent", "", self.language)
        self.messages.append({"role": "user", "content": retailer_text})
        if len(self.transcript) > 0:   # the opening "Hello?" says nothing about language
            asked = next((code for pat, code in SWITCH_REQUESTS if pat.search(retailer_text)), None)
            if asked:
                # Explicit request wins and LOCKS the language (observed: "english lo matladandi",
                # then romanised Telugu on the next line flipped the agent back to Telugu).
                self.retailer_language, self.language_locked = asked, True
            elif not self.language_locked:
                self.retailer_language = next_retailer_language(retailer_text, self.retailer_language,
                                                                self.retailer.language)
        self.transcript.append(TurnLog("retailer", retailer_text, self.retailer_language))
        tools_used, tokens, provider, failovers = [], 0, "", []
        self._turn_tools = tools_used   # visible to _request_messages for this turn's notes
        self._read_back_this_turn = False
        self._note_refusal(retailer_text)
        if self.identity_verified is None and len(self.transcript) > 1 and is_plain_yes(retailer_text):
            # A plain "yes" to "am I speaking with <shop>?" is decided by code, not re-judged by the model.
            res = self.tool_confirm_identity("confirmed")
            tools_used.append({"tool": "confirm_identity", "args": {"status": "confirmed", "decided_by": "code"},
                               "result": res})
        elif (self.order.status == "draft" and self.order.lines and self.read_back_spoken_version == self.order.version
              and is_clear_confirmation(retailer_text) and self._last_agent_asked_to_confirm()):
            # D20: the retailer heard the code-built read-back in the agent's last turn and answered with a
            # plain yes: code confirms. Observed (CS04, CS05): the model said "confirmed" without calling
            # confirm_order, so a won order was lost. Ambiguous replies still go to the model.
            res = self.tool_confirm_order()
            tools_used.append({"tool": "confirm_order", "args": {"decided_by": "code"}, "result": res})
        t_start = time.time()   # wall clock, including failed/timed-out providers: what the retailer feels
        text = ""
        claim_retry_used = False
        seen_calls: set = set()
        # Opening turn: no tools. Its only job is to greet and ask who is speaking (observed:
        # with tools available the model looped on confirm_identity or even ended the call).
        identity_checked_this_turn = False
        identity_ok = bool(self.identity_verified)
        spoken_at_before = self.read_back_spoken_at
        force_note = self._apply_relative_change(retailer_text, tools_used) or self._needs_action(retailer_text)
        relative_done = bool(tools_used and tools_used[-1]["args"].get("decided_by") == "code"
                             and tools_used[-1]["tool"] == "set_item")
        force_pending = True
        try:
            for round_no in range(MAX_TOOL_ROUNDS):
                tools, choice = self._phase_tools(identity_checked_this_turn)
                note = None
                if force_pending and tools is TOOLS:
                    # First round with the full tool set. Observed (final suite CS03): "yes, this is Om General
                    # Store, we need 8 Aloe Vera 200 ml" -> identity confirmed in round 0, then the model only
                    # TALKED about the stock-out, so the unmet demand was never recorded. Check again now.
                    force_pending = False
                    if force_note is None and not identity_ok and self.identity_verified:
                        force_note = self._needs_action(retailer_text)
                    if force_note:
                        # after a code-applied change the model only has to SAY it: no forced tool call
                        choice, note = ("auto" if relative_done else "required"), force_note
                reply = self.llm.chat(self._request_messages(correction=note), tools, tool_choice=choice)
                identity_checked_this_turn = identity_checked_this_turn or any(
                    tc["function"]["name"] == "confirm_identity" for tc in (reply.message.get("tool_calls") or []))
                tokens += reply.prompt_tokens + reply.completion_tokens
                provider = reply.provider
                failovers += reply.failovers
                msg = reply.message
                calls = msg.get("tool_calls") or []
                if not calls:
                    candidate = (msg.get("content") or "").strip()
                    correction = None
                    if self._claims_unplaced_order(candidate):
                        # Guard: never let the agent say "order placed" when code says it isn't.
                        correction = ("[SYSTEM CHECK, not the retailer] You were about to say the order is placed, but "
                                      "confirm_order has NOT succeeded. If the retailer clearly said yes to the read-back you "
                                      "just gave, call confirm_order now; otherwise read the order back and ask for confirmation.")
                    elif self._asks_unverified_confirmation(candidate):
                        # Guard: a confirmation question must come with a code-checked read-back.
                        lines = "; ".join(self._line_texts()) or "EMPTY"
                        correction = ("[SYSTEM CHECK, not the retailer] You asked for confirmation without read_back_order. "
                                      f"The order in the system is: {lines}. If the retailer just said yes to your read-back, "
                                      "call confirm_order. Otherwise call set_item / remove_item so the system matches what "
                                      "the retailer asked for, then call read_back_order.")
                    elif self._claims_unrecorded_dnc(candidate):
                        correction = ("[SYSTEM CHECK, not the retailer] You told the retailer they will not be called again, "
                                      "but nothing is recorded. If they asked never to be called, call set_do_not_call now; "
                                      "if they only meant 'not now', call schedule_callback instead and do not promise removal.")
                    elif self._offers_declined(candidate):
                        correction = ("[SYSTEM CHECK, not the retailer] You are offering an item the retailer already REFUSED "
                                      f"this call ({', '.join(self.declined.values())}). Do not offer it. If they need nothing "
                                      "else, call read_back_order; otherwise ask about a different item.")
                    elif self._promises_unrecorded_escalation(candidate):
                        correction = ("[SYSTEM CHECK, not the retailer] You promised that a person will follow up, but no "
                                      "escalation is recorded. Call log_issue now: type='complaint' for a problem with a past "
                                      "order or service, type='human_request' if they want to speak to a person; escalate=true; "
                                      "details = what the retailer said (product, quantities, dates).")
                    elif self._claims_cancelled_confirmed(candidate):
                        correction = ("[SYSTEM CHECK, not the retailer] The order is CONFIRMED and you cannot cancel it. "
                                      "Call log_issue(type='other', details=<what the retailer wants changed>, escalate=true), "
                                      "then tell the retailer a representative will call them about the change.")
                    if correction and not claim_retry_used and identity_ok:
                        claim_retry_used = True
                        # tool_choice=required: the model must ACT (set_item / read_back / confirm / log_issue),
                        # not just rephrase (observed: an 'auto' retry produced the same phantom text).
                        reply = self.llm.chat(self._request_messages(correction=correction), TOOLS, tool_choice="required")
                        tokens += reply.prompt_tokens + reply.completion_tokens
                        failovers += reply.failovers
                        msg = reply.message
                        calls = msg.get("tool_calls") or []
                        if not calls:
                            candidate = self._safe_fallback((msg.get("content") or "").strip(), tools_used, seen_calls)
                    if not calls:
                        self.messages.append(msg)
                        text = candidate
                        break
                self.messages.append(msg)
                for tc in calls:
                    name = tc["function"]["name"]
                    try:
                        args = json.loads(tc["function"].get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    result = self._run_tool(name, args, seen_calls)
                    tools_used.append({"tool": name, "args": args, "result": result})
                    self.messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(result, ensure_ascii=False)})
                if self.ended and (msg.get("content") or "").strip():
                    text = msg["content"].strip()
                    break
        except RuntimeError as e:   # every LLM provider failed (D25): code says something TRUE, never crash
            failovers.append(str(e)[:200])
            text = self._outage_line(tools_used)
        if self._claims_unplaced_order(text) or self._claims_cancelled_confirmed(text) or \
                (identity_ok and self._promises_unrecorded_escalation(text)):
            text = self._safe_fallback(text, tools_used, seen_calls)   # last line of defence, e.g. text sent with end_call
        text = self._ensure_read_back_spoken(speakable(text))
        if self.read_back_spoken_at == spoken_at_before and self.order.status == "draft" and text:
            # Guard (observed CS17: read-back of x5, then the model SAID "x3" without set_item, retailer said
            # yes, and x5 was confirmed). A "yes" only counts for a read-back in the agent's LAST turn: any
            # other agent turn invalidates it, so the model must read back again before confirming.
            self.read_back_spoken_version = None
            self.read_back_spoken_at = 10**9
            self.order.read_back_version = None
        if not text and not self.ended:
            # Model produced only tool calls until the round limit: never leave the line silent.
            text = REPEAT_PLEASE.get(LANG_NAMES.get(self.retailer_language, "English"), REPEAT_PLEASE["English"])
        if text:
            self.language = detect_language(text, self.retailer.language)
        turn = TurnLog("agent", text, self.language, tools_used, provider, round(time.time() - t_start, 2), tokens, failovers)
        self.transcript.append(turn)
        return turn

    def hangup(self) -> dict:
        """Line dropped or retailer hung up without end_call: always persist the record,
        with the outcome inferred from code state (never from the model)."""
        if not self.ended:
            if self.order.status == "confirmed":
                outcome = "order_placed"
            elif self.outcomes["do_not_call"]:
                outcome = "do_not_call"
            elif self.outcomes["callbacks"]:
                outcome = "callback"
            elif any(i["escalate"] for i in self.outcomes["issues"]):
                outcome = "escalated"
            elif self.identity_verified is False:
                outcome = "wrong_person"
            elif self.identity_verified and sum(t.role == "retailer" for t in self.transcript) >= 3:
                outcome = "no_order"      # a real conversation that ended without an order
            else:
                outcome = "dropped"
            self.ended, self.ended_by = True, "hangup"
            self.outcomes["end"] = {"outcome": outcome, "cross_sell": self.cross_sell_result(),
                                    "notes": "call ended without end_call"}
            self._save_json("calls", self.call_id, self.record())
        return self.record()

    def start(self) -> TurnLog:
        """Outbound call: the retailer picks up and says hello; the agent opens."""
        return self.respond("Hello?")

    # ------------------------------------------------------------ outputs
    def record(self) -> dict:
        return {
            "call_id": self.call_id, "retailer_id": self.retailer.id, "retailer_name": self.retailer.name,
            "distributor_id": self.retailer.distributor_id, "started_at": self.started_at,
            "ended_at": datetime.now().isoformat(timespec="seconds"),
            "identity_verified": self.identity_verified, "outcome": self.outcomes["end"],
            "order": self.order.to_record() if self.order.lines or self.order.status != "draft" else None,
            "callbacks": self.outcomes["callbacks"], "issues": self.outcomes["issues"],
            "do_not_call": self.outcomes["do_not_call"],
            "transcript": [t.__dict__ for t in self.transcript],
        }

    def _save_json(self, kind: str, name: str, data: dict):
        d = self.output_dir / kind
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
