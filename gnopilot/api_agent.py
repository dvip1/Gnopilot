"""A minimal ACP agent that chats with an API provider: Anthropic, or any OpenAI-compatible service.

The launcher starts it like any other agent, with only the provider's id as an argument. It reads
the provider's address and models from settings.ini and its key from the keyring when it sends a
request, so the key never appears in argv, the environment, settings or the protocol stream.
It answers in text and runs no tools.
"""
import http.client
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid

from . import const, credentials
from .settings import Settings, is_loopback

# Started as `python -P -c BOOT <package root> <provider id>`, so it needs no PYTHONPATH
# and never imports untrusted modules from the current working directory.
BOOT = ("import sys; sys.path[:] = [sys.argv[1], *(p for p in sys.path if p)]; "
        "from gnopilot.api_agent import main; main(sys.argv[2])")
PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
MAX_SSE_LINE = 1 << 20


def command(ident):
    return (sys.executable, "-P", "-c", BOOT, PACKAGE_ROOT, ident)


class ProviderError(Exception):
    """A message that is safe to show: it never contains the key or a full response body."""


def status_message(status, detail=""):
    if status in (401, 403):
        return "The provider refused the API key. Replace it in Preferences → API Providers."
    if status in (301, 302, 303, 307, 308):
        return "The provider redirected the request. Redirects are not followed with an API key."
    if status == 429:
        return "The provider is rate limiting requests. Try again shortly."
    if status == 404:
        return "The provider doesn't know this model or address. Check them in Preferences."
    return f"Provider error {status}. {detail[:200]}".strip()


def content_blocks(prompt, kind):
    """ACP prompt blocks as provider content: text, small text files inline, images."""
    blocks = []
    for block in prompt:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            blocks.append({"type": "text", "text": block["text"]})
        elif block.get("type") == "resource_link" and isinstance(block.get("uri"), str):
            blocks.append({"type": "text", "text": linked_file(block["uri"])})
        elif block.get("type") == "image" and isinstance(block.get("data"), str):
            mime = block.get("mimeType", "image/png")
            if kind == "anthropic":
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime,
                                                           "data": block["data"]}})
            else:
                blocks.append({"type": "image_url",
                               "image_url": {"url": f"data:{mime};base64,{block['data']}"}})
    return blocks


def linked_file(uri):
    if not uri.startswith("file://"):
        return f"Attached resource: {uri}"
    path = Path(urllib.request.url2pathname(uri.removeprefix("file://")))
    try:
        with path.open("rb") as handle:
            raw = handle.read(512 * 1024 + 1)
        truncated = len(raw) > 512 * 1024
        text = raw[:512 * 1024].decode("utf-8", "replace" if truncated else "strict")
    except (OSError, UnicodeDecodeError):
        return f"Attached file path: {path}"
    return f"Attached file {path}:\n```\n{text}\n```"


def anthropic_max_tokens(model):
    if model.startswith(("claude-3-opus", "claude-3-sonnet", "claude-3-haiku")):
        return 4096
    if model.startswith("claude-3-5"):
        return 8192
    return const.PROVIDER_MAX_TOKENS


class CancelSignal(threading.Event):
    """A threading.Event that can also close active network handles immediately on cancel."""
    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._closers = []

    def add_closer(self, close):
        with self._lock:
            if self.is_set():
                immediate = True
            else:
                self._closers.append(close)
                immediate = False
        if immediate:
            try:
                close()
            except Exception:
                pass

    def remove_closer(self, close):
        with self._lock:
            try:
                self._closers.remove(close)
            except ValueError:
                pass

    def set(self):
        with self._lock:
            closers = list(self._closers)
            self._closers.clear()
            super().set()
        for close in closers:
            try:
                close()
            except Exception:
                pass


def _register_closer(cancelled, close):
    if hasattr(cancelled, "add_closer"):
        cancelled.add_closer(close)


def _unregister_closer(cancelled, close):
    if hasattr(cancelled, "remove_closer"):
        cancelled.remove_closer(close)


