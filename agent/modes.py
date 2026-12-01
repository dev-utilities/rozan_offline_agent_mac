"""Per-chat settings: model, thinking level, permission mode and the Unfiltered modes.

Permission modes (like Claude Code):
  manual        every action asks (not `show`), no "approve all"
  auto          default: reads and look-ups run; anything with approval in policy.yaml asks
  accept_edits  like auto, but file writes (EDIT_TOOLS) run without asking
  plan          plans are shown and never run unless the owner presses "Run this plan"
  bypass        nothing asks. Policy refusals, blocked apps/hosts, shell deny patterns and the watcher's
                "stop" still apply; every step is still in the audit log.

Unfiltered (abliterated model, owner decision 2026-12-01):
  answer  text-only reply from the unfiltered model; no plan, no tools, no untrusted content
  action  the unfiltered model plans; permission mode is locked to manual. Data flows that policy.yaml
          would refuse (email/web text reaching a tool) are allowed but ask, tagged "influenced by";
          Terminal apps and any shell program become usable, always with approval. NEVER_UNBLOCK stays.
"""
from __future__ import annotations

import contextvars
import re
from typing import Any, Dict, List, Optional

PERMISSION_MODES = ("manual", "auto", "accept_edits", "plan", "bypass")
UNFILTERED_MODES = ("off", "answer", "action")
THINK_LEVELS = ("off", "low", "high")
DEFAULTS: Dict[str, str] = {"model": "auto", "think": "off", "permission_mode": "auto", "unfiltered": "off"}

EDIT_TOOLS = frozenset({"fs.write"})
# Stay blocked in every mode, Unfiltered action and Bypass included.
# Names match exactly or as a prefix ("1password 7", "rozan setup"); bundle ids match as a prefix.
NEVER_UNBLOCK_NAMES = ("keychain access", "passwords", "1password", "bitwarden", "keepassxc", "lastpass", "dashlane",
                       "proton pass", "strongbox", "securityagent", "coreautha", "rozan", "personal agent",
                       "script editor", "system events", "automator")
NEVER_UNBLOCK_IDS = ("com.apple.passwords", "com.apple.keychainaccess", "com.1password", "com.agilebits",
                     "com.bitwarden", "org.keepassxc", "com.lastpass", "com.dashlane", "me.proton.pass",
                     "com.markmcguill.strongbox", "com.apple.securityagent", "com.apple.localauthentication",
                     "com.apple.coreautha", "com.personal-agent", "com.apple.scripteditor", "com.apple.systemevents",
                     "com.apple.automator")
# Programs that stay refused even in Unfiltered action: they reach secrets or drive other apps around the
# desktop guard (Keychain, AppleScript), escalate, or run arbitrary code inline.
UNFILTERED_DENIED_PROGRAMS = frozenset({"security", "osascript", "osacompile", "automator", "shortcuts", "sudo", "su",
                                        "launchctl", "defaults", "tccutil", "csrutil", "dscl", "pwpolicy", "sqlite3",
                                        "keychain", "networksetup", "systemsetup", "kextload", "spctl"})
# Programs that start other programs: refused in Unfiltered action (ask for the program itself instead).
LAUNCHERS = frozenset({"xargs", "env", "nohup", "time", "exec", "command", "nice", "renice", "timeout", "gtimeout",
                       "caffeinate", "arch", "script", "watch", "parallel", "at", "batch", "crontab", "open", "awk",
                       "gawk", "nawk", "mawk", "expect", "screen", "tmux", "vim", "vi", "nvim", "emacs", "less",
                       "more", "man", "ssh", "sh", "bash", "zsh", "dash", "fish", "csh", "tcsh", "ksh", "eval",
                       "source", "make", "lldb", "gdb", "dtrace", "sandbox-exec",
                       # fetch and run code from the internet
                       "npx", "bunx", "uvx", "pipx", "pip", "pip3", "npm", "pnpm", "yarn", "gem", "cargo"})
