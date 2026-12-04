"""Local Ollama adapter. Its output remains untrusted until validation."""
import json
import urllib.request


MODEL = "qwen2.5:14b"


def ask_local_model(prompt, timeout=45):
    request = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=json.dumps({"model": MODEL, "prompt": prompt, "stream": False,
                         "format": "json", "options": {"temperature": 0, "seed": 20261126}}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"Local model HTTP {response.status}")
        payload = json.load(response)
    return json.loads(payload["response"])
