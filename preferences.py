"""Local preferences. Encrypt notes and settings using the current Windows account."""
import ctypes as C
from ctypes import wintypes as W
import json
import math
import os
from pathlib import Path
import secrets

PATH = Path(__file__).resolve().parent / ".runtime" / "preferences.bin"


class Blob(C.Structure):
    _fields_ = [("size", W.DWORD), ("buf", C.c_void_p)]


def protect(data, encrypt):
    buf = C.create_string_buffer(data)
    source, result = Blob(len(data), C.cast(buf, C.c_void_p)), Blob()
    dll = C.WinDLL("crypt32", use_last_error=True)
    func = dll.CryptProtectData if encrypt else dll.CryptUnprotectData
    if not func(C.byref(source), None, None, None, None, 1, C.byref(result)):
        raise C.WinError(C.get_last_error())
    try:
        return C.string_at(result.buf, result.size)
    finally:
        C.windll.kernel32.LocalFree(C.c_void_p(result.buf))


def checked(data):
    if not isinstance(data, dict):
        raise ValueError
    out = {k:v for k, v in data.items() if k in ("captions","barge","expressive","memory","voiceFilter") and type(v) is bool}
    if data.get("character") in ("changzheng", "caicai", "qwen"):
        out["character"] = data["character"]
    if data.get("background") in ("black", "regular", "code"):
        out["background"] = data["background"]
    if data.get("model") in ("occamy", "qwen4"):
        out["model"] = data["model"]
    if data.get("asr") in ("local", "whisper"):
        out["asr"] = data["asr"]
    for k,low,high in [("volume",0,100),("zoom",30,135)]:
        if type(data.get(k)) is int and low <= data[k] <= high:
            out[k] = data[k]
    if isinstance(data.get("notes"),str):
        out["notes"] = data["notes"][:1800]
    return out


def load():
    if not PATH.exists():
        return {}
    return checked(json.loads(protect(PATH.read_bytes(), False)))


def save(obj):
    data = protect(json.dumps(checked(obj),ensure_ascii=False).encode(), True)
    _write(PATH, data)


def _write(path, data):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix("." + secrets.token_hex(6))
    with tmp.open("xb") as fp:
        fp.write(data)
    os.replace(tmp, path)


def speaker_profile(request):
    # A separate file keeps regular autosave and notes independent of biometrics.
    path = PATH.with_name("voiceprint.bin")
    if not isinstance(request, dict):
        raise ValueError
    op = request.get("op")
    if op == "forget":
        path.unlink(missing_ok=True)
        return None
    if op == "load":
        if not path.exists():
            return None
        vec = json.loads(protect(path.read_bytes(), False))
    elif op == "save":
        vec = request.get("center")
    else:
        raise ValueError
    if (not isinstance(vec, list) or len(vec) != 256
            or not all(type(x) in (int, float) and -1 <= x <= 1 for x in vec)
            or not .999 < math.sqrt(sum(x*x for x in vec)) < 1.001):
        raise ValueError
    if op == "save":
        _write(path, protect(json.dumps(vec, allow_nan=False).encode(), True))
    return vec
