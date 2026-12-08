"""Data-flow and approval policy, loaded from policy.yaml and enforced in code.

The policy is the security boundary. The model (planner or reader) can propose anything; this
module decides what is actually allowed to execute. It also lists every external service the
agent may contact: Ollama (local), Gmail (opt-in) and the owner's Chrome. Nothing else in
the code base opens a network connection.
"""
from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, List
from urllib.parse import urlparse

import yaml

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


class PolicyViolation(Exception):
    pass


@dataclass
class ToolPolicy:
    name: str
    allow_sources: FrozenSet[str]  # "*" means any source
    approval: bool | str = False   # True, False, or "new_domain" (ask only on the first visit to a website)
    description: str = ""
    risk: str = "low"              # "high" sends the plan to the careful model for a second planning pass

    def allows(self, sources: FrozenSet[str]) -> bool:
        if "*" in self.allow_sources:
            return True
        return sources <= self.allow_sources


def _fold(path: Path) -> str:
    """Compare paths the way the Mac's disk does: APFS ignores case, and /System/Volumes/Data/Users/x is the
    same folder as /Users/x (a firmlink)."""
    s = str(path).lower().rstrip("/") or "/"
    if s.startswith("/system/volumes/data/"):
        s = s[len("/system/volumes/data"):]
    return s


def _is_under(path: Path, root: Path) -> bool:
    p, r = _fold(path), _fold(root)
    return p == r or p.startswith(r if r.endswith("/") else r + "/")


def is_local_url(url: str) -> bool:
    return (urlparse(url).hostname or "") in LOCAL_HOSTS


