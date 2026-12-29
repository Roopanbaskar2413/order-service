"""The AI model plug-ins. A plug-in is one function: prompt in, text out.

To add another model, write the function and put it in PROVIDERS.
"""

import json
import os
import time
import urllib.error
import urllib.request


class ModelError(Exception):
    pass


def _post(url: str, body: dict, headers: dict) -> dict:
    # A git hook sets these low, so a slow model never holds up a push for long.
    tries = int(os.environ.get("SCRIBE_TRIES") or 3)
    timeout = int(os.environ.get("SCRIBE_TIMEOUT") or 120)
    data = json.dumps(body).encode()
    for attempt in range(1, tries + 1):
        request = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json", **headers}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # Busy or rate limited: wait and try again. Anything else is final.
            if error.code not in (429, 500, 503) or attempt == tries:
                raise ModelError(f"model answered HTTP {error.code}") from None
        except (OSError, ValueError) as error:
            if attempt == tries:
                raise ModelError(f"model not reachable: {type(error).__name__}") from None
        time.sleep(20 * attempt)
    raise ModelError("model not reachable")


def gemini(prompt: str) -> str:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise ModelError("GEMINI_API_KEY is not set")
    model = os.environ.get("SCRIBE_GEMINI_MODEL") or "gemini-3.6-flash"
    answer = _post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
        {"x-goog-api-key": key},
    )
    try:
        parts = answer["candidates"][0]["content"]["parts"]
        return "".join(part.get("text", "") for part in parts)
    except (KeyError, IndexError, TypeError):
        raise ModelError("Gemini returned no text") from None


def ollama(prompt: str) -> str:
    url = os.environ.get("OLLAMA_URL")
    if not url:
        raise ModelError("OLLAMA_URL is not set")
    answer = _post(
        url.rstrip("/") + "/api/generate",
        {
            "model": os.environ.get("SCRIBE_OLLAMA_MODEL") or "llama3.2",
            "prompt": prompt,
            "stream": False,
            "format": "json",
            # Ollama's default context is small and silently cuts long prompts.
            "options": {"num_ctx": min(max(len(prompt) // 3 + 4096, 8192), 32768), "temperature": 0},
        },
        {},
    )
    if not answer.get("response"):
        raise ModelError("Ollama returned no text")
    return answer["response"]


def ollama_installed(url: str) -> list[str]:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=10) as response:
            return [m["name"] for m in json.load(response).get("models", [])]
    except (OSError, ValueError, KeyError, TypeError):
        return []


PROVIDERS = {"gemini": gemini, "ollama": ollama}

# What a person is told before their code is sent: the name, and anything to know first.
# A new outside service goes here too. LOCAL ones keep the code on the machine.
NAMES = {
    "gemini": ("Google's Gemini API", "With a free Gemini key, Google may use and read what is sent."),
}
LOCAL = {"ollama"}


def chosen() -> list[str]:
    names = (os.environ.get("SCRIBE_MODELS") or "gemini,ollama").split(",")
    return [n.strip() for n in names if n.strip()]


def notice() -> str:
    """Say where the code will go, naming whichever AI is set up."""
    outside = [n for n in chosen() if n not in LOCAL]
    if not outside:
        return "Scribe will send this repo's code to a model on this machine."
    labels = [NAMES.get(n, (n, ""))[0] for n in outside]
    lines = [f"Scribe will send this repo's code to an outside AI service ({', '.join(labels)}, "
             "with your own key)."]
    lines += [NAMES[n][1] for n in outside if NAMES.get(n, ("", ""))[1]]
    return "\n".join(lines)


def ask(prompt: str) -> str:
    """Try each configured model in turn and return the first answer."""
    errors = []
    for name in chosen():
        if name not in PROVIDERS:
            errors.append(f"{name}: unknown model")
            continue
        try:
            return PROVIDERS[name](prompt)
        except ModelError as error:
            errors.append(f"{name}: {error}")
    raise ModelError("; ".join(errors))
