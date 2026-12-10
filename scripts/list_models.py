"""List the models each configured provider exposes to your key (keys are never printed)."""
import os
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
for name in ["GEMINI", "CEREBRAS", "GROQ"]:
    key, url = os.getenv(f"{name}_API_KEY", "").strip(), os.getenv(f"{name}_BASE_URL", "").strip()
    if not key:
        print(f"== {name}: no key set"); continue
    try:
        ids = sorted(m.id for m in OpenAI(api_key=key, base_url=url, timeout=20).models.list())
        print(f"== {name}: {len(ids)} models"); print("  " + "\n  ".join(ids))
    except Exception as e:
        print(f"== {name}: ERROR {type(e).__name__}: {str(e)[:200]}")
print("SARVAM key set:", bool(os.getenv("SARVAM_API_KEY", "").strip()))
