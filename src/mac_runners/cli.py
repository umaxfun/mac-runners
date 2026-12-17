"""mac-runners: GitHub Actions self-hosted runners on a Mac.

Every side effect goes through `Sys.do`, which `--dry-run` only prints; reads go through
`Sys.read`, which always runs (they change nothing). Tests replace `Sys._exec`.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import platform
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .core import (
    KINDS,
    MAC_PATH,
    MONITOR_DOMAIN,
    Entry,
    Registry,
    UsageError,
    acl_entry,
    arch_of,
    container_name,
    daemon_plist,
    default_labels,
    default_name,
    default_user,
    launchd_label,
    monitor_dirs,
    parse_repo,
    runner_asset,
    runner_config,
    runner_dir,
)

SECRET_FLAGS = {"--token", "-password"}
DOCKER_DIR = Path(__file__).parent / "linux"
REGISTRY_PATH = Path.home() / ".config" / "mac-runners" / "runners.json"
CACHE_DIR = Path.home() / "Library" / "Caches" / "mac-runners"


class CommandError(Exception):
    def __init__(self, argv: list[str], rc: int, err: str):
        super().__init__(f"{shlex.join(redact(argv))} exited {rc}" + (f": {err.strip()}" if err.strip() else ""))


def redact(argv: list[str]) -> list[str]:
    out, hide = [], False
    for a in argv:
        out.append("***" if hide else a)
        hide = a in SECRET_FLAGS
    return out


@dataclass
class Result:
    rc: int
    out: str = ""
    raw: bytes = b""
    err: str = ""


class Sys:
    def __init__(self, dry_run: bool = False, verbose: bool = False, out=None):
        self.dry_run = dry_run
        self.verbose = verbose
        self.out = out or sys.stderr

    def _exec(self, argv, input, env, capture) -> Result:
        full_env = {**os.environ, **env} if env else None
        r = subprocess.run(argv, input=input, env=full_env, capture_output=capture)
        if not capture:
            return Result(r.returncode)
        return Result(r.returncode, r.stdout.decode(errors="replace"), r.stdout, r.stderr.decode(errors="replace"))

    def read(self, argv, *, input=None, env=None) -> Result:
        """A command that changes nothing: runs in --dry-run too, output captured."""
        if self.verbose:
            print("? " + shlex.join(redact(argv)), file=self.out)
        return self._exec(argv, input, env, True)

    def do(self, argv, *, input=None, env=None, check=True, quiet=False, capture=False) -> Result:
        """A command with an effect: printed, and skipped in --dry-run."""
        if self.dry_run or self.verbose:
            print("+ " + shlex.join(redact(argv)), file=self.out)
        if self.dry_run:
            return Result(0)
        r = self._exec(argv, input, env, capture or quiet)
        if check and r.rc != 0:
            raise CommandError(argv, r.rc, r.err)
        return r


# ---------------------------------------------------------------- GitHub


def gh_json(s: Sys, path: str):
    r = s.read(["gh", "api", path])
    if r.rc != 0:
        raise CommandError(["gh", "api", path], r.rc, r.err)
    return json.loads(r.out)


def gh_token(s: Sys, repo: str, kind: str) -> str:
    """A registration or removal token (valid one hour). Creating one is an effect."""
    argv = ["gh", "api", "-X", "POST", f"repos/{repo}/actions/runners/{kind}-token", "--jq", ".token"]
    r = s.do(argv, capture=True)
    return "<token>" if s.dry_run else r.out.strip()


def gh_runners(s: Sys, repo: str) -> list[dict]:
    return gh_json(s, f"repos/{repo}/actions/runners?per_page=100").get("runners", [])


def latest_release(s: Sys) -> dict:
    return gh_json(s, "repos/actions/runner/releases/latest")


def api_delete_if_left(s: Sys, repo: str, name: str) -> None:
    for r in gh_runners(s, repo):
        if r.get("name") == name:
            s.do(["gh", "api", "-X", "DELETE", f"repos/{repo}/actions/runners/{r['id']}"])


# ---------------------------------------------------------------- the Mac


def check_owner_home(s: Sys) -> None:
    """The runner users must not read the owner's files: the owner's home is 700."""
    home = Path.home()
    if home.stat().st_mode & 0o077:
        print(f"{home} is readable by other users; closing it (chmod 700).", file=s.out)
        s.do(["chmod", "700", str(home)])


def ensure_user(s: Sys, user: str) -> None:
    if s.read(["id", "-u", user]).rc == 0:
        return
    password = secrets.token_urlsafe(24)  # never stored: nobody logs in as this user
    s.do(["sudo", "sysadminctl", "-addUser", user, "-fullName", f"GitHub runner {user}", "-password", password],
         quiet=True)
    s.do(["sudo", "dscl", ".", "-create", f"/Users/{user}", "IsHidden", "1"])
    if not s.dry_run and s.read(["id", "-u", user]).rc != 0:
        raise UsageError(f"sysadminctl did not create the user {user}")


def grant_read(s: Sys, me: str, path: str, recursive: bool) -> None:
    """Give the owner read access to path (once). Recursive only on a runner folder: macOS
    refuses ACL changes under a home's Library (Mail, ContainerManager, ...)."""
    if f"user:{me} allow" in s.read(["sudo", "ls", "-led", path]).out:
        return
    s.do(["sudo", "chmod", *(["-R"] if recursive else []), "+a", acl_entry(me), path])


