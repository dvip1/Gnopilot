"""Local launcher operations. None of these call a model."""
import ast
import base64
import mimetypes
import math
import operator
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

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
    start = time.monotonic()
    for folder, dirs, names in os.walk(root or Path.home()):
        if time.monotonic() - start > 2:
            break
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in
                         ('node_modules', '__pycache__', 'venv', 'target', 'build'))
        for name in dirs + names:
            if name.startswith('.'):
                continue
            path = Path(folder) / name
            if any(t in name.casefold() for t in terms) and all(
                    t in str(path).casefold() for t in terms):
                results.append(path)
                if len(results) >= 30:
                    return results
    return results


def skills():
    home = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
    return sorted({p.parent.name for p in (home / "skills").rglob("SKILL.md")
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


def transcribe(wav):
    python = os.getenv("HERMES_WHISPER_PYTHON", str(
        Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "hermes-launcher/voice/bin/python"))
    if Path(python).is_file():
        script = """from faster_whisper import WhisperModel
import sys, wave
import numpy as np
with wave.open(sys.argv[1]) as source:
    audio = np.frombuffer(source.readframes(source.getnframes()), dtype='<i2').astype('float32') / 32768.0
model = WhisperModel('base.en', device='cpu', compute_type='int8', local_files_only=True)
print(' '.join(s.text for s in model.transcribe(audio, beam_size=1)[0]).strip())"""
        proc = subprocess.run([python, "-c", script, wav], capture_output=True, text=True, timeout=120)
        if proc.returncode == 0:
            return proc.stdout.strip()
        raise RuntimeError("Dictation failed. Check the local base.en model and recording device.")
    elif shutil.which("whisper-cli") and os.getenv("WHISPER_MODEL"):
        return subprocess.check_output(["whisper-cli", "-m", os.environ["WHISPER_MODEL"],
                                        "-f", wav, "-nt"], text=True, timeout=120).strip()
    raise RuntimeError("Local Whisper unavailable. Run ./setup --voice and check the model cache.")