def stream_anthropic(provider, key, model, system, history, cancelled):
    try:
        import anthropic
        import httpx
    except ImportError:
        raise ProviderError("Install the Anthropic Python SDK (python3-anthropic or pip install anthropic).")
    http_client = httpx.Client(follow_redirects=False, timeout=const.PROVIDER_TIMEOUT)
    _register_closer(cancelled, http_client.close)
    client = anthropic.Anthropic(api_key=key, base_url=provider.base_url,
                                 timeout=const.PROVIDER_TIMEOUT, max_retries=2,
                                 http_client=http_client)
    request = dict(model=model, max_tokens=anthropic_max_tokens(model), messages=history)
    if system:
        request["system"] = system
    if model in const.ANTHROPIC_FALLBACK_MODELS:
        stream = client.beta.messages.stream(betas=[const.ANTHROPIC_FALLBACK_BETA], fallbacks="default",
                                             **request)
    else:
        stream = client.messages.stream(**request)
    try:
        with stream as events:
            for text in events.text_stream:
                if cancelled.is_set():
                    return
                yield text
            if events.get_final_message().stop_reason == "refusal":
                yield "\n\n_The model declined this request._"
    except anthropic.AuthenticationError:
        raise ProviderError(status_message(401))
    except anthropic.PermissionDeniedError:
        raise ProviderError(status_message(403))
    except anthropic.RateLimitError:
        raise ProviderError(status_message(429))
    except anthropic.APIStatusError as error:
        raise ProviderError(status_message(error.status_code, error.message))
    except (anthropic.APIConnectionError, httpx.HTTPError, OSError):
        if cancelled.is_set():
            return
        raise ProviderError("Can't reach the provider. Check your connection and its address.")
    except anthropic.APIError as error:
        if cancelled.is_set():
            return
        raise ProviderError(f"Provider error. {str(error)[:200]}".strip())
    finally:
        _unregister_closer(cancelled, http_client.close)
        http_client.close()


def stream_openai(provider, key, model, system, history, cancelled):
    messages = ([{"role": "system", "content": system}] if system else []) + history
    body = json.dumps({"model": model, "messages": messages, "stream": True}).encode()
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(provider.base_url + "/chat/completions", data=body, method="POST",
                                     headers=headers)
    response = None
    try:
        response = credentials.open_with_key(request, timeout=const.PROVIDER_TIMEOUT)
        _register_closer(cancelled, response.close)
        with response:
            while True:
                if cancelled.is_set():
                    return
                raw = response.readline(MAX_SSE_LINE + 1)
                if not raw:
                    break
                if len(raw) > MAX_SSE_LINE:
                    raise ProviderError("The provider sent an unexpectedly long response line.")
                if cancelled.is_set():
                    return
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    choice = json.loads(data)["choices"][0]
                except (ValueError, KeyError, IndexError, TypeError):
                    continue
                text = (choice.get("delta") or {}).get("content")
                if isinstance(text, str) and text:
                    yield text
    except urllib.error.HTTPError as error:
        with error:
            raise ProviderError(status_message(error.code, error_detail(error)))
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        if cancelled.is_set():
            return
        raise ProviderError("Can't reach the provider. Check your connection and its address.")
    finally:
        if response is not None:
            _unregister_closer(cancelled, response.close)


def error_detail(error):
    try:
        message = json.loads(error.read(4096))["error"]["message"]
        return message if isinstance(message, str) else ""
    except (ValueError, KeyError, TypeError, OSError):
        return ""


STREAMS = {"anthropic": stream_anthropic, "openai": stream_openai}


def system_prompt(params):
    meta = params.get("_meta")
    try:
        text = meta["antigravity"]["systemPrompt"]["append"]
    except (KeyError, TypeError):
        return ""
    return text if isinstance(text, str) else ""


class Session:
    def __init__(self, model, provider, system=""):
        self.model = model
        self.provider = provider
        self.system = system
        self.history = []
        self.cancelled = CancelSignal()
        self.worker = None