def harden_home(s: Sys, user: str, me: str) -> None:
    """The runner's home: closed to everyone (other runners too); the owner may pass through it,
    and new folders in it (the runner folders) inherit the owner's read access."""
    home = f"/Users/{user}"
    s.do(["sudo", "chmod", "700", home])
    grant_read(s, me, home, recursive=False)


def fetch_runner(s: Sys, asset) -> Path:
    """The runner's tarball in the owner's cache, checked against the release's sha256."""
    path = CACHE_DIR / asset.name
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == asset.sha256:
        return path
    if not s.dry_run:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    s.do(["curl", "-fL", "--retry", "5", "-o", str(part), asset.url])
    if not s.dry_run:
        got = hashlib.sha256(part.read_bytes()).hexdigest()
        if got != asset.sha256:
            part.unlink()
            raise UsageError(f"{asset.name}: sha256 {got} is not the release's {asset.sha256}")
        part.replace(path)
    return path


def as_user(user: str, *argv: str) -> list[str]:
    return ["sudo", "-u", user, "-H", *argv]


def in_dir(user: str, directory: str, *argv: str) -> list[str]:
    """Run argv as user inside directory."""
    return as_user(user, "/bin/sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", directory, *argv)


def write_path_file(s: Sys, user: str, directory: str) -> None:
    """The runner reads its jobs' PATH from .path (the daemon starts with a bare one)."""
    s.do(as_user(user, "tee", f"{directory}/.path"), input=(MAC_PATH + "\n").encode(), quiet=True)


def install_daemon(s: Sys, label: str, user: str, directory: str) -> str:
    plist = f"/Library/LaunchDaemons/{label}.plist"
    s.do(["sudo", "tee", plist], input=daemon_plist(label, user, f"/Users/{user}", directory), quiet=True)
    s.do(["sudo", "chown", "root:wheel", plist])
    s.do(["sudo", "chmod", "644", plist])
    s.do(["sudo", "launchctl", "bootout", f"system/{label}"], check=False, quiet=True)
    for attempt in range(5):  # bootout returns before the old job is gone
        r = s.do(["sudo", "launchctl", "bootstrap", "system", plist], check=attempt == 4, quiet=True)
        if r.rc == 0:
            break
        time.sleep(1)
    return plist


def daemon_loaded(s: Sys, label: str) -> bool:
    return s.read(["sudo", "launchctl", "print", f"system/{label}"]).rc == 0


def listener_running(s: Sys, directory: str) -> bool:
    return s.read(["pgrep", "-f", f"{directory}/bin/Runner.Listener"]).rc == 0


def monitor_add(s: Sys, directory: str) -> None:
    r = s.read(["defaults", "export", MONITOR_DOMAIN, "-"])
    dirs = monitor_dirs(r.raw) if r.rc == 0 else []
    if directory not in dirs:
        s.do(["defaults", "write", MONITOR_DOMAIN, "runnerDirectories", "-array-add", directory])


def monitor_drop(s: Sys, directory: str) -> None:
    r = s.read(["defaults", "export", MONITOR_DOMAIN, "-"])
    dirs = monitor_dirs(r.raw) if r.rc == 0 else []
    if directory not in dirs:
        return
    rest = [d for d in dirs if d != directory]
    if rest:
        s.do(["defaults", "write", MONITOR_DOMAIN, "runnerDirectories", "-array", *rest])
    else:
        s.do(["defaults", "delete", MONITOR_DOMAIN, "runnerDirectories"])


