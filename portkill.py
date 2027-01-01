#!/usr/bin/env python3
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

USER_RE = re.compile(r'\("((?:[^"\\]|\\.)*)",pid=(\d+)')
C_FLAG = re.compile(r"-[a-zA-Z]*c[a-zA-Z]*")
SHELLS = {"bash", "zsh", "fish", "sh", "dash", "ksh", "tcsh", "nu"}
HOSTS = {"claude", "droid", "codex", "gemini", "opencode", "aider", "amp", "cursor-agent",
         "goose", "crush", "code", "cursor", "zed", "windsurf", "apex-code", "prime-agent"}
RUNNERS = {"make", "npm", "npx", "pnpm", "yarn", "bun", "bunx", "deno", "node", "tsx",
           "ts-node", "python", "uv", "uvicorn", "gunicorn", "celery", "flask", "fastapi",
           "hypercorn", "daphne", "vite", "next", "nodemon", "turbo", "cargo", "go", "air",
           "ruby", "rails", "bundle", "php", "java", "gradle", "mvn", "docker-compose",
           "dotnet", "just", "task", "honcho", "foreman", "overmind", "watchexec"}
MARKERS = (".git", "package.json", "pyproject.toml", "Makefile", "Cargo.toml", "go.mod",
           "docker-compose.yml", "compose.yaml", "Gemfile", "composer.json",
           "requirements.txt")


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    name: str
    cmdline: str  # shlex-joined argv, so paths with spaces survive a round trip
    cwd: str | None
    service: bool = False  # lives in a systemd `.service` cgroup, so not a terminal leftover


class Origin(Enum):
    TERMINAL = "terminal"
    ORPHAN = "orphan"
    AGENT = "agent"
    APP = "app"
    SERVICE = "service"


@dataclass(frozen=True)
class Job:
    root: Proc
    procs: tuple[Proc, ...]
    ports: tuple[int, ...]
    origin: Origin
    project: str | None


# ---- pure core -------------------------------------------------------------

def argv(p: Proc) -> list[str]:
    try:
        return shlex.split(p.cmdline)
    except ValueError:
        return p.cmdline.split()


def _base(path: str, strip_version=False) -> str:
    base = path.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"[\d.]+$", "", base) if strip_version else base


def boundary(p: Proc | None) -> Origin | None:
    if p is None or p.pid <= 1 or p.name == "systemd":
        return Origin.ORPHAN
    args = argv(p) or [p.name]
    # `sh -c '...'` and `bash script.sh` belong to a job; only a bare shell is a terminal.
    if p.name in SHELLS and all(a[:1] == "-" and not C_FLAG.fullmatch(a) for a in args[1:]):
        return Origin.TERMINAL
    names = {p.name, _base(args[0])}
    if len(args) > 1 and _base(args[0], True) in {"node", "bun", "python"}:
        names.add(_base(args[1]))  # script hosts (gemini, amp, aider) run as node/python
    return Origin.AGENT if names & HOSTS else None


def is_dev_runner(p: Proc) -> bool:
    a0 = (argv(p) or [p.name])[0]
    return ("/.venv/bin/" in "/" + a0 or "/node_modules/.bin/" in "/" + a0
            or _base(a0, True) in RUNNERS)


def project_of(cwd: str | None, home: str, is_project_dir: Callable[[str], bool],
               is_repo: Callable[[str], bool]) -> str | None:
    home = home.rstrip("/")
    if not cwd or not cwd.startswith(home + "/"):
        return None
    d, outermost = cwd.rstrip("/"), None
    while d != home:
        if is_repo(d):
            return d
        if is_project_dir(d):
            outermost = d
        d = os.path.dirname(d)
    return outermost


def is_glue(p: Proc) -> bool:
    return is_dev_runner(p) or (p.name in SHELLS and boundary(p) is None)


def _subtree(root: int, procs: dict[int, Proc], kids: dict[int, list[int]],
             edge: dict[int, Origin | None]) -> list[int]:
    out, todo = [], [root]
    while todo:
        pid = todo.pop()
        out.append(pid)
        todo += [k for k in kids.get(pid, ()) if edge[k] is None and k not in out]
    return sorted(out)


def _index(procs: dict[int, Proc]):
    kids: dict[int, list[int]] = {}
    for p in procs.values():
        kids.setdefault(p.ppid, []).append(p.pid)
    return kids, {pid: boundary(p) for pid, p in procs.items()}


def group(procs: dict[int, Proc]) -> dict[int, tuple[Origin, list[int]]]:
    """Root pid -> (origin, member pids). Every non-boundary process lands in exactly one job.

    Only dev runners and `sh -c` glue own their subtree. Anything else (cinnamon-session, a
    GUI app) is a job of just itself, so a port held by one desktop app can never pull the
    whole session into a Stop.
    """
    kids, edge = _index(procs)
    todo = [(pid, edge.get(p.ppid) or Origin.ORPHAN) for pid, p in procs.items()
            if edge[pid] is None and (p.ppid not in procs or edge[p.ppid] is not None)]
    out = {}
    while todo:
        pid, origin = todo.pop()
        if origin is Origin.ORPHAN and procs[pid].service:
            origin = Origin.SERVICE
        if is_glue(procs[pid]):
            out[pid] = (origin, _subtree(pid, procs, kids, edge))
        else:
            out[pid] = (origin, [pid])
            todo += [(k, Origin.APP) for k in kids.get(pid, ()) if edge[k] is None]
    return out


