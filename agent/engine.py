"""Rozan's own model server: llama.cpp's `llama-server` in router mode, started and owned by Rozan.

No Ollama app. One small server process listens on 127.0.0.1 only; it loads a model on the first request
that names it, keeps at most one model in memory (switching unloads the other), and drops it after a
short idle time, so an idle Rozan holds no model weights at all.

Models are plain GGUF files in ~/.personal_agent/models; a model's name is its file name without
`.gguf`. Older settings that still say an Ollama name ("qwen3.5:4b") map to the same file.

`python -m agent.engine pull NAME` fetches a model the way `ollama pull` would (from Ollama's public
registry, checked against its sha256) and, when Ollama's converter wrote it in a layout llama.cpp does
not read (Qwen3.5 abliterated), rewrites it into llama.cpp's layout. Needs the `gguf` package for that.
"""
from __future__ import annotations

import atexit
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

import httpx

HOME = Path(os.environ.get("AGENT_HOME", "~/.personal_agent")).expanduser()
MODELS_DIR = Path(os.environ.get("AGENT_MODELS_DIR", str(HOME / "models"))).expanduser()
PORT = int(os.environ.get("AGENT_ENGINE_PORT", "11435"))
LOG_PATH = HOME / "engine.log"

# Ollama name -> file name. Anything else: the name with unsafe characters replaced.
OLLAMA_NAMES = {
    "qwen3.5:4b": "qwen3.5-4b",
    "huihui_ai/qwen3.5-abliterated:4B-q4_K": "qwen3.5-abliterated-4b",
}
# Where each known model comes from in Ollama's registry (namespace/model:tag).
SOURCES = {v: k for k, v in OLLAMA_NAMES.items()}


def model_id(name: str) -> str:
    """The engine's id for a model name (file stem)."""
    name = (name or "").strip()
    if name in OLLAMA_NAMES:
        return OLLAMA_NAMES[name]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")


def find_binary() -> Optional[str]:
    path = os.environ.get("PATH", "") + ":/opt/homebrew/bin:/usr/local/bin"
    return os.environ.get("LLAMA_SERVER") or shutil.which("llama-server", path=path)


class Engine:
    def __init__(self, models_dir: Path = MODELS_DIR, port: int = PORT, ctx: int = 8192, idle_s: int = 120):
        self.models_dir, self.port, self.ctx, self.idle_s = Path(models_dir), port, ctx, idle_s
        self.url = f"http://127.0.0.1:{port}"
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    # ---- lifecycle -------------------------------------------------------------------------------
    def healthy(self) -> bool:
        try:
            return httpx.get(f"{self.url}/health", timeout=1.5).status_code == 200
        except Exception:
            return False

    def ensure(self, timeout_s: float = 30) -> None:
        """Start the server if it is not answering. Safe to call before every request."""
        if self.healthy():
            return
        with self._lock:
            if self.healthy():
                return
            binary = find_binary()
            if not binary:
                raise RuntimeError("llama.cpp is not installed (brew install llama.cpp, or run Rozan's Setup)")
            self.models_dir.mkdir(parents=True, exist_ok=True)
            HOME.mkdir(parents=True, exist_ok=True)
            log = open(LOG_PATH, "ab")
            self._proc = subprocess.Popen(
                [binary, "--host", "127.0.0.1", "--port", str(self.port), "--models-dir", str(self.models_dir),
                 "--models-max", "1", "-c", str(self.ctx), "-np", "1", "--jinja",
                 "--sleep-idle-seconds", str(self.idle_s), "--no-webui"],
                stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
            atexit.register(self.stop)
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                if self._proc.poll() is not None:
                    raise RuntimeError(f"the model server exited at start; see {LOG_PATH}")
                if self.healthy():
                    return
                time.sleep(0.25)
            raise RuntimeError(f"the model server did not start in {timeout_s:.0f}s; see {LOG_PATH}")

    def stop(self) -> None:
        p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()

    # ---- models ----------------------------------------------------------------------------------
    def installed(self) -> List[dict]:
        """[{name, size_gb}] for every model file, smallest first. Reads the folder; no server needed."""
        out = [{"name": f.stem, "size_gb": f.stat().st_size / 1e9}
               for f in sorted(self.models_dir.glob("*.gguf")) if not f.name.startswith(".")]
        return sorted(out, key=lambda m: m["size_gb"])

    def has(self, name: str) -> bool:
        return (self.models_dir / f"{model_id(name)}.gguf").is_file()

    def unload(self, name: str) -> None:
        """Drop a model from memory now (no-op if it is not loaded or the server is down)."""
        try:
            httpx.post(f"{self.url}/models/unload", json={"model": model_id(name)}, timeout=30)
        except Exception:
            pass


_engine: Optional[Engine] = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine(ctx=int(os.environ.get("AGENT_NUM_CTX", "8192")))
    return _engine


# ---- getting models ---------------------------------------------------------------------------------
REGISTRY = "https://registry.ollama.ai/v2"


def _split(source: str) -> tuple[str, str]:
    repo, _, tag = source.partition(":")
    return (repo if "/" in repo else f"library/{repo}"), (tag or "latest")


def _local_blob(digest: str) -> Optional[Path]:
    p = Path("~/.ollama/models/blobs").expanduser() / digest.replace(":", "-")
    return p if p.is_file() else None


def _download(url: str, dest: Path, digest: str) -> None:
    algo, _, want = digest.partition(":")
    h = hashlib.new(algo)
    tmp = dest.with_name("." + dest.name + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60, read=300)) as r:
        r.raise_for_status()
        total, done, last = int(r.headers.get("content-length") or 0), 0, 0.0
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if time.time() - last > 2:
                    last = time.time()
                    print(f"  {done / 1e9:.2f} / {total / 1e9:.2f} GB", flush=True)
    if h.hexdigest() != want:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"download did not match its checksum ({digest})")
    tmp.rename(dest)


