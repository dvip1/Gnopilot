"""Local launcher operations. None of these call a model."""
import ast
import base64
import json
import mimetypes
import math
import operator
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid

from . import credentials
from .const import VOICE_MAX_UPLOAD, VOICE_TIMEOUT
from .settings import is_loopback

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
       ast.Mod: operator.mod, ast.Pow: operator.pow, ast.UAdd: operator.pos,
       ast.USub: operator.neg}


def calculate(expr):
    if len(expr) > 180:
        raise ValueError("Expression too long")

    def visit(n):
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            result = n.value
        elif isinstance(n, ast.BinOp) and type(n.op) in OPS:
            a, b = visit(n.left), visit(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 100:
                raise ValueError("Exponent too large")
            result = OPS[type(n.op)](a, b)
        elif isinstance(n, ast.UnaryOp) and type(n.op) in OPS:
            result = OPS[type(n.op)](visit(n.operand))
        else:
            raise ValueError("Use numbers and arithmetic operators")
        if isinstance(result, complex) or abs(result) > 1e100 or not math.isfinite(result):
            raise ValueError("Result outside range")
        return result

    return str(visit(ast.parse(expr.strip().replace("^", "**"), mode="eval").body))


def files(query, root=None):
    words = re.findall(r'[\w.-]+', query.casefold())
    terms = [s for s in words if s not in ('find', 'my', 'the', 'in', 'named', 'files', 'file')]
    if not terms:
        return []
    results = []
    skip = {'node_modules', '__pycache__', 'venv', 'target', 'build', 'dist'}
    start = time.monotonic()
    for folder, dirs, names in os.walk(root or Path.home()):
        if time.monotonic() - start > 2:
            break
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in skip)
        folder_cf = folder.casefold()
        missing = [t for t in terms if t not in folder_cf]
        for group in (dirs, names):
            for name in group:
                if name.startswith('.'):
                    continue
                name_cf = name.casefold()
                if (all(t in name_cf for t in missing) if missing else any(t in name_cf for t in terms)):
                    results.append(Path(folder) / name)
                    if len(results) >= 30:
                        return results
    return results


def hermes_home():
    if env := os.environ.get("HERMES_HOME"):
        return Path(env).expanduser()
    root = Path.home() / ".hermes"
    active = root / "active_profile"
    if active.is_file():
        try:
            profile = active.read_text().strip()
        except OSError:
            profile = ""
        if profile and profile != "default" and re.fullmatch(r"[\w-]+", profile):
            return root / "profiles" / profile
    return root


def skills():
    home = hermes_home()
    root = home / "skills"
    if not root.is_dir():
        return []
    return sorted({p.parent.name for p in root.rglob("SKILL.md")
                   if not any(part.startswith('.') for part in p.relative_to(home).parts)})


def attachment(path):
    path = Path(path).absolute()
    if path.is_dir():
        return path.name, {"type": "text", "text": f"Attached folder path: {path}"}
    if not path.is_file():
        raise ValueError("Select a local file or folder")
    size = path.stat().st_size
    mime = mimetypes.guess_type(path.name)[0]
    if mime in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        if size > 4 * 1024 * 1024:
            raise ValueError("Choose an image up to 4 MiB")
        return path.name, {"type": "image", "mimeType": mime,
                           "data": base64.b64encode(path.read_bytes()).decode("ascii")}
    if size > 512 * 1024 or mime == 'application/pdf':
        return path.name + " (path)", {"type": "text", "text": f"Attached file path: {path}"}
    return path.name, {"type": "resource_link", "uri": path.as_uri(), "name": path.name}


LOCAL_WHISPER = """from faster_whisper import WhisperModel
import sys, wave
import numpy as np
wav, name, device, precision, beam, language = sys.argv[1:7]
with wave.open(wav) as source:
    audio = np.frombuffer(source.readframes(source.getnframes()), dtype='<i2').astype('float32') / 32768.0
model = WhisperModel(name, device=device, compute_type=precision, local_files_only=True)
segments = model.transcribe(audio, beam_size=int(beam), language=language or None)[0]
print(' '.join(s.text for s in segments).strip())"""