def find_jobs(procs: dict[int, Proc], listeners: dict[int, set[int]], home: str,
              is_project_dir: Callable[[str], bool],
              is_repo: Callable[[str], bool] = lambda d: False) -> list[Job]:
    jobs = []
    for r, (origin, pids) in group(procs).items():
        root, members = procs[r], tuple(procs[p] for p in pids)
        ports = tuple(sorted({port for p in pids for port in listeners.get(p, ())}))
        cwd = root.cwd or next((p.cwd for p in members if p.cwd), None)
        project = project_of(cwd, home, is_project_dir, is_repo)
        if ports or (origin in (Origin.TERMINAL, Origin.ORPHAN) and project
                     and is_dev_runner(root)):
            jobs.append(Job(root, members, ports, origin, project))
    return jobs


def kill_targets(job: Job, procs: dict[int, Proc]) -> list[int]:
    """The root's current job (if the root pid wasn't reused) plus known pids not reused."""
    targets = {p.pid for p in job.procs if p.pid in procs and procs[p.pid].name == p.name}
    root = procs.get(job.root.pid)
    if root and root.name == job.root.name:
        kids, edge = _index(procs)
        targets |= set(_subtree(root.pid, procs, kids, edge) if is_glue(root) else [root.pid])
    return sorted(targets)


def short_cmd(p: Proc, limit: int = 60) -> str:
    args = argv(p) or [p.name]
    args[0] = _base(args[0])
    if len(args) > 1 and args[1].startswith("/"):
        args[1] = _base(args[1])
    text = shlex.join(args)
    return text if len(text) <= limit else text[:limit - 1] + "…"


# ---- boundary --------------------------------------------------------------

def parse_ss(text: str) -> dict[int, tuple[set[str], set[tuple[int, str]]]]:
    out: dict[int, tuple[set[str], set[tuple[int, str]]]] = {}
    for line in text.splitlines():
        fields = line.split(None, 5)
        if len(fields) < 6 or "users:(" not in fields[5]:
            continue
        addr, _, port = fields[3].rpartition(":")
        if not port.isdigit():
            continue
        users = {(int(pid), name) for name, pid in USER_RE.findall(fields[5])}
        if not users:
            continue
        addrs, pids = out.setdefault(int(port), (set(), set()))
        addrs.add(addr)
        pids |= users
    return out


def read_listeners() -> dict[int, set[int]]:
    try:
        text = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True,
                              timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    out: dict[int, set[int]] = {}
    for port, (_, users) in parse_ss(text).items():
        for pid, _ in users:
            out.setdefault(pid, set()).add(port)
    return out


def read_procs() -> dict[int, Proc]:
    uid, out = os.getuid(), {}
    for entry in filter(str.isdigit, os.listdir("/proc")):
        try:
            if os.stat(f"/proc/{entry}").st_uid != uid:
                continue
            with open(f"/proc/{entry}/stat") as f:
                head, _, tail = f.read().rpartition(")")  # comm may contain ")" and spaces
            with open(f"/proc/{entry}/cmdline", "rb") as f:
                args = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
            state, ppid = tail.split()[:2]
        except (OSError, ValueError):
            continue
        if state == "Z":
            continue
        try:
            cwd = os.readlink(f"/proc/{entry}/cwd")
        except OSError:
            cwd = None
        try:
            with open(f"/proc/{entry}/cgroup") as f:
                service = f.read().strip().endswith(".service")
        except OSError:
            service = False
        # npm/node rewrite their title into one string ("npm run dev"); real paths stay whole.
        if len(args) == 1 and " " in args[0] and not os.path.exists(args[0]):
            args = args[0].split()
        name = head.partition("(")[2]
        out[int(entry)] = Proc(int(entry), int(ppid), name, shlex.join(args or [name]), cwd,
                               service)
    return out


def has_marker(d: str) -> bool:
    return any(os.path.exists(os.path.join(d, m)) for m in MARKERS)


def snapshot() -> list[Job]:
    jobs = find_jobs(read_procs(), read_listeners(), os.path.expanduser("~"), has_marker,
                     lambda d: os.path.exists(os.path.join(d, ".git")))
    jobs = [j for j in jobs if all(p.pid != os.getpid() for p in j.procs)]
    return sorted(jobs, key=lambda j: (j.project is None, j.project or "",
                                       j.ports[0] if j.ports else 1 << 17, j.root.pid))


def _alive(pid: int) -> bool:
    # A zombie still answers kill(pid, 0) until its parent reaps it, so read the state.
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rpartition(")")[2].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def terminate(job: Job) -> str | None:
    pids, denied = kill_targets(job, read_procs()), set()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                denied.add(pid)
        deadline = time.monotonic() + 2
        while pids and time.monotonic() < deadline:
            pids = [p for p in pids if p not in denied and _alive(p)]
            time.sleep(0.05)
        if not pids:
            break
    if denied:
        return f"Permission denied for PID {', '.join(map(str, sorted(denied)))}"
    return f"PID {', '.join(map(str, pids))} did not exit" if pids else None


# ---- UI --------------------------------------------------------------------