@dataclass
class Policy:
    tools: Dict[str, ToolPolicy]
    readable_roots: List[Path] = field(default_factory=list)
    writable_roots: List[Path] = field(default_factory=list)
    denied_paths: List[Path] = field(default_factory=list)      # never readable or writable
    denied_globs: List[str] = field(default_factory=list)       # fnmatch on the full path or the name
    browser_enabled: bool = True
    browser_blocked_hosts: List[str] = field(default_factory=list)   # never opened, never asked
    desktop_enabled: bool = True
    desktop_blocked_apps: List[str] = field(default_factory=list)    # names or bundle ids; never controlled
    browser_profile_dir: Path = Path("~/.personal_agent/browser-profile").expanduser()
    shell_denied_patterns: List[str] = field(default_factory=list)
    shell_allowed_programs: List[str] = field(default_factory=list)  # empty = any program (not recommended)
    shell_cwd: Path = Path("~").expanduser()
    shell_timeout_s: int = 60
    max_steps: int = 200
    models: dict = field(default_factory=dict)    # policy.yaml → models (fast / strong), read by the server
    memory: dict = field(default_factory=dict)    # policy.yaml → memory (auto-standby thresholds)
    # network: everything the agent may talk to
    ollama_url: str = "http://127.0.0.1:11434"
    allow_remote_ollama: bool = False
    gmail_enabled: bool = False
    gmail_imap_host: str = "imap.gmail.com"
    gmail_smtp_host: str = "smtp.gmail.com"

    # ---- loading ---------------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | os.PathLike) -> "Policy":
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict) -> "Policy":
        tools: Dict[str, ToolPolicy] = {}
        for name, spec in (raw.get("tools") or {}).items():
            spec = spec or {}
            tools[name] = ToolPolicy(
                name=name,
                allow_sources=frozenset(spec.get("allow_sources") or []),
                approval=(spec.get("approval") if spec.get("approval") == "new_domain"
                          else bool(spec.get("approval", False))),
                description=spec.get("description", ""),
                risk=str(spec.get("risk", "low")),
            )
        fs = raw.get("filesystem") or {}
        br = raw.get("browser") or {}
        sh = raw.get("shell") or {}
        net = raw.get("network") or {}
        gm = net.get("gmail") or {}
        expand = lambda ps: [Path(p).expanduser().resolve() for p in (ps or [])]  # noqa: E731
        return cls(
            tools=tools,
            readable_roots=expand(fs.get("readable_roots")),
            writable_roots=expand(fs.get("writable_roots")),
            denied_paths=expand(fs.get("denied_paths")),
            denied_globs=[str(g) for g in (fs.get("denied_globs") or [])],
            browser_enabled=bool(br.get("enabled", True)),
            browser_blocked_hosts=[h.lower() for h in (br.get("blocked_hosts") or [])],
            desktop_enabled=bool((raw.get("desktop") or {}).get("enabled", True)),
            desktop_blocked_apps=[str(a).lower() for a in ((raw.get("desktop") or {}).get("blocked_apps") or [])],
            browser_profile_dir=Path(br.get("profile_dir", "~/.personal_agent/browser-profile")).expanduser(),
            shell_denied_patterns=list(sh.get("denied_patterns") or []),
            shell_allowed_programs=list(sh.get("allowed_programs") or []),
            shell_cwd=Path(sh.get("cwd", "~")).expanduser(),
            shell_timeout_s=int(sh.get("timeout_s", 60)),
            max_steps=int(raw.get("max_steps", 200)),
            models=dict(raw.get("models") or {}),
            memory=dict(raw.get("memory") or {}),
            ollama_url=str(net.get("ollama_url", "http://127.0.0.1:11434")).rstrip("/"),
            allow_remote_ollama=bool(net.get("allow_remote_ollama", False)),
            gmail_enabled=bool(gm.get("enabled", False)),
            gmail_imap_host=str(gm.get("imap_host", "imap.gmail.com")),
            gmail_smtp_host=str(gm.get("smtp_host", "smtp.gmail.com")),
        )

    # ---- checks ----------------------------------------------------------------------------
    def tool(self, name: str) -> ToolPolicy:
        if name not in self.tools:
            raise PolicyViolation(f"tool {name!r} is not in policy; refusing")
        return self.tools[name]

    def check_flow(self, tool_name: str, sources: FrozenSet[str], *, where: str = "args") -> None:
        tp = self.tool(tool_name)
        if not tp.allows(sources):
            bad = sorted(sources - tp.allow_sources)
            raise PolicyViolation(
                f"{tool_name}: data tagged {bad} may not flow into this tool ({where}). "
                f"Allowed sources: {sorted(tp.allow_sources)}"
            )

    def high_risk_tools(self) -> set:
        return {n for n, t in self.tools.items() if t.risk == "high"}

    def check_path(self, p: str | os.PathLike, *, write: bool = False) -> Path:
        """Resolve symlinks, require a root, then apply the deny list (which wins over roots)."""
        path = Path(p).expanduser().resolve()
        roots = self.writable_roots if write else self.readable_roots + self.writable_roots
        if not any(_is_under(path, root) for root in roots):
            mode = "writable" if write else "readable"
            raise PolicyViolation(f"path {path} is outside the {mode} roots {[str(r) for r in roots]}")
        for denied in self.denied_paths:
            if _is_under(path, denied):
                raise PolicyViolation(f"path {path} is under denied path {denied}")
        for pattern in self.denied_globs:
            pat = pattern.lower()
            if fnmatch.fnmatchcase(str(path).lower(), pat) or fnmatch.fnmatchcase(path.name.lower(), pat):
                raise PolicyViolation(f"path {path} matches denied pattern {pattern!r}")
        return path

    def check_host(self, host: str) -> None:
        """Refuse a never-visit host (and its subdomains)."""
        host = (host or "").lower().rstrip(".")
        if not host:
            raise PolicyViolation("URL has no host")
        for blocked in self.browser_blocked_hosts:
            if host == blocked or host.endswith("." + blocked):
                raise PolicyViolation(f"{host} is on the never-visit list (browser.blocked_hosts)")

    def check_app(self, name: str, bundle_id: str = "") -> None:
        """Refuse desktop control of a never-touch app (terminals, password managers, the agent itself...)."""
        from . import modes
        n, b = (name or "").lower(), (bundle_id or "").lower()

        def hit(blocked: str) -> bool:
            return blocked in (n, b) or (blocked.startswith("com.") and b.startswith(blocked))

        if (any(n.startswith(x) for x in modes.NEVER_UNBLOCK_NAMES)
                or any(b.startswith(x) for x in modes.NEVER_UNBLOCK_IDS)):
            raise PolicyViolation(f"{name or bundle_id} is never controlled (password managers, security prompts, "
                                  "scripting apps, the agent itself)")
        for blocked in self.desktop_blocked_apps:
            if hit(blocked):
                raise PolicyViolation(f"{name or bundle_id} is on the never-control list (desktop.blocked_apps)")

    def check_shell_program(self, program: str) -> None:
        """Only allowlisted programs, by bare name or from the system bin folders (no lookalikes in ~).
        Unfiltered actions may run other programs too (each command is shown and approved first), minus
        check_unfiltered_command's hard list."""
        from . import modes
        if not self.shell_allowed_programs or modes.unfiltered_action():
            return
        name = os.path.basename(program)
        if "/" in program and not program.startswith(("/bin/", "/usr/bin/", "/usr/sbin/", "/sbin/")):
            raise PolicyViolation(f"program {program!r} is not a system program")
        if name not in self.shell_allowed_programs:
            raise PolicyViolation(f"program {name!r} is not in shell.allowed_programs")

    def check_shell(self, cmd: str) -> None:
        """Deny patterns match the raw text and what actually runs (quotes removed, lower case), so
        `r''m -rf ~` or `/usr/bin/CURL` cannot slip past them."""
        from . import modes
        low = cmd.lower() + "\n" + modes.canonical_command(cmd)
        for pat in self.shell_denied_patterns:
            if pat.lower() in low:
                raise PolicyViolation(f"shell command matches denied pattern {pat!r}")
        if modes.unfiltered_action():
            self.check_unfiltered_command(cmd)

    def check_unfiltered_command(self, cmd: str) -> None:
        """Unfiltered action may run programs outside shell.allowed_programs (each command approved first),
        but never: programs that reach secrets, drive other apps, or escalate (named anywhere in the command,
        so `xargs security` or `timeout 5 osascript` are caught); programs that run other programs or inline
        code; or paths into protected data, including folders that contain it (`tar ~`)."""
        import re
        import shlex
        from . import modes
        canon = modes.canonical_command(cmd)
        named = set(re.findall(r"[a-z0-9_.+-]+", canon)) & modes.UNFILTERED_DENIED_PROGRAMS
        if named:
            raise PolicyViolation(f"{', '.join(sorted(named))} is never run by Rozan (secrets, other apps, or admin rights)")
        try:
            argv = shlex.split(cmd)
        except ValueError:
            raise PolicyViolation("command could not be parsed")
        if not argv:
            return
        prog = os.path.basename(argv[0]).lower()
        raw_args = argv[1:]
        args = [a.lower() for a in raw_args]
        if prog in modes.LAUNCHERS:
            raise PolicyViolation(f"{prog} runs other programs; ask for the program itself")
        if prog == "find" and set(args) & {"-exec", "-execdir", "-ok", "-okdir", "-delete"}:
            raise PolicyViolation("find with -exec/-ok/-delete is not allowed; list first, then act on the results")
        if prog == "git" and any(a == "-c" or a.startswith(("--exec", "--upload-pack", "--receive-pack", "-c", "--config-env"))
                                 or "sshcommand" in a.lower() for a in raw_args):     # -C <dir> is fine
            raise PolicyViolation("git options that run other programs are not allowed")
        base = re.sub(r"[0-9.]+$", "", prog) or prog
        flag = modes.INLINE_CODE.get(base, modes.INLINE_CODE.get(prog))
        if flag is not None:
            if flag == "":
                raise PolicyViolation(f"{prog} runs code typed inline; run a script file the owner can read")
            letter = flag[1]
            for a in raw_args:
                if re.fullmatch(rf"-[A-Za-z]*[{''.join(modes.INLINE_EXTRA.get(base, letter))}].*", a, re.I) \
                        or a.split("=", 1)[0] in modes.INLINE_LONG or \
                        (base in ("deno",) and a == "eval"):
                    raise PolicyViolation(f"{prog} {a} (inline code) is not allowed; run a script file the owner can read")
        for a, low in zip(raw_args, args):
            # options that hand a command line to a shell (zip -TT, rsync -e, tar --use-compress-program=...)
            opts = modes.COMMAND_OPTIONS.get(prog, ())
            shorts = {o[1] for o in opts if len(o) == 2}
            if low.split("=", 1)[0] in opts or (re.fullmatch(r"-[a-z]+", low) and set(low[1:]) & shorts):
                raise PolicyViolation(f"{prog} {a.split('=', 1)[0]} runs another command; not allowed")
            try:
                inner = shlex.split(a.split("=", 1)[-1]) if " " in a else []
            except ValueError:
                inner = []
            if inner and os.path.basename(inner[0]).lower() in modes.LAUNCHERS | set(modes.INLINE_CODE):
                raise PolicyViolation(f"an argument of {prog} starts another program ({inner[0]}); not allowed")
        home = Path.home().resolve()
        for a in argv[1:]:
            a = a.split("=", 1)[-1]
            if not a or a.startswith("-"):
                continue
            path = Path(a).expanduser()
            if not path.is_absolute():
                if "/" not in a and not (self.shell_cwd / a).exists():
                    continue                          # a plain word, not a file
                path = self.shell_cwd / path
            path = path.resolve()
            # a folder that holds protected data (~, /Users, /) may only be listed, never read, copied or archived
            inside = [str(d) for d in self.denied_paths if _is_under(d, path)]
            if inside and prog not in modes.LISTING_PROGRAMS:
                raise PolicyViolation(f"{path} contains protected data ({', '.join(inside)})")
            if _is_under(path, home) and _fold(path) != _fold(home):
                self.check_path(path)                 # the owner's files: readable roots and deny list

    # ---- network -----------------------------------------------------------------------------
    def effective_ollama_url(self) -> str:
        """The Ollama endpoint actually used. The `OLLAMA_URL` env var overrides policy.yaml, but a
        non-loopback address is refused unless network.allow_remote_ollama is true."""
        url = (os.environ.get("OLLAMA_URL") or self.ollama_url).rstrip("/")
        if not is_local_url(url) and not self.allow_remote_ollama:
            raise PolicyViolation(
                f"Ollama at {url} is not on this machine; set network.allow_remote_ollama: true in policy.yaml to allow it")
        return url

    def external_services(self) -> List[dict]:
        """Everything that may leave this machine, for the settings screen and the audit trail."""
        if self.models.get("engine", "llamacpp") == "llamacpp":
            from .engine import PORT
            model = {"service": "llama.cpp", "enabled": True, "local": True, "endpoints": [f"http://127.0.0.1:{PORT}"],
                     "note": "Rozan's own local model server (llama.cpp). The only model path in the code; no cloud API exists."}
        else:
            url = (os.environ.get("OLLAMA_URL") or self.ollama_url).rstrip("/")
            model = {"service": "ollama", "enabled": True, "local": is_local_url(url), "endpoints": [url],
                     "note": "Local language models. The only model path in the code; no cloud API exists."}
        return [
            model,
            {"service": "gmail", "enabled": self.gmail_enabled, "local": False,
             "endpoints": [f"imaps://{self.gmail_imap_host}:993", f"smtps://{self.gmail_smtp_host}:465"],
             "note": "IMAP/SMTP with an app password from the secrets broker. Off: the gmail.* tools do not exist."},
            {"service": "browser", "enabled": self.browser_enabled, "local": False,
             "endpoints": ["Google Chrome (your profiles and sign-ins)"],
             "note": "First visit to each new website asks you; never-visit list: "
                     + (", ".join(self.browser_blocked_hosts) or "empty") + ". Off: no browser.* tools."},
        ]