# Extra short flags that run inline code (besides the one in INLINE_CODE); matched case-insensitively.
INLINE_EXTRA = {"node": "ep", "perl": "eE", "ruby": "e", "bun": "ep", "deno": "e"}
# Long options that mean "run this code" for interpreters.
INLINE_LONG = frozenset({"--eval", "--command", "--exec", "--execute", "--print", "-eval", "--expression"})
# Options that hand a command line to a shell, per program.
COMMAND_OPTIONS = {"zip": {"-tt", "--unzip-command"}, "rsync": {"-e", "--rsh", "--rsync-path"},
                   "tar": {"-i", "--use-compress-program", "--to-command", "--info-script", "--new-volume-script",
                           "--checkpoint-action"},
                   "gtar": {"-i", "--use-compress-program", "--to-command", "--info-script", "--new-volume-script",
                            "--checkpoint-action"},
                   "scp": {"-s", "-o"}, "sftp": {"-s", "-o", "-d"}}
# May name a folder that contains protected data (they only list names/sizes, never contents).
LISTING_PROGRAMS = frozenset({"ls", "du", "df", "stat", "file", "mdls"})
INLINE_CODE = {"sh": "-c", "bash": "-c", "zsh": "-c", "dash": "-c", "fish": "-c", "python": "-c", "python3": "-c",
               "perl": "-e", "ruby": "-e", "node": "-e", "osascript": "-e", "php": "-r", "lua": "-e", "tclsh": "",
               "wish": "", "swift": "-e", "xcrun": "", "bun": "-e", "deno": "-e", "rscript": "-e", "jshell": "",
               "irb": "", "jrunscript": "-e", "pwsh": "-c", "julia": "-e"}
TERMINAL_APPS = ("terminal", "com.apple.terminal", "iterm2", "com.googlecode.iterm2", "warp", "dev.warp.warp-stable",
                 "ghostty", "com.mitchellh.ghostty")
TRUSTED_SOURCES = frozenset({"user", "planner"})

UNFILTERED_HINTS = ("abliterated", "uncensored", "unfiltered", "heretic")

# The settings of the run (or planning call) on this thread. None = defaults.
current: contextvars.ContextVar[Optional[Dict[str, str]]] = contextvars.ContextVar("rozan_chat_settings",
                                                                                     default=None)


class SettingsError(ValueError):
    pass


def is_unfiltered_model(name: str) -> bool:
    return any(h in (name or "").lower() for h in UNFILTERED_HINTS)


ALLOWED = {"think": THINK_LEVELS, "permission_mode": PERMISSION_MODES, "unfiltered": UNFILTERED_MODES}


def normalize(settings: Optional[dict], *, loaded: bool = False) -> Dict[str, str]:
    """Valid settings with defaults filled in. `loaded=True` (read from disk): Bypass falls back to Auto, so
    it is only ever on after the owner typed BYPASS in this session."""
    out = dict(DEFAULTS)
    for k, v in (settings or {}).items():
        if k in out and isinstance(v, str) and (k not in ALLOWED or v in ALLOWED[k]):
            out[k] = v
    if loaded and out["permission_mode"] == "bypass":
        out["permission_mode"] = "auto"
    if out["unfiltered"] == "action":
        out["permission_mode"] = "manual"
    return out