PALETTES = {
    "light": dict(
        bg="#F6F7F9", surface="#FFFFFF", surface2="#F1F3F7", surface_hover="#F5F6F9",
        ink="#1F2430", muted="#687083", faint="#8A91A1",
        rule="#E2E5EB", rule_strong="#D3D8E0",
        lamp="#C2620A", lamp_ink="#9A4A05", lamp_fill="#B15708", lamp_hover="#9A4A05",
        lamp_text="#FFFFFF", lamp_off="#E4B98F", lamp_wash="alpha(#C2620A, 0.08)",
        lamp_row="alpha(#C2620A, 0.05)", lamp_row_hover="alpha(#C2620A, 0.08)",
        lamp_line="alpha(#C2620A, 0.28)",
        stop="#C42B1C", stop_wash="alpha(#C42B1C, 0.08)", stop_line="alpha(#C42B1C, 0.35)",
        hover="alpha(#1F2430, 0.045)", input="#FFFFFF", badge_bg="#EEF1F5",
        badge_ink="#3A4354", disabled="#A9AFBB", shadow="alpha(#1F2430, 0.07)",
        focus="#2F6FED", focus_ring="alpha(#2F6FED, 0.22)",
    ),
    "dark": dict(
        bg="#1C2029", surface="#222733", surface2="#2A303E", surface_hover="#2B3240",
        ink="#E6E9EF", muted="#9BA3B4", faint="#7F8798",
        rule="#303746", rule_strong="#3E4657",
        lamp="#F0A24A", lamp_ink="#F5B566", lamp_fill="#F0A24A", lamp_hover="#F5B566",
        lamp_text="#1C2029", lamp_off="#5C4630", lamp_wash="alpha(#F0A24A, 0.10)",
        lamp_row="alpha(#F0A24A, 0.055)", lamp_row_hover="alpha(#F0A24A, 0.085)",
        lamp_line="alpha(#F0A24A, 0.30)",
        stop="#FF7A6B", stop_wash="alpha(#FF7A6B, 0.13)", stop_line="alpha(#FF7A6B, 0.40)",
        hover="alpha(#E6E9EF, 0.055)", input="#191D26", badge_bg="#2C3342",
        badge_ink="#C3CAD8", disabled="#5A6170", shadow="alpha(#000000, 0.28)",
        focus="#8AB4FF", focus_ring="alpha(#8AB4FF, 0.28)",
    ),
}
CSS = b"""
window { background-color: @pk_bg; color: @pk_ink;
         font-family: Inter, "Adwaita Sans", Cantarell, sans-serif; }
list { background: none; color: @pk_ink; }
row { padding: 0; border: none; background: none; }
row:hover { background-color: @pk_hover; }

headerbar { background-color: @pk_bg; background-image: none; border: none;
            border-bottom: 1px solid @pk_rule; box-shadow: none; min-height: 56px;
            padding: 0 8px; }
.app-title { font-size: 15px; font-weight: 700; color: @pk_ink; }
.app-subtitle { font-size: 11.5px; color: @pk_muted; }
button.icon-button { background: none; background-image: none; border: 1px solid transparent;
                     box-shadow: none; text-shadow: none; padding: 6px; border-radius: 9px;
                     color: @pk_muted; min-width: 18px; min-height: 18px;
                     transition: background-color 120ms ease, color 120ms ease; }
button.icon-button:hover { background-color: @pk_hover; color: @pk_ink; }
button.icon-button.active { background-color: @pk_surface2; color: @pk_ink; }
button.icon-button:focus { border-color: @pk_focus; background-color: @pk_hover;
                           color: @pk_ink; }

button.sweep { background-image: none; background-color: @pk_lamp_fill; color: @pk_lamp_text;
               border: 1px solid transparent; box-shadow: none; text-shadow: none;
               font-weight: 700; font-size: 12.5px; padding: 6px 14px; border-radius: 999px;
               transition: background-color 120ms ease; }
button.sweep:hover { background-color: @pk_lamp_hover; }
button.sweep:disabled { background-color: @pk_surface2; color: @pk_muted;
                        border-color: @pk_rule; }
button.sweep:focus { border-color: @pk_focus;
                     box-shadow: 0 0 0 3px @pk_focus_ring; }

button.stop { background: none; background-image: none; border: 1px solid @pk_rule;
              box-shadow: none; text-shadow: none; color: @pk_muted; font-weight: 600;
              font-size: 12px; padding: 5px 13px; border-radius: 999px; min-height: 22px;
              transition: background-color 120ms ease, color 120ms ease,
                          border-color 120ms ease; }
button.stop:hover { color: @pk_stop; background-color: @pk_stop_wash;
                    border-color: @pk_stop_line; }
button.stop:active { background-color: @pk_stop_wash; }
button.stop:focus { border-color: @pk_focus;
                    box-shadow: 0 0 0 3px @pk_focus_ring; }
button.stop:disabled { color: @pk_disabled; border-color: @pk_rule;
                       background: none; }
button.stop spinner, button.sweep spinner { color: inherit; }

entry.search-entry { background-color: @pk_input; background-image: none; color: @pk_ink;
                     border: 1px solid @pk_rule; border-radius: 10px; min-height: 38px;
                     padding: 0 12px; box-shadow: none; }
entry.search-entry:focus { border-color: @pk_focus;
                           box-shadow: 0 0 0 3px @pk_focus_ring; }
entry.search-entry image { color: @pk_muted; }

.leftover-banner { background-color: @pk_lamp_wash; border: 1px solid @pk_lamp_line;
                   border-radius: 12px; }
.banner-title { font-size: 13px; font-weight: 700; color: @pk_lamp_ink; }
.banner-body { font-size: 12px; color: @pk_muted; }
.banner-dot { background-color: @pk_lamp; border-radius: 4px; min-width: 8px;
              min-height: 8px; }

button.pill { background: none; background-image: none; border: 1px solid @pk_rule;
              box-shadow: none; text-shadow: none; color: @pk_ink; font-weight: 600;
              font-size: 12px; padding: 6px 14px; border-radius: 999px; }
button.pill:hover { background-color: @pk_hover; }
button.pill:focus { border-color: @pk_focus;
                    box-shadow: 0 0 0 3px @pk_focus_ring; }

.toast { background-color: @pk_ink; color: @pk_bg; padding: 8px 14px;
         border-radius: 999px; font-size: 12px; font-weight: 600;
         box-shadow: 0 4px 16px @pk_shadow; }
.empty-icon { color: @pk_muted; }

.project-card { background-color: @pk_surface; border: 1px solid @pk_rule;
                border-radius: 14px; box-shadow: 0 1px 2px @pk_shadow; }
.project-head { border-bottom: 1px solid @pk_rule; }
.project-badge { background-color: @pk_badge_bg; border: 1px solid @pk_rule;
                 border-radius: 9px; color: @pk_badge_ink; font-size: 13px;
                 font-weight: 700; }
.project { font-size: 14px; font-weight: 700; color: @pk_ink; }
.path { font-family: "JetBrainsMono NF", "JetBrains Mono", monospace; font-size: 11px;
        color: @pk_muted; }
.count { font-size: 11.5px; color: @pk_muted; }

.job-row.sep { border-top: 1px solid @pk_rule; }
.job-row.last { border-radius: 0 0 14px 14px; }
.job-row.leftover { box-shadow: inset 3px 0 @pk_lamp; background-color: @pk_lamp_row; }
.job-row.leftover:hover { background-color: @pk_lamp_row_hover; }

button.port-button { background: none; background-image: none; border: 1px solid transparent;
                     box-shadow: none; text-shadow: none; padding: 4px 8px;
                     border-radius: 10px; min-width: 78px;
                     transition: background-color 120ms ease; }
button.port-button:hover { background-color: @pk_surface_hover;
                           border-color: @pk_rule; }
button.port-button:focus { border-color: @pk_focus;
                           box-shadow: 0 0 0 3px @pk_focus_ring; }
.port-tag { font-family: "JetBrainsMono NF", "JetBrains Mono", monospace; font-size: 9px;
            font-weight: 700; letter-spacing: 1.1px; color: @pk_muted; }
.port-number { font-family: "JetBrainsMono NF", "JetBrains Mono", monospace; font-size: 21px;
               font-weight: 700; font-feature-settings: "tnum"; color: @pk_ink; }
.port-plus { font-family: "JetBrainsMono NF", "JetBrains Mono", monospace; font-size: 10px;
             font-weight: 700; color: @pk_muted; }
.port-none { font-family: "JetBrainsMono NF", "JetBrains Mono", monospace; font-size: 17px;
             color: @pk_muted; }
.job-row.leftover .port-number, .job-row.leftover .port-tag,
.job-row.leftover .port-plus, .job-row.leftover .port-none { color: @pk_lamp_ink; }

.cmd { font-family: "JetBrainsMono NF", "JetBrains Mono", monospace; font-size: 12.5px;
       color: @pk_ink; }
.dot { background-color: @pk_faint; border-radius: 4px; min-width: 7px; min-height: 7px; }
.job-row.leftover .dot { background-color: @pk_lamp; }
.status { font-size: 11.5px; color: @pk_muted; }
.job-row.leftover .status { color: @pk_lamp_ink; font-weight: 600; }
.proc-count { font-size: 11.5px; color: @pk_muted; }
.error { font-size: 11.5px; color: @pk_stop; }

.empty-title { font-size: 17px; font-weight: 700; color: @pk_ink; }
.empty-body { font-size: 12.5px; color: @pk_muted; }
"""