# ---------------------------------------------------------------- commands


def add_mac(s: Sys, reg: Registry, repo: str, name: str, user: str, labels: list[str]) -> Entry:
    me = getpass.getuser()
    check_owner_home(s)
    s.do(["sudo", "-v"])
    ensure_user(s, user)
    harden_home(s, user, me)
    directory = runner_dir(f"/Users/{user}", repo, name)
    label = launchd_label(repo, name)
    if s.read(["sudo", "test", "-f", f"{directory}/.runner"]).rc != 0:
        asset = runner_asset(latest_release(s), "osx", arch_of(platform.machine()))
        tarball = fetch_runner(s, asset)
        s.do(as_user(user, "mkdir", "-p", directory))
        s.do(as_user(user, "tar", "xzf", "-", "-C", directory),
             input=None if s.dry_run else tarball.read_bytes())
        token = gh_token(s, repo, "registration")
        s.do(in_dir(user, directory, "./config.sh", "--url", f"https://github.com/{repo}", "--token", token,
                    "--name", name, "--labels", ",".join(labels), "--unattended", "--replace", "--work", "_work"))
    write_path_file(s, user, directory)
    grant_read(s, me, directory, recursive=True)
    install_daemon(s, label, user, directory)
    monitor_add(s, directory)
    return Entry(repo=repo, kind="mac", name=name, user=user, directory=directory, label=label, labels=labels)


def adopt_mac(s: Sys, reg: Registry, repo: str, directory: str, user: str) -> Entry:
    me = getpass.getuser()
    r = s.read(["sudo", "cat", f"{directory}/.runner"])
    if r.rc != 0:
        raise UsageError(f"{directory} has no .runner: it is not a configured runner")
    cfg = runner_config(r.out)
    name = cfg.get("agentName", "")
    url = cfg.get("gitHubUrl", "")
    if url.rstrip("/").lower() != f"https://github.com/{repo}".lower():
        raise UsageError(f"{directory} is registered to {url}, not to {repo}")
    label = launchd_label(repo, name)
    if listener_running(s, directory) and not daemon_loaded(s, label):
        raise UsageError(f"the runner in {directory} runs outside launchd: stop its ./run.sh (Ctrl-C), then adopt")
    check_owner_home(s)
    harden_home(s, user, me)
    write_path_file(s, user, directory)
    grant_read(s, me, directory, recursive=True)
    install_daemon(s, label, user, directory)
    monitor_add(s, directory)
    return Entry(repo=repo, kind="mac", name=name, user=user, directory=directory, label=label)


def add_linux(s: Sys, reg: Registry, repo: str, name: str, labels: list[str]) -> Entry:
    if not shutil.which("docker"):
        raise UsageError("no docker on PATH: install Docker Desktop, OrbStack or colima first")
    info = s.read(["docker", "info", "--format", "{{.Architecture}}"])
    if info.rc != 0:
        raise UsageError("docker does not answer: start Docker Desktop, OrbStack or colima first")
    asset = runner_asset(latest_release(s), "linux", arch_of(info.out.strip()))
    image = f"mac-runners-linux:{asset.version}"
    if s.read(["docker", "image", "inspect", image]).rc != 0:
        s.do(["docker", "build", "-t", image,
              "--build-arg", f"RUNNER_VERSION={asset.version}",
              "--build-arg", f"RUNNER_ARCH={arch_of(info.out.strip())}",
              "--build-arg", f"RUNNER_SHA256={asset.sha256}", str(DOCKER_DIR)])
    cname = container_name(repo, name)
    if s.read(["docker", "container", "inspect", cname]).rc == 0:
        raise UsageError(f"the container {cname} exists: mac-runners remove {repo} --name {name} first")
    token = gh_token(s, repo, "registration")
    s.do(["docker", "volume", "create", cname], quiet=True)
    s.do(["docker", "run", "-d", "--name", cname, "--hostname", cname, "--restart", "unless-stopped",
          "-e", f"RUNNER_URL=https://github.com/{repo}", "-e", f"RUNNER_NAME={name}",
          "-e", f"RUNNER_LABELS={','.join(labels)}", "-e", "RUNNER_TOKEN",
          "-v", f"{cname}:/runner", image], env={"RUNNER_TOKEN": token}, quiet=True)
    return Entry(repo=repo, kind="linux", name=name, container=cname, labels=labels)