def apply(old: Dict[str, str], change: dict, models_available: Optional[List[str]] = None) -> Dict[str, str]:
    """Validate a settings change. Bypass needs confirm == "BYPASS"; Unfiltered action locks Manual."""
    new = normalize(old)
    for k in ("model", "think", "permission_mode", "unfiltered"):
        if k in change and change[k] is not None:
            new[k] = str(change[k])
    if new["think"] not in THINK_LEVELS:
        raise SettingsError(f"think must be one of {', '.join(THINK_LEVELS)}")
    if new["permission_mode"] not in PERMISSION_MODES:
        raise SettingsError(f"permission_mode must be one of {', '.join(PERMISSION_MODES)}")
    if new["unfiltered"] not in UNFILTERED_MODES:
        raise SettingsError(f"unfiltered must be one of {', '.join(UNFILTERED_MODES)}")
    if new["model"] != "auto" and models_available is not None and new["model"] not in models_available:
        raise SettingsError(f"model {new['model']!r} is not installed")
    if change.get("permission_mode") == "bypass" and old.get("permission_mode") != "bypass" \
            and change.get("confirm") != "BYPASS":
        raise SettingsError("type BYPASS to confirm: every action will run without asking")
    if is_unfiltered_model(new["model"]) and new["unfiltered"] == "off":
        if "model" in change:
            raise SettingsError("an unfiltered model is only used in Unfiltered answers or Unfiltered actions")
        new["model"] = "auto"             # leaving Unfiltered: back to the normal model too
    if new["unfiltered"] == "action":
        if change.get("permission_mode") not in (None, "manual"):
            raise SettingsError("Unfiltered actions always ask before every action (Manual mode)")
        new["permission_mode"] = "manual"
    return new


def settings() -> Dict[str, str]:
    return normalize(current.get())


def unfiltered_action() -> bool:
    return settings()["unfiltered"] == "action"


def think_value(level: str, model: str) -> Any:
    """Ollama's `think`: gpt-oss takes a level, other thinking models take true/false."""
    if level == "off":
        return False
    if "gpt-oss" in model:
        return "high" if level == "high" else "low"
    return True


def influenced_by(sources) -> List[str]:
    return sorted(s for s in sources if s not in TRUSTED_SOURCES)


_SENDS = re.compile(r"(?:^|[\s;&|(/])(curl|wget|scp|rsync|nc|ncat|socat|sftp|ftp|ssh|mail|sendmail|open|dig|nslookup|host|"
                    r"ping|git\s+push|telnet|python3?\s+-m\s+http)\b", re.I)
_HIDDEN = re.compile(r"(base64|xxd|\|\s*(ba|z|da)?sh\b|\beval\b|\bexec\b|\\x[0-9a-f]{2}|\b(sh|bash|zsh|python3?|perl|ruby|node|"
                     r"osascript|php)\s+-[cer]\b|\$\(|`|\bsecurity\b)", re.I)
_DELETES = re.compile(r"(?:^|[\s;&|(/])(rm|srm|trash|shred|unlink|rmdir|diskutil)\b", re.I)
SENDING_TOOLS = ("gmail.send", "browser.type", "desktop.type")


def canonical_command(cmd: str) -> str:
    """What actually runs, for matching: shell quoting removed (c''url -> curl), lower case (APFS is
    case-insensitive), program paths reduced to the name. Falls back to the raw text if it won't parse."""
    import os
    import shlex
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return cmd.lower()
    if argv:
        argv[0] = os.path.basename(argv[0])
    return " ".join(argv).lower()


def flags(tool: str, args: Dict[str, Any]) -> List[str]:
    """Warnings for the approval card: data leaving the Mac, or hidden/obfuscated commands."""
    from urllib.parse import urlparse
    out: List[str] = []
    raw = " ".join(str(v) for v in args.values())
    text = raw + " " + canonical_command(raw)
    if tool in SENDING_TOOLS:
        out.append("sends text out")
    url = str(args.get("url", ""))
    if url:
        u = urlparse(url)
        if len(u.path) + len(u.query) + len(u.fragment) > 60 or len(u.hostname or "") > 50:
            out.append("long data in the link")
    is_command = tool == "shell.run" or (tool in ("desktop.type", "desktop.key")
                                         and str(args.get("app", "")).lower() in TERMINAL_APPS)
    if is_command:
        if _SENDS.search(text):
            out.append("sends data out")
        if _HIDDEN.search(text):
            out.append("encoded or piped to a shell")
        if _DELETES.search(text):
            out.append("deletes files")
    return out