def palette_css(name: str) -> bytes:
    return "".join(f"@define-color pk_{k} {v};\n" for k, v in PALETTES[name].items()).encode()


def is_dark(rgba) -> bool:
    return 0.2126 * rgba.red + 0.7152 * rgba.green + 0.0722 * rgba.blue < 0.5


THEME_DIRS = ("/usr/share/themes", os.path.expanduser("~/.themes"),
              os.path.expanduser("~/.local/share/themes"))
NO_PREFERENCE, PREFER_DARK, PREFER_LIGHT = 0, 1, 2  # org.freedesktop.appearance color-scheme


def theme_for(base: str, scheme: int, exists: Callable[[str], bool]) -> str:
    """The installed variant of `base` matching the system color scheme, else `base`."""
    if scheme == PREFER_DARK:
        options = [base.replace("-Light", "-Dark"), base + "-Dark", base + "-dark"]
    elif scheme == PREFER_LIGHT:
        options = [base.replace("-Dark", "-Light"), base.replace("-Dark", ""),
                   base.replace("-dark", "")]
    else:
        options = []
    return next((t for t in options if t != base and exists(t)), base)


def theme_installed(name: str) -> bool:
    return any(os.path.isdir(os.path.join(d, name, "gtk-3.0")) for d in THEME_DIRS)


STATUS = {Origin.ORPHAN: "Left running", Origin.TERMINAL: "In an open terminal",
          Origin.AGENT: "Started by an agent", Origin.APP: "Desktop app",
          Origin.SERVICE: "Background service"}
APP_ID = "io.github.fchery87.Ports"


def leftovers(jobs: list[Job]) -> list[Job]:
    return [j for j in jobs if j.origin is Origin.ORPHAN]


def summary(jobs: list[Job]) -> str:
    if not jobs:
        return "Nothing running"
    parts = [f"{len(jobs)} running"]
    left = len(leftovers(jobs))
    if left:
        parts.append(f"{left} left over")
    return " · ".join(parts)


def filter_jobs(jobs: list[Job], query: str) -> list[Job]:
    """Jobs matching every word in query across project, command, port and status."""
    terms = query.lower().split()
    if not terms:
        return jobs
    out = []
    for job in jobs:
        hay = " ".join((STATUS[job.origin], job.project or "other",
                        short_cmd(job.root, 500), job.root.cmdline,
                        *(p.cmdline for p in job.procs),
                        *(str(p) for p in job.ports))).lower()
        if all(t in hay for t in terms):
            out.append(job)
    return out


