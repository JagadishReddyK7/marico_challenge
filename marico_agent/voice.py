"""Sarvam AI speech-to-text and text-to-speech (REST). Keys stay server-side.

Why Sarvam (DECISIONS D3): built for Indian languages and code-mixed speech. Above all,
STT auto-detects the spoken language and returns it, which is what makes a live
Hindi -> English switch work. A browser recogniser is locked to one language.

API facts (docs.sarvam.ai, read 10 Dec 2026):
  STT  POST /speech-to-text   multipart: file, model=saaras:v4, language_code=unknown (auto)
       -> {transcript, language_code, language_probability}. Max 30 s per request.
  TTS  POST /text-to-speech   json: text (<=2500 chars), language_code, model, speaker
       -> {audios: [base64 wav]}. 11 languages; NO Assamese (as-IN).
"""
from __future__ import annotations

import base64
import os

import httpx
from dotenv import load_dotenv

from . import config

load_dotenv(config.ROOT / ".env")

BASE = "https://api.sarvam.ai"
STT_MODEL = os.getenv("SARVAM_STT_MODEL", "saaras:v4")
TTS_MODEL = os.getenv("SARVAM_TTS_MODEL", "bulbul:v3")
TTS_SPEAKER = os.getenv("SARVAM_TTS_SPEAKER", "shubh")   # male voice to match the persona "Ravi"
TTS_LANGS = {"bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN", "mr-IN", "od-IN", "pa-IN", "ta-IN", "te-IN"}
# Assamese has no TTS voice. It uses the Bengali script, so the Bengali voice is the closest
# fallback; the native text is still shown on screen. A documented gap, not a hidden one.
TTS_FALLBACK = {"as-IN": "bn-IN"}


def _key() -> str:
    k = os.getenv("SARVAM_API_KEY", "").split("#")[0].strip()
    if not k:
        raise RuntimeError("SARVAM_API_KEY not set")
    return k


def available() -> bool:
    return bool(os.getenv("SARVAM_API_KEY", "").split("#")[0].strip())


def stt(audio: bytes, filename: str = "audio.webm", language_code: str | None = None) -> dict:
    """Transcribe one utterance. language_code=None -> auto-detect (needed for language switches)."""
    data = {"model": STT_MODEL, "mode": "transcribe", "language_code": language_code or "unknown",
            # Brand names help recognition of code-mixed trade talk.
            "keyterms": '["Marico","Parachute","Saffola","Livon","Set Wet","Nihar","Advansed"]'}
    r = httpx.post(f"{BASE}/speech-to-text", headers={"api-subscription-key": _key()},
                   data=data, files={"file": (filename, audio)}, timeout=30)
    r.raise_for_status()
    j = r.json()
    return {"transcript": (j.get("transcript") or "").strip(), "language_code": j.get("language_code"),
            "language_probability": j.get("language_probability")}


def tts(text: str, language_code: str) -> dict:
    """Synthesize speech. Returns {"audio_b64": wav base64, "language_code": voice language used}."""
    lang = TTS_FALLBACK.get(language_code, language_code)
    if lang not in TTS_LANGS:
        lang = "en-IN"
    body = {"text": text[:2500], "language_code": lang, "model": TTS_MODEL, "speaker": TTS_SPEAKER,
            "pace": 1.05, "enable_preprocessing": True}
    r = httpx.post(f"{BASE}/text-to-speech", headers={"api-subscription-key": _key()}, json=body, timeout=30)
    r.raise_for_status()
    return {"audio_b64": r.json()["audios"][0], "language_code": lang}


if __name__ == "__main__":   # smoke test: python -m marico_agent.voice
    out = tts("नमस्ते जी, मैं Marico से Ravi बोल रहा हूँ।", "hi-IN")
    wav = base64.b64decode(out["audio_b64"])
    (config.OUTPUT_DIR / "tts_test.wav").parent.mkdir(parents=True, exist_ok=True)
    (config.OUTPUT_DIR / "tts_test.wav").write_bytes(wav)
    print("TTS ok:", len(wav), "bytes ->", config.OUTPUT_DIR / "tts_test.wav")
    print("STT round-trip:", stt(wav, "tts_test.wav"))
