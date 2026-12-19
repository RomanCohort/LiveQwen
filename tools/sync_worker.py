"""Copy just this project's worker sources, with integrity and prior-version checks."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zlib
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launcher import BASE, command

remote = r"""
import os, pathlib, json, base64, zlib, hashlib, ast
root = pathlib.Path.home() / "caicai-call"
assert (root / ".venv/Scripts/python.exe").exists(), "missing dedicated environment"
target = root / "app"
assert not target.is_symlink() and target.resolve().parent == root.resolve()
target.mkdir(exist_ok=True)
files = {}
for name, entry in spec.items():
    assert pathlib.Path(name).name == name and name.endswith(('.py','.txt'))
    dest = target / name
    assert not dest.is_symlink()
    if dest.exists():
        prior = hashlib.sha256(dest.read_bytes()).hexdigest()
        assert prior in (entry["prior"],entry["new"]), "unrecognized change: " + name
        if prior == entry["new"]:
            continue
    data = zlib.decompress(base64.b64decode(entry["body"]))
    assert hashlib.sha256(data).hexdigest() == entry["new"]
    if name.endswith('.py'):
        ast.parse(data)
    files[dest] = data
for file, data in files.items():
    tmp = file.with_name(file.name + '.sync')
    with tmp.open('xb') as f:
        f.write(data)
    os.replace(tmp, file)
for name, entry in spec.items():
    assert hashlib.sha256((target / name).read_bytes()).hexdigest() == entry["new"]
print("verified",len(spec),"updated",len(files))
"""
cache = BASE / ".runtime"
cache.mkdir(exist_ok=True)
manifest = cache / "last-sync.json"
prior = json.loads(manifest.read_text()) if manifest.exists() else {}
spec = {}
for source in (BASE / "app").iterdir():
    if source.suffix not in (".py", ".txt"):
        continue
    b = source.read_bytes()
    spec[source.name] = dict(prior=prior.get(source.name), new=hashlib.sha256(b).hexdigest(),
                             body=base64.b64encode(zlib.compress(b)).decode())
script = ("spec=" + repr(spec) + "\n" + remote).encode()
subprocess.run(command()[:-1] + ["python -X utf8 -"], input=script, check=True, timeout=65)
manifest.write_text(json.dumps({f:v["new"] for f,v in spec.items()}, indent=2))