def main() -> None:
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

    try:  # optional: no tray when libayatana-appindicator isn't installed
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3 as Indicator
    except (ValueError, ImportError):
        Indicator = None

    GLib.set_prgname(APP_ID)  # Wayland/X11 app id, so the dock matches the desktop entry
    Gtk.Window.set_default_icon_name("ports")

    def label(text="", classes=(), markup=None, **kw):
        w = Gtk.Label(label=text, **{"xalign": 0, **kw})
        if markup is not None:
            w.set_markup(markup)
        for c in classes:
            w.get_style_context().add_class(c)
        return w

    def style(widget, *classes):
        for c in classes:
            widget.get_style_context().add_class(c)
        return widget

    def vbox(*children, spacing=0, **kw):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, **kw)
        for c in children:
            box.add(c)
        return box

    def hbox(*children, spacing=0, **kw):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing, **kw)
        for c in children:
            box.add(c)
        return box

    icon_cache = {}

    def app_icon_image(size):
        base = os.path.dirname(os.path.abspath(__file__))
        sizes = (16, 22, 24, 32, 48, 64, 128, 256, 512, 1024)
        src = next((s for s in sizes if s >= size), sizes[-1])
        key = (src, size)
        if key not in icon_cache:
            path = os.path.join(base, "brand", "icons", f"{src}x{src}", "ports.png")
            pix = None
            if os.path.exists(path):
                try:
                    pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
                except GLib.Error:
                    pix = None
            icon_cache[key] = pix
        if icon_cache[key] is not None:
            return Gtk.Image.new_from_pixbuf(icon_cache[key])
        img = Gtk.Image.new_from_icon_name("ports", Gtk.IconSize.DIALOG)
        img.set_pixel_size(size)
        return img

    def set_button_state(button, text, busy):
        child = button.get_child()
        if child is not None:
            button.remove(child)
        if busy:
            spinner = Gtk.Spinner()
            spinner.set_size_request(13, 13)
            spinner.start()
            inner = hbox(spinner, label(text), spacing=6)
            button.add(inner)
            inner.show_all()
            button.set_sensitive(False)
        else:
            button.set_label(text)
            button.set_sensitive(True)
        button.get_accessible().set_name(text)

    def stop_button(text, busy, on_click, accessible=None):
        b = Gtk.Button(valign=Gtk.Align.CENTER)
        style(b, "stop")
        set_button_state(b, "Stopping…" if busy else text, busy)
        if accessible:
            b.get_accessible().set_name(accessible)
        b.connect("clicked", lambda _b: on_click())
        return b

    def short_path(path):
        home = os.path.expanduser("~")
        parent = os.path.dirname(path)
        return "~" + parent[len(home):] if parent.startswith(home) else parent

    class App(Gtk.Window):
        def __init__(self, application=None):
            super().__init__(title="Ports")
            if application is not None:
                self.set_application(application)
            self.set_default_size(640, 600)
            self.set_size_request(520, 400)
            screen, prio = Gdk.Screen.get_default(), Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            self.palette = Gtk.CssProvider()
            rules = Gtk.CssProvider()
            rules.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(screen, self.palette, prio)
            Gtk.StyleContext.add_provider_for_screen(screen, rules, prio)
            self.apply_palette()
            self.settings = Gtk.Settings.get_default()
            self.base_theme = self.applied_theme = self.settings.props.gtk_theme_name
            self.scheme = NO_PREFERENCE
            self.settings.connect("notify::gtk-theme-name", self.on_theme_changed)
            self.settings.connect("notify::gtk-application-prefer-dark-theme",
                                  lambda *_: GLib.idle_add(self.apply_palette))
            self.watch_color_scheme()

            self.current: list[Job] = []
            self.stopping: set[int] = set()
            self.errors: dict[int, str] = {}
            self.query = ""
            self.search_open = False
            self.toast_source = 0
            self.quitting = False
            self.tray = None
            self.tray_stop = None

            # Header bar
            self.subtitle = label("", ["app-subtitle"])
            title_text = vbox(label("Ports", ["app-title"]), self.subtitle, spacing=1)
            title_text.set_valign(Gtk.Align.CENTER)
            title_box = hbox(app_icon_image(28), title_text, spacing=10)
            title_box.set_valign(Gtk.Align.CENTER)
            self.header = Gtk.HeaderBar(show_close_button=True)
            self.header.pack_start(title_box)
            self.search_button = Gtk.Button(valign=Gtk.Align.CENTER,
                                            tooltip_text="Filter (Ctrl+F)")
            style(self.search_button, "icon-button")
            self.search_button.add(Gtk.Image.new_from_icon_name(
                "system-search-symbolic", Gtk.IconSize.BUTTON))
            self.search_button.connect("clicked", lambda _b: self.toggle_search())
            self.header.pack_end(self.search_button)
            self.set_titlebar(self.header)

            self.root = vbox(spacing=0)

            # Filter bar, revealed on demand
            self.search_entry = Gtk.SearchEntry(
                placeholder_text="Filter by project, command or port")
            style(self.search_entry, "search-entry")
            self.search_entry.connect("search-changed", self.on_search_changed)
            self.search_entry.connect("stop-search", lambda _e: self.close_search())
            search_wrap = Gtk.Box(margin_start=20, margin_end=20, margin_top=12)
            search_wrap.pack_start(self.search_entry, True, True, 0)
            self.search_revealer = Gtk.Revealer(
                transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
            self.search_revealer.add(search_wrap)
            self.search_revealer.set_reveal_child(False)
            self.root.pack_start(self.search_revealer, False, False, 0)

            # Leftover banner, revealed only when something is left running
            banner_dot = Gtk.Box(valign=Gtk.Align.CENTER)
            banner_dot.set_size_request(8, 8)
            style(banner_dot, "banner-dot")
            self.banner_title = label("", ["banner-title"])
            self.banner_body = label("", ["banner-body"], ellipsize=Pango.EllipsizeMode.END)
            banner_text = vbox(self.banner_title, self.banner_body, spacing=1)
            banner_text.set_valign(Gtk.Align.CENTER)
            banner_text.set_hexpand(True)
            self.sweep = Gtk.Button(valign=Gtk.Align.CENTER)
            style(self.sweep, "sweep")
            self.sweep.connect("clicked", lambda _b: self.stop(leftovers(self.current)))
            banner_inner = hbox(banner_dot, banner_text, self.sweep, spacing=12,
                                margin_start=14, margin_end=12, margin_top=10,
                                margin_bottom=10)
            self.banner = Gtk.Box(margin_start=20, margin_end=20, margin_top=12)
            style(self.banner, "leftover-banner")
            self.banner.add(banner_inner)
            self.banner_revealer = Gtk.Revealer(
                transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
            self.banner_revealer.add(self.banner)
            self.banner_revealer.set_reveal_child(False)
            self.root.pack_start(self.banner_revealer, False, False, 0)

            # Main list
            self.content = vbox(spacing=12, margin_start=20, margin_end=20,
                                margin_top=14, margin_bottom=20)
            self.content.set_vexpand(True)
            scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            scroller.add(self.content)
            self.root.pack_start(scroller, True, True, 0)

            # Toast overlay for copy confirmation
            self.toast_label = label("", ["toast"], xalign=0.5)
            toast_wrap = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
                                 margin_bottom=20)
            toast_wrap.add(self.toast_label)
            self.toast_revealer = Gtk.Revealer(
                transition_type=Gtk.RevealerTransitionType.CROSSFADE)
            self.toast_revealer.add(toast_wrap)
            self.toast_revealer.set_reveal_child(False)
            self.overlay = Gtk.Overlay()
            self.overlay.add(self.root)
            self.overlay.add_overlay(self.toast_revealer)
            self.overlay.set_overlay_pass_through(self.toast_revealer, True)
            self.add(self.overlay)

            self.setup_tray()
            self.connect("delete-event", self.on_delete)
            self.connect("key-press-event", self.on_key)
            self.refresh(force=True)
            GLib.timeout_add_seconds(2, self.refresh)

        def setup_tray(self):
            if Indicator is None:
                return
            try:
                indicator = Indicator.Indicator.new(
                    "ports", "ports-symbolic",
                    Indicator.IndicatorCategory.APPLICATION_STATUS)
                menu = Gtk.Menu()
                open_item = Gtk.MenuItem.new_with_label("Open Ports")
                open_item.connect("activate", lambda _i: self.show_window())
                self.tray_stop = Gtk.MenuItem.new_with_label("Nothing left running")
                self.tray_stop.set_sensitive(False)
                self.tray_stop.connect(
                    "activate", lambda _i: self.stop(leftovers(self.current)))
                quit_item = Gtk.MenuItem.new_with_label("Quit Ports")
                quit_item.connect("activate", lambda _i: self.quit_app())
                for item in (open_item, self.tray_stop, Gtk.SeparatorMenuItem(),
                             quit_item):
                    menu.append(item)
                menu.show_all()
                indicator.set_menu(menu)
                indicator.set_title("Ports")
                indicator.set_status(Indicator.IndicatorStatus.ACTIVE)
                self.tray = indicator
            except Exception:  # a broken tray must never stop the window from opening
                self.tray = self.tray_stop = None

        def on_delete(self, *_):
            if self.tray is not None and not self.quitting:
                self.hide()
                return True
            return False

        def show_window(self):
            self.show()
            self.present()
            self.set_focus(None)

        def quit_app(self):
            self.quitting = True
            if self.tray is not None:
                self.tray.set_status(Indicator.IndicatorStatus.PASSIVE)
            self.destroy()
            app = self.get_application()
            if app is not None:
                app.quit()

        def on_key(self, _widget, event):
            state = event.state & Gtk.accelerator_get_default_mod_mask()
            key = (Gdk.keyval_name(Gdk.keyval_to_lower(event.keyval)) or "").lower()
            if state == Gdk.ModifierType.CONTROL_MASK and key == "f":
                self.open_search()
                return True
            if key == "escape" and self.search_open:
                self.close_search()
                return True
            return False

        def toggle_search(self):
            if self.search_open:
                self.close_search()
            else:
                self.open_search()

        def open_search(self):
            self.search_open = True
            self.search_revealer.set_reveal_child(True)
            self.search_button.get_style_context().add_class("active")
            self.search_entry.grab_focus()

        def close_search(self):
            self.search_open = False
            if self.search_entry.get_text():
                self.search_entry.set_text("")
            self.search_revealer.set_reveal_child(False)
            self.search_button.get_style_context().remove_class("active")
            self.set_focus(None)

        def on_search_changed(self, entry):
            self.query = entry.get_text()
            self.rebuild()
            return False

        def show_toast(self, text):
            self.toast_label.set_text(text)
            self.toast_revealer.set_reveal_child(True)
            if self.toast_source:
                GLib.source_remove(self.toast_source)
            self.toast_source = GLib.timeout_add(1600, self.hide_toast)

        def hide_toast(self):
            self.toast_revealer.set_reveal_child(False)
            self.toast_source = 0
            return False

        def copy_port(self, port):
            addr = f"localhost:{port}"
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_text(addr, -1)
            self.show_toast(f"Copied {addr}")

        def watch_color_scheme(self):
            try:
                portal = Gio.DBusProxy.new_for_bus_sync(
                    Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None,
                    "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                    "org.freedesktop.portal.Settings", None)
                value = portal.call_sync("ReadOne", GLib.Variant(
                    "(ss)", ("org.freedesktop.appearance", "color-scheme")),
                    Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
            except GLib.Error:
                return  # no portal: keep following the GTK theme alone
            portal.connect("g-signal", self.on_portal_signal)
            self.set_scheme(value)

        def on_portal_signal(self, _proxy, _sender, signal_name, params):
            namespace, key, value = params.unpack()
            if (signal_name, namespace, key) == (
                    "SettingChanged", "org.freedesktop.appearance", "color-scheme"):
                self.set_scheme(value)

        def set_scheme(self, scheme):
            self.scheme = scheme
            self.settings.props.gtk_application_prefer_dark_theme = scheme == PREFER_DARK
            theme = theme_for(self.base_theme, scheme, theme_installed)
            if theme != self.settings.props.gtk_theme_name:
                self.applied_theme = theme
                self.settings.props.gtk_theme_name = theme
            GLib.idle_add(self.apply_palette)

        def on_theme_changed(self, *_):
            name = self.settings.props.gtk_theme_name
            if name != self.applied_theme:  # the user picked a new desktop theme
                self.base_theme = self.applied_theme = name
                self.set_scheme(self.scheme)
            GLib.idle_add(self.apply_palette)

        def apply_palette(self):
            # Read the theme actually rendering the header bar, so the list always matches it.
            found, bg = self.get_style_context().lookup_color("theme_bg_color")
            self.palette.load_from_data(palette_css("dark" if found and is_dark(bg) else "light"))
            return False

        def refresh(self, force=False):
            snap = snapshot()
            if force or snap != self.current:
                self.current = snap
                live = {j.root.pid for j in snap}
                self.errors = {p: e for p, e in self.errors.items() if p in live}
                self.rebuild()
            return True

        def rebuild(self):
            for child in self.content.get_children():
                self.content.remove(child)
            left = leftovers(self.current)
            busy = bool(left) and all(j.root.pid in self.stopping for j in left)
            if left:
                self.banner_title.set_text(f"{len(left)} left running")
                self.banner_body.set_text(
                    "Terminals are closed, but these jobs still hold ports.")
                self.banner_body.set_tooltip_text(
                    "Terminals are closed, but these jobs still hold ports.")
                set_button_state(self.sweep,
                                 "Stopping…" if busy else f"Stop {len(left)} left running",
                                 busy)
            self.banner_revealer.set_reveal_child(bool(left))

            filtered = filter_jobs(self.current, self.query)
            if not self.current:
                self.subtitle.set_text(summary(self.current))
                self.content.add(self.empty_state())
            elif not filtered:
                self.subtitle.set_text(f"0 of {len(self.current)} shown")
                self.content.add(self.empty_state(self.query))
            else:
                self.subtitle.set_text(
                    summary(self.current) if not self.query.strip()
                    else f"{len(filtered)} of {len(self.current)} shown")
                groups: list[tuple[str | None, list[Job]]] = []
                for job in filtered:
                    if groups and groups[-1][0] == job.project:
                        groups[-1][1].append(job)
                    else:
                        groups.append((job.project, [job]))
                for project, jobs in groups:
                    self.content.add(self.make_project_card(project, jobs))
            self.content.show_all()
            self.search_button.set_tooltip_text(
                "Close filter (Esc)" if self.search_open else "Filter (Ctrl+F)")
            self.sync_tray()

        def sync_tray(self):
            if self.tray is None:
                return
            n = len(self.current)
            left = leftovers(self.current)
            busy = bool(left) and all(j.root.pid in self.stopping for j in left)
            if left:
                self.tray_stop.set_label(
                    "Stopping…" if busy else f"Stop {len(left)} left running")
            else:
                self.tray_stop.set_label("Nothing left running")
            self.tray_stop.set_sensitive(bool(left) and not busy)
            self.tray.set_title(f"Ports — {n} running" if n else "Ports")

        def empty_state(self, query=None):
            box = vbox(spacing=8, valign=Gtk.Align.CENTER, vexpand=True,
                       margin_start=32, margin_end=32, margin_top=24, margin_bottom=48)
            if query is not None and query.strip():
                icon = Gtk.Image.new_from_icon_name("system-search-symbolic",
                                                    Gtk.IconSize.DIALOG)
                icon.set_pixel_size(40)
                style(icon, "empty-icon")
                icon.set_halign(Gtk.Align.CENTER)
                box.add(icon)
                box.add(label("No matches", ["empty-title"], xalign=0.5))
                body = label(
                    f"Nothing matches “{query.strip()}”. Try a project name, "
                    "command or port.", ["empty-body"], xalign=0.5,
                    justify=Gtk.Justification.CENTER, wrap=True, max_width_chars=46)
                box.add(body)
                clear = Gtk.Button(label="Clear filter", halign=Gtk.Align.CENTER,
                                   margin_top=6)
                style(clear, "pill")
                clear.connect("clicked", lambda _b: self.search_entry.set_text(""))
                box.add(clear)
            else:
                icon = app_icon_image(88)
                icon.set_halign(Gtk.Align.CENTER)
                box.add(icon)
                box.add(label("Nothing left running", ["empty-title"], xalign=0.5,
                              margin_top=4))
                body = label(
                    "Servers and workers you start in a project folder show up here, "
                    "so you can stop them when a port is taken.", ["empty-body"],
                    xalign=0.5, justify=Gtk.Justification.CENTER, wrap=True,
                    max_width_chars=46)
                box.add(body)
            return box

        def make_project_card(self, project, jobs):
            card = vbox()
            style(card, "project-card")
            name = os.path.basename(project) if project else "Other"
            badge = label(name[:1].upper(), ["project-badge"], xalign=0.5, yalign=0.5)
            badge.set_size_request(30, 30)
            badge.set_valign(Gtk.Align.CENTER)
            title = label(name, ["project"], ellipsize=Pango.EllipsizeMode.END,
                          tooltip_text=project)
            text = vbox(title, spacing=1)
            text.set_valign(Gtk.Align.CENTER)
            text.set_hexpand(True)
            if project:
                text.add(label(short_path(project), ["path"],
                               ellipsize=Pango.EllipsizeMode.START, tooltip_text=project))
            else:
                text.add(label("No project folder", ["path"]))
            head = hbox(badge, text, spacing=10, margin_start=14, margin_end=14,
                        margin_top=11, margin_bottom=11)
            style(head, "project-head")
            if project:
                all_jobs = [j for j in self.current if j.project == project]
                right = hbox(spacing=10)
                right.set_valign(Gtk.Align.CENTER)
                right.add(label(f"{len(all_jobs)} job" + ("" if len(all_jobs) == 1 else "s"),
                                ["count"], valign=Gtk.Align.CENTER))
                if len(all_jobs) > 1:
                    busy = all(j.root.pid in self.stopping for j in all_jobs)
                    right.add(stop_button("Stop all", busy,
                                          lambda js=all_jobs: self.stop(js),
                                          accessible=f"Stop all jobs in {name}"))
                head.pack_end(right, False, False, 0)
            else:
                all_jobs = [j for j in self.current if j.project is None]
                right = label(f"{len(all_jobs)} job" + ("" if len(all_jobs) == 1 else "s"),
                              ["count"], valign=Gtk.Align.CENTER)
                head.pack_end(right, False, False, 0)
            card.add(head)

            listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            for i, job in enumerate(jobs):
                row = self.make_row(job)
                if i:
                    row.get_style_context().add_class("sep")
                if i == len(jobs) - 1:
                    row.get_style_context().add_class("last")
                listbox.add(row)
            card.add(listbox)
            return card

        def make_row(self, job: Job) -> Gtk.ListBoxRow:
            box = hbox(spacing=12, margin_start=10, margin_end=14,
                       margin_top=8, margin_bottom=8)
            if job.ports:
                port_label = label(str(job.ports[0]), ["port-number"], xalign=0.5)
                port_line = hbox(port_label, spacing=2, halign=Gtk.Align.CENTER)
                if len(job.ports) > 1:
                    port_line.add(label(f"+{len(job.ports) - 1}", ["port-plus"],
                                        valign=Gtk.Align.END))
                port_box = vbox(label("PORT", ["port-tag"], xalign=0.5), port_line,
                                spacing=0, valign=Gtk.Align.CENTER)
                port_btn = Gtk.Button(valign=Gtk.Align.CENTER,
                                      relief=Gtk.ReliefStyle.NONE)
                port_btn.set_size_request(94, -1)
                style(port_btn, "port-button")
                port_btn.add(port_box)
                addr = f"localhost:{job.ports[0]}"
                extra = ("  ·  " + ", ".join(f"localhost:{p}" for p in job.ports[1:])
                         if len(job.ports) > 1 else "")
                port_btn.set_tooltip_text(f"Copy {addr}{extra}")
                port_btn.get_accessible().set_name(f"Copy {addr}")
                port_btn.connect("clicked", lambda _b, p=job.ports[0]: self.copy_port(p))
                box.pack_start(port_btn, False, False, 0)
            else:
                port_box = vbox(label("NO PORT", ["port-tag"], xalign=0.5),
                                label("—", ["port-none"], xalign=0.5),
                                spacing=0, valign=Gtk.Align.CENTER)
                port_box.set_size_request(94, -1)
                box.pack_start(port_box, False, False, 0)

            cmd = label(short_cmd(job.root), ["cmd"], ellipsize=Pango.EllipsizeMode.END,
                        tooltip_text=job.root.cmdline)
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.set_size_request(7, 7)
            style(dot, "dot")
            meta = hbox(dot, label(STATUS[job.origin], ["status"]),
                        spacing=6, valign=Gtk.Align.CENTER)
            if len(job.procs) > 1:
                meta.add(label(f"· {len(job.procs)} processes", ["proc-count"],
                               valign=Gtk.Align.CENTER))
            meta.set_tooltip_text("\n".join(
                f"PID {p.pid}  {short_cmd(p, 80)}" for p in job.procs))
            children = [cmd, meta]
            if job.root.pid in self.errors:
                children.append(label(self.errors[job.root.pid], ["error"], wrap=True))
            text = vbox(*children, spacing=3)
            text.set_valign(Gtk.Align.CENTER)
            text.set_hexpand(True)
            box.pack_start(text, True, True, 0)
            box.pack_end(stop_button(
                "Stop", job.root.pid in self.stopping,
                lambda j=job: self.stop([j]),
                accessible="Stop " + short_cmd(job.root, 48)),
                False, False, 0)
            row = Gtk.ListBoxRow(activatable=False)
            style(row, "job-row")
            if job.origin is Origin.ORPHAN:
                style(row, "leftover")
            row.add(box)
            return row

        def stop(self, jobs):
            for job in jobs:
                if job.root.pid in self.stopping:
                    continue
                self.stopping.add(job.root.pid)
                self.errors.pop(job.root.pid, None)
                threading.Thread(target=lambda j=job: GLib.idle_add(
                    self.on_stopped, j.root.pid, terminate(j)), daemon=True).start()
            self.rebuild()

        def on_stopped(self, pid, err):
            self.stopping.discard(pid)
            if err:
                self.errors[pid] = err
            self.refresh(force=True)
            return False

    application = Gtk.Application(application_id=APP_ID)
    win = None

    def activate(app):
        nonlocal win
        if win is None:
            win = App(app)
            win.show_all()
        win.show_window()

    application.connect("activate", activate)
    application.run(None)


if __name__ == "__main__":
    main()