class Agent:
    def __init__(self, ident, output=sys.stdout):
        self.ident = ident
        self.output = output
        self.lock = threading.Lock()
        self.sessions = {}
        settings = Settings.load()
        self.provider = settings.provider.get(ident)

    def send(self, **message):
        line = json.dumps({"jsonrpc": "2.0", **message}) + "\n"
        with self.lock:
            self.output.write(line)
            self.output.flush()

    def reply(self, ident, result=None, error=None):
        if ident is None:
            return
        if error is not None:
            self.send(id=ident, error={"code": -32000 if "API key" in error else -32603, "message": error})
        else:
            self.send(id=ident, result=result or {})

    def models(self, session):
        provider = session.provider or self.provider
        names = provider.models if provider else []
        return {"availableModels": [{"modelId": m, "name": m} for m in names],
                "currentModelId": session.model}

    def handle(self, message):
        method, ident = message.get("method"), message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        session = self.sessions.get(params.get("sessionId"))
        if method == "initialize":
            self.reply(ident, {
                "protocolVersion": 1,
                "agentInfo": {"name": "gnopilot-api", "version": "1"},
                "agentCapabilities": {"loadSession": False,
                                      "promptCapabilities": {"image": True, "embeddedContext": False},
                                      "sessionCapabilities": {"close": {}},
                                      # The launcher's system prompt channel, shared with Antigravity.
                                      "_meta": {"antigravity": {"systemPrompt": {"append": True}}}},
                "authMethods": [],
            })
        elif method == "session/new":
            self.provider = Settings.load().provider.get(self.ident)
            if self.provider is None:
                self.reply(ident, error="This provider was removed. Choose another agent.")
                return
            session_id = uuid.uuid4().hex
            session = self.sessions[session_id] = Session(self.provider.models[0], self.provider,
                                                          system_prompt(params))
            self.reply(ident, {"sessionId": session_id, "models": self.models(session)})
        elif method == "session/set_model" and session:
            provider = self.provider or session.provider
            if provider is None:
                self.reply(ident, error="This provider was removed. Choose another agent.")
            elif params.get("modelId") in provider.models:
                session.model = params["modelId"]
                self.reply(ident)
            else:
                self.reply(ident, error="Unsupported model.")
        elif method == "session/prompt" and session and not session.worker:
            session.cancelled.clear()
            session.worker = threading.Thread(target=self.prompt, daemon=True,
                                              args=(ident, params["sessionId"], session, params.get("prompt")))
            session.worker.start()
        elif method == "session/cancel" and session:
            session.cancelled.set()
        elif method == "session/close" and session:
            session.cancelled.set()
            self.sessions.pop(params["sessionId"], None)
            self.reply(ident)
        elif ident is not None:
            self.send(id=ident, error={"code": -32601, "message": "Unsupported method"})

    def lookup_key(self, provider):
        try:
            return credentials.lookup(credentials.provider_id(self.ident))
        except (LookupError, credentials.KeyringUnavailable):
            if provider.kind == "openai" and is_loopback(urlsplit(provider.base_url).hostname or ""):
                return ""
            raise

    def prompt(self, ident, session_id, session, prompt):
        answer = []
        failed = None
        pushed_user = False
        try:
            provider = self.provider or session.provider
            if provider is None:
                raise ProviderError("This provider was removed. Choose another agent.")
            content = content_blocks(prompt if isinstance(prompt, list) else [], provider.kind)
            session.history.append({"role": "user", "content": content})
            pushed_user = True
            del session.history[:-const.PROVIDER_MAX_HISTORY]
            while session.history and session.history[0]["role"] != "user":
                session.history.pop(0)
            key = self.lookup_key(provider)
            for text in STREAMS[provider.kind](provider, key, session.model, session.system,
                                               session.history, session.cancelled):
                answer.append(text)
                self.send(method="session/update", params={
                    "sessionId": session_id,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}},
                })
        except (ProviderError, LookupError, credentials.KeyringUnavailable) as error:
            failed = str(error)
        except Exception:
            failed = "The provider connection failed unexpectedly."
        finally:
            if pushed_user and (failed is not None or not answer):
                if session.history and session.history[-1]["role"] == "user":
                    session.history.pop()
            elif pushed_user and answer:
                session.history.append({"role": "assistant", "content": "".join(answer)})
            session.worker = None
        if failed is not None:
            self.reply(ident, error=failed)
        else:
            self.reply(ident, {"stopReason": "cancelled" if session.cancelled.is_set() else "end_turn"})

    def run(self, lines):
        for line in lines:
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(message, dict):
                try:
                    self.handle(message)
                except Exception:
                    self.reply(message.get("id"), error="The provider connection failed unexpectedly.")


def main(ident):
    Agent(ident).run(sys.stdin)

