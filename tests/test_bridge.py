"""Chrome bridge: socket round trip, native-host framing, and the browser tools' safety checks."""
import io
import json
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent.bridge import Bridge, BridgeError
from agent.policy import PolicyViolation
from agent.tools import Registry
from bridge import native_host

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def bridge():
    d = Path(tempfile.mkdtemp(prefix="pa", dir="/tmp"))      # short path: Unix sockets have a 104-char limit
    b = Bridge(d / "b.sock", labels_path=d / "labels.json", extension_version="").start()   # no update notices
    yield b
    b.stop()


def fake_extension(path, handler, instance="inst-chrome-1", browser="Google Chrome"):
    """Plays the native host + extension: answers each command with handler(cmd, args)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(str(path))
    s.sendall((json.dumps({"hello": "0.2.0", "instance": instance, "browser": browser}) + "\n").encode())

    def loop():
        for line in s.makefile("rb"):
            msg = json.loads(line)
            if "id" not in msg:
                continue                      # a notice (run started/ended), not a command
            try:
                reply = {"id": msg["id"], "ok": True, "result": handler(msg["cmd"], msg["args"])}
            except Exception as e:
                reply = {"id": msg["id"], "ok": False, "error": str(e)}
            s.sendall((json.dumps(reply) + "\n").encode())
    threading.Thread(target=loop, daemon=True).start()
    return s


def wait_connected(b, n=1):
    for _ in range(100):
        if len(b.browsers()) >= n:
            return
        time.sleep(0.01)
    raise AssertionError("not connected")


def test_round_trip_errors_and_disconnect(bridge):
    with pytest.raises(BridgeError, match="no browser is connected"):
        bridge.call("ping")
    s = fake_extension(bridge.path, lambda cmd, args: {"pong": True} if cmd == "ping" else (_ for _ in ()).throw(RuntimeError("nope")))
    wait_connected(bridge)
    assert bridge.call("ping") == {"pong": True} and bridge.extension_version == "0.2.0"
    with pytest.raises(BridgeError, match="nope"):
        bridge.call("other")
    s.shutdown(socket.SHUT_RDWR)
    s.close()
    for _ in range(100):
        if not bridge.connected():
            break
        time.sleep(0.01)
    assert not bridge.connected()


def test_socket_is_private(bridge):
    assert oct(bridge.path.stat().st_mode & 0o777) == "0o600"


def test_native_host_framing():
    msg = {"id": 3, "ok": True, "result": "é"}
    out = io.BytesIO()
    native_host.write_chrome(out, msg, threading.Lock())
    out.seek(0)
    assert native_host.read_chrome(out) == msg
    assert native_host.read_chrome(io.BytesIO(b"")) is None
    (n,) = struct.unpack("<I", out.getvalue()[:4])
    assert n == len(out.getvalue()) - 4


@pytest.fixture
def tools(bridge, policy, monkeypatch):
    from agent.tools import browser as browser_tool
    monkeypatch.setattr(browser_tool, "get_bridge", lambda: bridge)
    policy.browser_blocked_hosts = ["paypal.com"]
    reg = Registry()
    browser_tool.register(reg, policy)
    return reg


def test_click_checks_the_target_first_and_never_follows_a_blocked_link(bridge, tools):
    calls = []

    def ext(cmd, args):
        calls.append(cmd)
        if cmd == "resolve":
            return {"tag": "a", "label": args["target"], "href": "https://www.paypal.com/pay" if args["target"] == "Pay" else "",
                    "matches": 1, "page": "https://mail.google.com/"}
        return {"clicked": True}
    fake_extension(bridge.path, ext)
    wait_connected(bridge)
    out = tools.get("browser.click").fn(target="Archive")
    assert calls == ["resolve", "click"] and out["clicked"]["label"] == "Archive"
    calls.clear()
    with pytest.raises(PolicyViolation, match="never-visit"):
        tools.get("browser.click").fn(target="Pay")
    assert calls == ["resolve"]                              # resolved, checked, not clicked


def test_click_and_type_need_the_extension(tools):
    from agent.bridge import BridgeError
    with pytest.raises(BridgeError):
        tools.get("browser.click").fn(target="Archive")
    with pytest.raises(BridgeError):
        tools.get("browser.screenshot").fn()


def test_open_goes_through_the_extension_and_refuses_blocked_hosts(bridge, tools):
    fake_extension(bridge.path, lambda cmd, args: {"tabId": 1, "url": args.get("url"), "title": "t"})
    wait_connected(bridge)
    assert tools.get("browser.open").fn(url="https://mail.google.com/")["url"] == "https://mail.google.com/"
    with pytest.raises(PolicyViolation):
        tools.get("browser.open").fn(url="https://paypal.com/")


def test_several_browsers_must_be_named(bridge):
    fake_extension(bridge.path, lambda c, a: {"who": "work"}, instance="aaaa1111-work", browser="Google Chrome")
    fake_extension(bridge.path, lambda c, a: {"who": "brave"}, instance="bbbb2222-brave", browser="Brave")
    wait_connected(bridge, 2)
    with pytest.raises(BridgeError, match="several browsers"):
        bridge.call("ping")
    assert bridge.call("ping", browser="Brave") == {"who": "brave"}
    assert bridge.call("ping", browser="chrome") == {"who": "work"}           # "Google " prefix optional
    assert bridge.call("ping", browser="bbbb2222") == {"who": "brave"}        # id prefix
    bridge.set_label("aaaa1111-work", "Work Chrome")
    assert bridge.call("ping", browser="work chrome") == {"who": "work"}
    assert {b["label"] for b in bridge.browsers()} == {"Work Chrome", ""}
    with pytest.raises(BridgeError, match="no connected browser"):
        bridge.call("ping", browser="Safari")


def test_two_profiles_of_the_same_browser_need_a_label(bridge):
    fake_extension(bridge.path, lambda c, a: 1, instance="cccc3333", browser="Google Chrome")
    fake_extension(bridge.path, lambda c, a: 2, instance="dddd4444", browser="Google Chrome")
    wait_connected(bridge, 2)
    with pytest.raises(BridgeError, match="2 browsers match"):
        bridge.call("ping", browser="Google Chrome")
    bridge.set_label("dddd4444", "Personal")
    assert bridge.call("ping", browser="Personal") == 2


def test_only_the_browser_tools_talk_to_the_extension():
    """Every extension interaction must go through agent/tools/browser.py (policy, approval, audit)."""
    offenders = []
    for path in (ROOT / "agent").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel in ("agent/tools/browser.py", "agent/bridge.py"):
            continue
        text = path.read_text()
        if ".call(" in text and "bridge" in text and "get_bridge().call" in text.replace(" ", ""):
            offenders.append(rel)
        if "bridge.call(" in text or "_bridge.call(" in text:
            offenders.append(rel)
    assert offenders == []


def test_stop_events_reach_the_agent_and_run_state_reaches_every_browser(bridge):
    events = []
    bridge.on_event = lambda iid, ev: events.append((iid, ev))
    s = fake_extension(bridge.path, lambda c, a: {})
    wait_connected(bridge)
    s.sendall(b'{"event": "stop", "how": "esc"}\n{"event": "open", "url": "https://x.test"}\n')
    for _ in range(100):
        if events:
            break
        time.sleep(0.01)
    time.sleep(0.05)
    assert events == [("inst-chrome-1", {"event": "stop", "how": "esc"})]      # only "stop"; nothing else

    # an event from a connection that never said hello is ignored
    anon = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    anon.connect(str(bridge.path))
    anon.sendall(b'{"event": "stop"}\n')
    time.sleep(0.05)
    assert len(events) == 1

    # run state is broadcast, and repeated to a browser that connects mid-run
    got = []
    raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    raw.connect(str(bridge.path))
    raw.sendall(b'{"hello": "0.4.0", "instance": "late", "browser": "Brave"}\n')
    wait_connected(bridge, 2)
    bridge.notify({"event": "run", "active": True})
    reader = raw.makefile("rb")
    got.append(json.loads(reader.readline()))
    late = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    late.connect(str(bridge.path))
    late.sendall(b'{"hello": "0.4.0", "instance": "later", "browser": "Arc"}\n')
    got.append(json.loads(late.makefile("rb").readline()))
    assert got == [{"event": "run", "active": True}] * 2


def test_click_and_type_send_the_planners_target_as_the_cursor_label(bridge, tools):
    seen = []

    def ext(cmd, args):
        seen.append((cmd, args))
        if cmd == "resolve":
            return {"tag": "button", "label": "page text", "href": "", "matches": 1, "page": "https://a.test/"}
        return {"ok": True}
    fake_extension(bridge.path, ext)
    wait_connected(bridge)
    tools.get("browser.click").fn(target="Archive")
    tools.get("browser.type").fn(target="Search mail", text="hi", submit=True)
    assert seen[1] == ("click", {"label": "Archive"})
    assert seen[3] == ("type", {"text": "hi", "submit": True, "label": "Search mail"})


def test_extension_acts_only_in_its_tab_group_and_stop_needs_real_input():
    """Static checks on the extension source: the parts that keep its safety properties."""
    manifest = json.loads((ROOT / "extension/manifest.json").read_text())
    assert "tabGroups" in manifest["permissions"]
    bg = (ROOT / "extension/background.js").read_text()
    handlers = bg[bg.index("const HANDLERS"):]
    for cmd in ("resolve", "click", "type"):
        body = handlers[handlers.index(f"  {cmd}: async"):]
        body = body[:body.index("\n  },")]
        assert "await actTab()" in body, f"{cmd} must refuse tabs outside Rozan's group"
    assert "sender.id !== chrome.runtime.id" in bg and "inRozanGroup(sender.tab)" in bg
    ov = (ROOT / "extension/overlay.js").read_text()
    assert ov.count("e.isTrusted") == 2                      # Stop button and Esc: real input only
    assert "mode: 'closed'" in ov and "innerHTML" not in ov.split("label.textContent")[1]


def test_snapshot_offers_refs_and_a_picked_option_clicks_that_element(bridge, tools):
    seen = []

    def ext(cmd, args):
        seen.append((cmd, args))
        if cmd == "snapshot":
            return {"url": "https://a.test/", "title": "A", "elements": [
                {"ref": "e1", "role": "button", "name": "Archive  now", "in_view": True},
                {"ref": "e2", "role": "text<box>", "name": "Search", "in_view": True},
                {"ref": "x; drop", "role": "button", "name": "bad ref"}]}
        if cmd == "resolve":
            return {"ref": args.get("ref"), "tag": "button", "label": "Archive now", "href": "", "matches": 1, "page": "https://a.test/"}
        return {"clicked": True, "method": "cdp"}
    fake_extension(bridge.path, ext)
    wait_connected(bridge)
    snap = tools.get("browser.snapshot").fn()
    assert snap["options"] == ["e1 · button · Archive now", "e2 · textbox · Search"]      # junk ref dropped
    out = tools.get("browser.click").fn(target=snap["options"][0])
    assert seen[1] == ("resolve", {"target": "", "kind": "control", "index": None, "ref": "e1", "refName": "Archive now"})
    assert seen[2] == ("click", {"label": "Archive now"}) and out["method"] == "cdp"
    tools.get("browser.type").fn(target="e2", text="x")                                     # a bare ref works too
    assert seen[3][1]["ref"] == "e2" and seen[3][1]["refName"] is None and seen[4][1]["label"] == "e2"


def test_screenshot_needs_a_png_and_saves_it(bridge, tools, monkeypatch, tmp_path):
    from agent.tools import browser as browser_tool
    monkeypatch.setattr(browser_tool, "SHOTS", tmp_path)
    reply = {"dataUrl": "data:image/png;base64," + __import__("base64").b64encode(b"\x89PNG..").decode(), "url": "https://a.test/", "title": "A"}
    fake_extension(bridge.path, lambda c, a: reply)
    wait_connected(bridge)
    out = tools.get("browser.screenshot").fn()
    assert Path(out["path"]).read_bytes() == b"\x89PNG.." and out["title"] == "A"
    reply["dataUrl"] = "data:text/html;base64,PGgxPg=="
    with pytest.raises(BridgeError, match="no PNG"):
        tools.get("browser.screenshot").fn()


def test_snapshot_is_read_only_and_click_type_keep_approval(policy):
    assert policy.tool("browser.snapshot").approval is False
    for t in ("browser.click", "browser.type"):
        tp = policy.tool(t)
        assert tp.approval is True and tp.allow_sources == frozenset({"user", "planner"})


def test_real_input_only_in_rozan_tabs_and_released_after_the_run():
    manifest = json.loads((ROOT / "extension/manifest.json").read_text())
    assert {"debugger", "tabGroups"} <= set(manifest["permissions"])
    bg = (ROOT / "extension/background.js").read_text()
    assert bg.count("chrome.debugger.attach(") == 1                       # only inside cdp()
    import re
    handlers = bg[bg.index("const HANDLERS"):]
    bodies = dict(zip(re.findall(r"\n  (\w+): async", handlers), re.split(r"\n  \w+: async", handlers)[1:]))
    assert [c for c, body in bodies.items() if "realClick(" in body or "cdp(" in body] == ["click", "type"]
    for c in ("click", "type"):
        assert "await actTab()" in bodies[c]
    run_event = bg[bg.index("async function onAgentEvent"):].split("\n}\n")[0]
    assert "releaseAll()" in run_event                                     # detached when the run ends
    assert "data-pa-target" not in bg and "data-rozan-ref" not in bg       # targets/refs out of the page's reach


def _first_line(version, expected):
    d = Path(tempfile.mkdtemp(prefix="pa", dir="/tmp"))
    b = Bridge(d / "b.sock", labels_path=d / "labels.json", extension_version=expected).start()
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(b.path))
        s.settimeout(0.5)
        s.sendall((json.dumps({"hello": version, "instance": "i1", "browser": "Google Chrome"}) + "\n").encode())
        try:
            return json.loads(s.makefile("rb").readline() or b"null")
        except (socket.timeout, OSError):
            return None
        finally:
            s.close()
    finally:
        b.stop()


def test_an_older_extension_is_told_to_reload_itself():
    assert _first_line("0.5.5", "0.5.6") == {"event": "update", "version": "0.5.6"}
    assert _first_line("0.5.10", "0.5.9") is None          # numeric, not text, comparison
    assert _first_line("0.5.6", "0.5.6") is None


def test_the_shipped_extension_version_is_read_from_its_manifest():
    from agent.bridge import bundled_extension_version
    assert bundled_extension_version() == json.loads((ROOT / "extension" / "manifest.json").read_text())["version"]