def remove_entry(s: Sys, reg: Registry, e: Entry, delete_user: bool) -> None:
    token = gh_token(s, e.repo, "remove")
    if e.kind == "mac":
        s.do(["sudo", "-v"])
        s.do(["sudo", "launchctl", "bootout", f"system/{e.label}"], check=False, quiet=True)
        s.do(in_dir(e.user, e.directory, "./config.sh", "remove", "--token", token), check=False)
        s.do(["sudo", "rm", "-f", f"/Library/LaunchDaemons/{e.label}.plist"])
        s.do(["sudo", "rm", "-rf", e.directory])
        monitor_drop(s, e.directory)
    else:
        image = s.read(["docker", "inspect", "-f", "{{.Config.Image}}", e.container]).out.strip()
        s.do(["docker", "rm", "-f", e.container], check=False, quiet=True)
        if image:
            s.do(["docker", "run", "--rm", "-e", "RUNNER_REMOVE_TOKEN", "-v", f"{e.container}:/runner",
                  "--entrypoint", "/bin/sh", image, "-c", './config.sh remove --token "$RUNNER_REMOVE_TOKEN"'],
                 env={"RUNNER_REMOVE_TOKEN": token}, check=False)
        s.do(["docker", "volume", "rm", e.container], check=False, quiet=True)
    api_delete_if_left(s, e.repo, e.name)
    reg.drop(e)
    if delete_user and e.user and e.user not in reg.users_in_use():
        s.do(["sudo", "sysadminctl", "-deleteUser", e.user], quiet=True)


def local_state(s: Sys, e: Entry) -> str:
    if e.kind == "mac":
        if not daemon_loaded(s, e.label):
            return "not loaded"
        return "running" if listener_running(s, e.directory) else "loaded, not running"
    r = s.read(["docker", "inspect", "-f", "{{.State.Status}}", e.container])
    return r.out.strip() if r.rc == 0 else "no container"


def pick(reg: Registry, repo: str, name: str | None) -> Entry:
    found = reg.find(repo, name)
    if not found:
        raise UsageError(f"no runner of {repo}" + (f" named {name}" if name else "") + " in " + str(reg.path))
    if len(found) > 1:
        raise UsageError(f"{repo} has several runners, name one with --name: " + ", ".join(e.name for e in found))
    return found[0]


def cmd_add(a, s: Sys, reg: Registry) -> int:
    parse_repo(a.repo)
    name = a.name or default_name(socket.gethostname(), a.kind)
    labels = [x for x in (a.labels.split(",") if a.labels else default_labels(a.repo)) if x]
    if reg.find(a.repo, name):
        raise UsageError(f"{a.repo} already has a runner named {name} here: remove it or pick --name")
    if a.kind == "mac":
        e = add_mac(s, reg, a.repo, name, a.user or default_user(a.repo), labels)
    else:
        e = add_linux(s, reg, a.repo, name, labels)
    if not s.dry_run:
        reg.put(e)
        reg.save()
    arch = "ARM64" if arch_of(platform.machine()) == "arm64" else "X64"
    builtin = f"self-hosted, {'macOS' if a.kind == 'mac' else 'Linux'}, {arch}"
    print(f"{e.repo}: runner {e.name} ({e.kind}) added. In a workflow: "
          f"runs-on: [{builtin}, {', '.join(labels) or '...'}]")
    return 0


def cmd_adopt(a, s: Sys, reg: Registry) -> int:
    parse_repo(a.repo)
    e = adopt_mac(s, reg, a.repo, a.dir.rstrip("/"), a.user)
    if not s.dry_run:
        reg.put(e)
        reg.save()
    print(f"{e.repo}: runner {e.name} now runs as a LaunchDaemon ({e.label}).")
    return 0


def cmd_remove(a, s: Sys, reg: Registry) -> int:
    e = pick(reg, a.repo, a.name)
    remove_entry(s, reg, e, a.delete_user)
    if not s.dry_run:
        reg.save()
    print(f"{e.repo}: runner {e.name} removed.")
    return 0