def whisper_python():
    if python := os.getenv("HERMES_WHISPER_PYTHON"):
        return python
    data_home = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    candidates = (data_home / "gnopilot/voice/bin/python", data_home / "hermes-launcher/voice/bin/python")
    return str(next((c for c in candidates if c.is_file()), candidates[0]))


VOICE_PACKAGE = "faster-whisper==1.2.1"
VOICE_CACHE_MODEL = """from faster_whisper import WhisperModel
try:
    WhisperModel('base.en', device='cpu', compute_type='int8', local_files_only=True)
except (OSError, ValueError):
    WhisperModel('base.en', device='cpu', compute_type='int8')
"""


def voice_install_steps(voice_dir):
    """(description, argv) for each step of a local dictation install, in order."""
    python = str(Path(voice_dir) / "bin/python")
    steps = []
    if not Path(python).exists():
        steps.append(("Creating environment", ["uv", "venv", "--python", "3.13", str(voice_dir)]))
    steps.append(("Installing faster-whisper", ["uv", "pip", "install", "--python", python, VOICE_PACKAGE]))
    steps.append(("Downloading speech model", [python, "-c", VOICE_CACHE_MODEL]))
    return steps


def transcribe(wav, voice):
    """Speech to text with the engine chosen in Preferences → Voice."""
    if voice.engine == "hosted":
        return transcribe_hosted(wav, voice)
    python = whisper_python()
    if Path(python).is_file():
        args = [wav, voice.model, voice.device, voice.precision, str(voice.beam_size), voice.language]
        try:
            proc = subprocess.run([python, "-P", "-c", LOCAL_WHISPER, *args], capture_output=True, text=True,
                                  timeout=VOICE_TIMEOUT, cwd=str(Path(wav).parent))
        except subprocess.TimeoutExpired:
            raise RuntimeError("Local dictation timed out.") from None
        if proc.returncode == 0:
            return proc.stdout.strip()
        raise RuntimeError(f"Dictation failed. Check the local {voice.model} model and recording device.")
    if shutil.which("whisper-cli") and os.getenv("WHISPER_MODEL"):
        try:
            return subprocess.check_output(["whisper-cli", "-m", os.environ["WHISPER_MODEL"],
                                            "-f", wav, "-nt"], text=True, timeout=VOICE_TIMEOUT).strip()
        except subprocess.TimeoutExpired:
            raise RuntimeError("Local dictation timed out.") from None
        except subprocess.CalledProcessError:
            raise RuntimeError("Local whisper-cli dictation failed.") from None
    raise RuntimeError("Local Whisper unavailable. Run ./setup --voice and check the model cache.")


def transcribe_hosted(wav, voice):
    """Upload one recording to an OpenAI-compatible /audio/transcriptions endpoint.
    The key comes from the keyring for this request only."""
    audio = Path(wav).read_bytes()
    if len(audio) > VOICE_MAX_UPLOAD:
        raise RuntimeError("Recording too long to upload. Shorten Maximum length in Preferences → Voice.")
    try:
        key = credentials.lookup(credentials.VOICE)
    except (LookupError, credentials.KeyringUnavailable) as error:
        if is_loopback(urlsplit(voice.endpoint).hostname or ""):
            key = ""
        else:
            raise RuntimeError(f"Hosted dictation: {error}") from None
    fields = {"model": voice.hosted_model, **({"language": voice.language} if voice.language else {})}
    boundary = uuid.uuid4().hex
    body = b"".join(
        [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
         for name, value in fields.items()]
        + [f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="voice.wav"\r\n'
           f"Content-Type: audio/wav\r\n\r\n".encode(), audio, f"\r\n--{boundary}--\r\n".encode()])
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(voice.endpoint, data=body, method="POST", headers=headers)
    try:
        with credentials.open_with_key(request, timeout=VOICE_TIMEOUT) as response:
            text = json.loads(response.read(1 << 20)).get("text", "")
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in (401, 403):
            raise RuntimeError("The dictation service refused the API key. Replace it in Preferences → Voice.") from None
        if error.code in (301, 302, 303, 307, 308):
            raise RuntimeError("The dictation service redirected the request. Redirects are not followed with an API key.") from None
        raise RuntimeError(f"Dictation service error {error.code}.") from None
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        raise RuntimeError("Can't reach the dictation service. Check its address in Preferences → Voice.") from None
    return text.strip() if isinstance(text, str) else ""
