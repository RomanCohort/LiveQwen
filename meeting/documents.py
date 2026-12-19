"""Read explicitly selected files from stdin. No macros, network requests or local paths."""
import asyncio
from io import BytesIO
import re
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree
import zipfile

MAX_BYTES = 16 * 1024 * 1024
MAX_TEXT = 120_000
TYPES = {"txt", "md", "csv", "json", "pdf", "docx", "pptx", "xlsx"}


def _xml(z, member):
    data = z.read(member)
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError
    return ElementTree.fromstring(data)


def _text(node):
    return "".join(t.text or "" for t in node.iterfind(".//{*}t"))


def _office(raw, kind):
    with zipfile.ZipFile(BytesIO(raw)) as z:
        files = z.infolist()
        if (len(files) > 5000 or sum(f.file_size for f in files) > 150_000_000
                or any(f.file_size > 18_000_000 for f in files if f.filename.endswith(".xml"))):
            raise ValueError
        if kind == "docx":
            root = _xml(z, "word/document.xml")
            for p in root.iterfind(".//{*}p"):
                yield _text(p)
            return
        if kind == "pptx":
            pattern = r"ppt/slides/slide(\d+)\.xml"
        else:
            pattern = r"xl/worksheets/sheet(\d+)\.xml"
        names = sorted((int(m[1]), name) for name in z.namelist() if (m := re.fullmatch(pattern, name)))
        strings = []
        if kind == "xlsx" and "xl/sharedStrings.xml" in z.namelist():
            strings = [_text(n) for n in _xml(z, "xl/sharedStrings.xml")]
        for i, name in names:
            root = _xml(z, name)
            if kind == "pptx":
                yield f"〔幻灯片 {i}〕"
                for p in root.iterfind(".//{*}p"):
                    yield _text(p)
            else:
                yield f"〔工作表 {i}〕"
                for row in root.iterfind(".//{*}row"):
                    cells = []
                    for c in row.iterfind("{*}c"):
                        value = c.findtext("{*}v", "")
                        if c.get("t") == "s":
                            value = strings[int(value)]
                        elif c.get("t") == "inlineStr":
                            value = _text(c)
                        cells.append(c.get("r", "")+"="+value)
                    yield "  ".join(cells)


def _lines(data, kind):
    if kind in ("docx", "pptx", "xlsx"):
        yield from _office(data, kind)
    elif kind == "pdf":
        import pypdf
        reader = pypdf.PdfReader(BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > 500:
            raise ValueError
        for i, page in enumerate(reader.pages, 1):
            if s := (page.extract_text() or "").strip():
                yield f"〔第 {i} 页〕\n{s}"
    elif kind in TYPES:
        try:
            yield data.decode("utf-8-sig")
        except UnicodeError:
            yield data.decode("gb18030")
    else:
        raise ValueError


def extract(data, kind):
    if not data or len(data) > MAX_BYTES:
        raise ValueError
    result, size = [], 0
    for line in _lines(data, kind):
        line = re.sub(r"[\x00-\x08\x0b-\x1f]+", " ", line).strip()
        if line:
            result.append(line[:MAX_TEXT+1-size])
            size += len(line)+1
            if size >= MAX_TEXT+1:
                break
    return "\n".join(result)[:MAX_TEXT+1]


async def parse_upload(req):
    """Keep contents in memory and bound decompression time independently of the UI."""
    kind = req.headers.get("X-Document-Type", "").lower()
    if kind not in TYPES:
        raise ValueError
    data = bytearray()
    async with asyncio.timeout(30):
        async for chunk in req.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError
    if not data:
        raise ValueError
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), kind,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(data), 18)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode or not raw:
        raise ValueError
    text = raw.decode()
    return {"text": text[:MAX_TEXT], "trimmed": len(text) > MAX_TEXT}


if __name__ == "__main__":
    sys.stdout.buffer.write(extract(sys.stdin.buffer.read(MAX_BYTES+1), sys.argv[1]).encode())
