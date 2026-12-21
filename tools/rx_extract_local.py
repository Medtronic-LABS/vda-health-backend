"""Read prescription photos with a LOCAL model through Ollama (e.g. MedGemma), for comparison with Gemini.

Same prompt as tools/rx_extract.py, temperature 0, JSON output; one result file per card, same format, so
docs/analysis/prescription-test/scripts/compare.py scores it like the Gemini runs. Nothing leaves this machine.

python3 rx_extract_local.py <ollama model, e.g. medgemma:4b> <masked dir> <runs dir> [run tag]
(Ollama must be running: OLLAMA_HOST=127.0.0.1:11434 ollama serve)
"""
import base64
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rx_extract import PROMPT  # noqa: E402

HOST = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
_S = {"type": ["string", "null"]}
SCHEMA = {   # structured output: small local models otherwise loop and never close the JSON
    "type": "object", "required": ["medicines"],
    "properties": {
        "date_on_card": _S, "diagnosis": _S,
        "medicines": {"type": "array", "maxItems": 15, "items": {"type": "object", "required": ["written", "name"], "properties": {
            "written": {"type": "string"}, "name": {"type": "string"}, "form": _S, "strength": _S, "pattern": _S,
            "frequency": _S, "timing": _S, "duration": _S, "as_needed": {"type": "boolean"}, "status": _S}}},
        "other": {"type": "array", "maxItems": 15, "items": {"type": "object", "properties": {"type": _S, "text": _S}}}}}


def call(model: str, image: bytes) -> tuple[dict, dict]:
    body = {"model": model, "stream": False, "format": SCHEMA,
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2500, "repeat_penalty": 1.1},
            "messages": [{"role": "user", "content": PROMPT, "images": [base64.b64encode(image).decode()]}]}
    req = urllib.request.Request(f"http://{HOST}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.load(r)
    text = d["message"]["content"]
    if os.environ.get("SHOW_RAW"):
        print("RAW START:", text[:500].replace("\n", " "))
    usage = {"promptTokenCount": d.get("prompt_eval_count"), "candidatesTokenCount": d.get("eval_count"),
             "totalTokenCount": (d.get("prompt_eval_count") or 0) + (d.get("eval_count") or 0)}
    return json.loads(text[text.find("{"): text.rfind("}") + 1]), usage


def main(model, masked_dir, out_dir, tag=""):
    out = os.path.join(out_dir, "local-" + model.replace(":", "-") + tag)
    os.makedirs(out, exist_ok=True)
    for f in sorted(x for x in os.listdir(masked_dir) if x.startswith("card") and x.endswith(".jpg")):
        target = os.path.join(out, f.replace(".jpg", ".json"))
        if os.path.exists(target) and "error" not in json.load(open(target)).get("_meta", {}):
            continue
        t = time.time()
        try:
            result, usage = call(model, open(os.path.join(masked_dir, f), "rb").read())
            result.setdefault("medicines", result.pop("lines", []) if isinstance(result.get("lines"), list) else [])
            result["_meta"] = {"model": model, "local": True, "seconds": round(time.time() - t, 1), "usage": usage}
        except Exception as e:  # keep going; the failure is recorded
            result = {"_meta": {"model": model, "error": f"{type(e).__name__}: {e}"[:300]}}
        json.dump(result, open(target, "w"), indent=1, ensure_ascii=False)
        print(model, f, result["_meta"].get("seconds"), result["_meta"].get("error", ""), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:5])