def _needs_rewrite(path: Path) -> bool:
    from gguf import GGUFReader
    r = GGUFReader(str(path))
    return any(t.name.startswith("v.") or t.name.endswith(".ssm_dt") for t in r.tensors)


def rewrite_for_llamacpp(src: Path, dst: Path, template_from: Path) -> None:
    """Ollama's Qwen3.5 layout -> llama.cpp's: text tensors only, llama.cpp tensor names, scalar KV-head count
    plus the recurrent-layer map, 4 rope sections, and the chat template from the base model."""
    import gguf
    from gguf import GGUFReader, GGUFValueType as T
    r = GGUFReader(str(src))
    tmpl = GGUFReader(str(template_from)).fields["tokenizer.chat_template"].contents()
    f = r.fields["general.architecture"]
    arch = bytes(f.parts[f.data[0]]).decode()
    w = gguf.GGUFWriter(str(dst), arch=arch, endianess=r.endianess)
    for fld in r.fields.values():
        n = fld.name
        if n == "general.architecture" or n.startswith("GGUF.") or ".vision." in n or n == "tokenizer.chat_template":
            continue
        vt = fld.types[0]
        st = fld.types[-1] if vt == T.ARRAY else None
        val = fld.contents()
        if n == f"{arch}.attention.head_count_kv" and isinstance(val, list):
            w.add_key_value(n, max(val), T.UINT32)
            w.add_key_value(f"{arch}.attention.recurrent_layers", [v == 0 for v in val], T.ARRAY, sub_type=T.BOOL)
            continue
        if n == f"{arch}.rope.dimension_sections":
            val = list(val) + [0] * (4 - len(val))
        w.add_key_value(n, val, vt, sub_type=st)
    w.add_key_value("tokenizer.chat_template", tmpl, T.STRING)
    keep = [t for t in r.tensors if not t.name.startswith(("v.", "mm."))]
    name = lambda t: t.name + ".bias" if t.name.endswith(".ssm_dt") else t.name
    for t in keep:
        w.add_tensor_info(name(t), t.data.shape, t.data.dtype, t.data.nbytes, t.tensor_type)
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_ti_data_to_file()
    for t in keep:
        w.write_tensor_data(t.data, tensor_endianess=r.endianess)
    w.close()


def pull(name: str, models_dir: Path = MODELS_DIR) -> Path:
    """Get a model file: reuse a local Ollama copy if there is one, else download it from Ollama's registry."""
    mid = model_id(name)
    dest = models_dir / f"{mid}.gguf"
    if dest.is_file():
        print(f"{mid} is already installed.")
        return dest
    source = SOURCES.get(mid) or name
    repo, tag = _split(source)
    print(f"Getting {mid} ({source})…", flush=True)
    manifest = httpx.get(f"{REGISTRY}/{repo}/manifests/{tag}", follow_redirects=True, timeout=30,
                         headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json"})
    manifest.raise_for_status()
    layer = next(l for l in manifest.json()["layers"] if l["mediaType"].endswith(".model"))
    models_dir.mkdir(parents=True, exist_ok=True)
    raw = models_dir / f".{mid}.raw"
    local = _local_blob(layer["digest"])
    if local:
        print("  using the copy Ollama already has", flush=True)
        subprocess.run(["cp", "-c", str(local), str(raw)], check=True)    # APFS clone: no extra space
    else:
        _download(f"{REGISTRY}/{repo}/blobs/{layer['digest']}", raw, layer["digest"])
    try:
        if _needs_rewrite(raw):
            base = models_dir / f"{model_id('qwen3.5:4b')}.gguf"
            if not base.is_file():
                pull("qwen3.5:4b", models_dir)
            print("  converting for llama.cpp…", flush=True)
            tmp = models_dir / f".{mid}.tmp"
            rewrite_for_llamacpp(raw, tmp, base)
            tmp.rename(dest)
        else:
            raw.rename(dest)
    finally:
        raw.unlink(missing_ok=True)
    print(f"{mid} is installed.", flush=True)
    return dest


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "pull":
        pull(sys.argv[2])
    else:
        print("usage: python -m agent.engine pull NAME", file=sys.stderr)
        sys.exit(2)
