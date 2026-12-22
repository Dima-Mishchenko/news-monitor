from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


def parse_api_keys(*raw_values: str) -> list[str]:
    """Parse Gemini API keys from JSON arrays, comma/semicolon/newline lists, or single values."""
    keys: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        cleaned = candidate.strip().strip('"').strip("'")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)

    for raw in raw_values:
        if not raw or not raw.strip():
            continue
        text = raw.strip()
        # Handle JSON array format: ["key1", "key2"]
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, str):
                            _add(item)
                    continue
            except json.JSONDecodeError:
                pass
        # Handle comma / semicolon / newline separated values
        for chunk in text.replace("\n", ",").replace(";", ",").split(","):
            _add(chunk)

    return keys


def _mask_key(key: str) -> str:
    if len(key) <= 12:
        return "***"
    return f"{key[:8]}...{key[-4:]}"


class GeminiRotator:
    """
    Tries an array of Gemini API keys one by one, automatically rotating on
    429 (rate-limit/quota), 400/401/403 (invalid/disabled key), or transient errors.
    Tracks failed keys for the remainder of the run so healthy keys are tried first.
    """

    def __init__(self, api_keys: list[str], model: str = "gemini-2.5-flash") -> None:
        self.api_keys = list(api_keys)
        self.model = model
        self._disabled_indices: set[int] = set()
        self._active_index: int = 0

    @property
    def enabled(self) -> bool:
        return len(self.api_keys) > 0

    def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.1,
        max_output_tokens: int = 350,
        json_mode: bool = False,
        timeout: int = 20,
    ) -> str | None:
        if not self.api_keys:
            return None

        n = len(self.api_keys)
        # Start from last known working key, then cycle through the rest
        order = [(self._active_index + offset) % n for offset in range(n)]
        order = [idx for idx in order if idx not in self._disabled_indices]
        if not order:
            return None

        gen_cfg: dict = {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": gen_cfg,
            }
        ).encode("utf-8")

        for idx in order:
            key = self.api_keys[idx]
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{urllib.parse.quote(self.model)}:generateContent?key={urllib.parse.quote(key)}"
            )
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                text = (
                    body.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                    .strip()
                )
                if text:
                    self._active_index = idx
                    return text
            except urllib.error.HTTPError as exc:
                code = exc.code
                # Permanently skip bad/quota-exhausted keys for the rest of this run
                if code in {400, 401, 403, 429}:
                    self._disabled_indices.add(idx)
                print(f"[gemini] Key #{idx + 1} ({_mask_key(key)}) HTTP {code}; trying next key...")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError) as exc:
                print(f"[gemini] Key #{idx + 1} ({_mask_key(key)}) error ({exc}); trying next key...")

        print("[gemini] All configured Gemini API keys failed or hit quota; falling back to rules.")
        return None