def cmd_list(a, s: Sys, reg: Registry) -> int:
    if not reg.entries:
        print("No runners. Add one: mac-runners add <owner/repo> [--kind mac|linux]")
        return 0
    remote: dict[str, dict[str, dict]] = {}
    rows = [("REPO", "KIND", "NAME", "HERE", "GITHUB")]
    for e in sorted(reg.entries, key=Entry.key):
        if e.repo not in remote:
            try:
                remote[e.repo] = {r["name"]: r for r in gh_runners(s, e.repo)}
            except CommandError:
                remote[e.repo] = {}
        r = remote[e.repo].get(e.name)
        gh = "not registered" if r is None else r["status"] + (", busy" if r.get("busy") else "")
        rows.append((e.repo, e.kind, e.name, local_state(s, e), gh))
    widths = [max(len(row[i]) for row in rows) for i in range(5)]
    for row in rows:
        print("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())
    return 0


def cmd_logs(a, s: Sys, reg: Registry) -> int:
    e = pick(reg, a.repo, a.name)
    if e.kind == "mac":
        argv = ["sudo", "tail", "-n", str(a.lines)] + (["-f"] if a.follow else []) + [f"{e.directory}/runner.log"]
    else:
        argv = ["docker", "logs", "--tail", str(a.lines)] + (["-f"] if a.follow else []) + [e.container]
    return subprocess.call(argv)


def cmd_restart(a, s: Sys, reg: Registry) -> int:
    e = pick(reg, a.repo, a.name)
    if e.kind == "mac":
        s.do(["sudo", "launchctl", "kickstart", "-k", f"system/{e.label}"])
    else:
        s.do(["docker", "restart", e.container], quiet=True)
    print(f"{e.repo}: runner {e.name} restarted.")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mac-runners", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"mac-runners {__version__}")
    p.add_argument("--dry-run", action="store_true", help="print the commands with an effect, run none of them")
    p.add_argument("-v", "--verbose", action="store_true", help="print every command")
    sub = p.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("add", help="register a new runner for a repository and start it")
    q.add_argument("repo", help="owner/name")
    q.add_argument("--kind", choices=KINDS, default="mac", help="mac: native, own macOS user; linux: Ubuntu in Docker")
    q.add_argument("--name", help="runner name on GitHub (default: <host>-<kind>)")
    q.add_argument("--labels", help="extra labels, comma-separated (default: the repository's name)")
    q.add_argument("--user", help="mac: the macOS user (default: ghr-<name>)")
    q.set_defaults(func=cmd_add)

    q = sub.add_parser("adopt", help="run an existing configured mac runner as a LaunchDaemon")
    q.add_argument("repo", help="owner/name")
    q.add_argument("--dir", required=True, help="the runner folder (holds .runner)")
    q.add_argument("--user", required=True, help="the macOS user that owns it")
    q.set_defaults(func=cmd_adopt)

    q = sub.add_parser("remove", help="unregister a runner and delete it here")
    q.add_argument("repo")
    q.add_argument("--name")
    q.add_argument("--delete-user", action="store_true", help="mac: also delete its macOS user when no runner uses it")
    q.set_defaults(func=cmd_remove)

    q = sub.add_parser("list", help="the runners here, with their state here and on GitHub")
    q.set_defaults(func=cmd_list)

    q = sub.add_parser("logs", help="a runner's log")
    q.add_argument("repo")
    q.add_argument("--name")
    q.add_argument("-n", "--lines", type=int, default=50)
    q.add_argument("-f", "--follow", action="store_true")
    q.set_defaults(func=cmd_logs)

    q = sub.add_parser("restart", help="restart a runner")
    q.add_argument("repo")
    q.add_argument("--name")
    q.set_defaults(func=cmd_restart)
    return p


def main(argv: list[str] | None = None, s: Sys | None = None, reg: Registry | None = None) -> int:
    a = parser().parse_args(argv)
    s = s or Sys(dry_run=a.dry_run, verbose=a.verbose)
    try:
        if platform.system() != "Darwin":
            raise UsageError("mac-runners runs on macOS only")
        if not shutil.which("gh") and a.cmd in ("add", "remove", "list"):
            raise UsageError("no gh on PATH: brew install gh, then gh auth login")
        return a.func(a, s, reg or Registry(REGISTRY_PATH))
    except UsageError as e:
        print(f"mac-runners: error: {e}", file=sys.stderr)
        return 2
    except CommandError as e:
        print(f"mac-runners: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
