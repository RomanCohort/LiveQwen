"""Install just the offline recognizer for this app. Run with the launcher's Python."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]/".runtime"/"zipformer"
MODEL = "csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
REV = "98590b7ed6443e77b714204da2757d75e1a642f4"
VERSION = "2.0.4"


def metadata(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def fetch(job):
    path, urls, size, digest = job
    def valid(f):
        if not f.is_file() or f.stat().st_size != size:
            return False
        with f.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()==digest if digest else (
                hashlib.sha1(b"blob "+str(size).encode()+b"\0"+source.read()).hexdigest()==tokens_id)
    if valid(path):
        return
    part = path.with_name(path.name + ".part")
    for _ in range(4):
        for url in urls:
            try:
                offset = part.stat().st_size if part.exists() else 0
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=30) as response:
                    append = offset > 0 and getattr(response, "status", 200) == 206
                    with part.open("ab" if append else "wb") as output:
                        while data := response.read(256 * 1024):
                            output.write(data)
                if valid(part):
                    part.replace(path)
                    print("verified", path.name, size, flush=True)
                    return
            except OSError as exc:
                print(path.name, type(exc).__name__, getattr(exc, "code", None), flush=True)
    part.unlink(missing_ok=True)
    raise RuntimeError("could not verify "+path.name)


if __name__=="__main__":
    ROOT.mkdir(parents=True,exist_ok=True)
    d=metadata(f"https://huggingface.co/api/models/{MODEL}/revision/{REV}?blobs=true")
    assert d["sha"]==REV
    tokens_id = next(x["blobId"] for x in d["siblings"] if x["rfilename"] == "tokens.txt")
    jobs=[]
    for x in d['siblings']:
        name=x["rfilename"]
        if name not in {"encoder-epoch-99-avg-1.int8.onnx","decoder-epoch-99-avg-1.onnx",
                         "joiner-epoch-99-avg-1.int8.onnx","tokens.txt"}:
            continue
        urls=[f"https://{host}/{MODEL}/resolve/{REV}/{name}" for host in ("huggingface.co","hf-mirror.com")]
        jobs.append((ROOT/name,urls,x["size"],x.get("lfs",{}).get("sha256")))
    assert len(jobs)==4
    wheels=[]
    for pkg in ("sherpa-onnx","sherpa-onnx-core"):
        items=metadata(f'https://pypi.org/pypi/{pkg}/{VERSION}/json')["urls"]
        x=next(e for e in items if e["filename"].endswith(("cp313-cp313-win_amd64.whl","py3-none-win_amd64.whl")))
        dest=ROOT/x["filename"]
        wheels.append(str(dest))
        jobs.append((dest,[x["url"]],x["size"],x["digests"]["sha256"]))
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        list(pool.map(fetch,jobs))
    subprocess.run(["uv","pip","install","--python",sys.executable,"--target",str(ROOT/"lib"),
                    "--no-index","--no-deps",*wheels],check=True)
