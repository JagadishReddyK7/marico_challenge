"""One tiny tool-calling request per candidate model: free-tier access, tool use, latency."""
import json, os, sys, time
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
TOOLS = [{"type": "function", "function": {
    "name": "set_order_line",
    "description": "Set the final quantity of a product in the order.",
    "parameters": {"type": "object", "properties": {
        "product_query": {"type": "string", "description": "Product in English, e.g. 'parachute coconut oil 500 ml'"},
        "quantity": {"type": "number"}, "unit": {"type": "string", "description": "piece, box, dozen, litre..."}},
        "required": ["product_query", "quantity", "unit"]}}}]
MSGS = [{"role": "system", "content": "You are a sales agent taking orders from an Indian retailer. Use tools to record order lines."},
        {"role": "user", "content": "Parachute 500 ml ke 15 piece aur Saffola Gold ke 2 peti bhej dijiye."}]
CANDIDATES = {
    "GEMINI": sys.argv[1].split(",") if len(sys.argv) > 1 else [],
    "CEREBRAS": ["gpt-oss-120b", "qwen-3.8-27b"],
    "GROQ": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
}
for prov, models in CANDIDATES.items():
    c = OpenAI(api_key=os.getenv(f"{prov}_API_KEY"), base_url=os.getenv(f"{prov}_BASE_URL"), timeout=60, max_retries=0)
    for m in models:
        t = time.time()
        try:
            r = c.chat.completions.create(model=m, messages=MSGS, tools=TOOLS, tool_choice="auto")
            msg = r.choices[0].message
            calls = [(tc.function.name, json.loads(tc.function.arguments)) for tc in (msg.tool_calls or [])]
            u = r.usage
            print(f"OK   {prov:8} {m:28} {time.time()-t:5.1f}s tokens={u.prompt_tokens}+{u.completion_tokens} calls={calls} text={str(msg.content)[:80]!r}")
        except Exception as e:
            print(f"FAIL {prov:8} {m:28} {time.time()-t:5.1f}s {type(e).__name__}: {str(e)[:160]}")
