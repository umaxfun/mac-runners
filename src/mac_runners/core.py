"""Pure helpers: names, labels, the launchd plist, the runner release asset, the registry.

Nothing here runs a command, so all of it is tested directly.
"""

from __future__ import annotations

import json
import plistlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

KINDS = ("mac", "linux")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
#: PATH of a native runner's jobs: Homebrew first, then the system.
MAC_PATH = "/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
#: The defaults domain of the Actions Runner Monitor menu bar app (thibauult/actions-runner-monitor).
MONITOR_DOMAIN = "io.github.thibauult.actions-runner-monitor"


class UsageError(Exception):
    """A wrong argument or state; the CLI prints it and exits 2."""


def parse_repo(text: str) -> tuple[str, str]:
    """`owner/name` -> (owner, name); anything else is a UsageError."""
    if not REPO_RE.match(text) or text.endswith("."):
        raise UsageError(f"not a GitHub repository in the form owner/name: {text!r}")
    owner, name = text.split("/")
    return owner, name


def slug(text: str) -> str:
    """Lower case, every run of other characters one '-', no '-' at either end."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not s:
        raise UsageError(f"nothing is left of {text!r} for a name")
    return s


def default_user(repo: str) -> str:
    """The macOS user of a repository's native runner: `ghr-<name>`, at most 24 characters."""
    _, name = parse_repo(repo)
    return ("ghr-" + slug(name))[:24].rstrip("-")


def default_name(host: str, kind: str) -> str:
    """The runner's name on GitHub: `<short host>-<kind>`."""
    return f"{slug(host.split('.')[0])}-{kind}"


def default_labels(repo: str) -> list[str]:
    """Extra labels; GitHub adds self-hosted, the OS and the architecture itself."""
    _, name = parse_repo(repo)
    return [slug(name)]


def launchd_label(repo: str, runner: str) -> str:
    """The form `svc.sh` uses: actions.runner.<owner>-<name>.<runner>."""
    owner, name = parse_repo(repo)
    return f"actions.runner.{owner}-{name}.{runner}"


def container_name(repo: str, runner: str) -> str:
    owner, name = parse_repo(repo)
    return f"ghr-{slug(owner)}-{slug(name)}-{slug(runner)}"


def runner_dir(home: str, repo: str, runner: str) -> str:
    owner, name = parse_repo(repo)
    return f"{home}/runners/{owner}-{name}-{runner}"


def daemon_plist(label: str, user: str, home: str, directory: str) -> bytes:
    """A LaunchDaemon that keeps one runner's `run.sh` up, as its own user, from boot."""
    log = f"{directory}/runner.log"
    return plistlib.dumps(
        {
            "Label": label,
            "UserName": user,
            "WorkingDirectory": directory,
            "ProgramArguments": [f"{directory}/run.sh"],
            "EnvironmentVariables": {"HOME": home, "PATH": MAC_PATH, "LANG": "en_US.UTF-8"},
            "RunAtLoad": True,
            "KeepAlive": True,
            "ProcessType": "Interactive",
            "StandardOutPath": log,
            "StandardErrorPath": log,
        }
    )


def arch_of(machine: str) -> str:
    """`uname -m` or `docker info` architecture -> the part of the runner's asset name."""
    m = machine.lower()
    if m in ("arm64", "aarch64"):
        return "arm64"
    if m in ("x86_64", "amd64"):
        return "x64"
    raise UsageError(f"no GitHub runner for the architecture {machine!r}")


@dataclass(frozen=True)
class Asset:
    version: str
    name: str
    url: str
    sha256: str


def runner_asset(release: dict, os_name: str, arch: str) -> Asset:
    """Pick `actions-runner-<os>-<arch>-<version>.tar.gz` from a release, with its sha256."""
    version = release["tag_name"].lstrip("v")
    want = f"actions-runner-{os_name}-{arch}-{version}.tar.gz"
    for a in release.get("assets", []):
        if a.get("name") == want:
            digest = a.get("digest") or ""
            if not digest.startswith("sha256:"):
                raise UsageError(f"{want} has no sha256 digest in the release; refusing to install it")
            return Asset(version, want, a["browser_download_url"], digest.split(":", 1)[1])
    raise UsageError(f"release {release['tag_name']} has no {want}")


def acl_entry(viewer: str) -> str:
    """Read-only, inherited access for the Mac's owner to a runner user's home (logs, .runner)."""
    return f"{viewer} allow list,search,readattr,readextattr,readsecurity,read,file_inherit,directory_inherit"


def runner_config(text: str) -> dict:
    """The runner's `.runner` file (JSON, sometimes with a byte order mark)."""
    return json.loads(text.lstrip("\ufeff"))


def monitor_dirs(exported: bytes) -> list[str]:
    """`runnerDirectories` from `defaults export <domain> -` (an XML plist); [] when unset."""
    if not exported.strip():
        return []
    data = plistlib.loads(exported)
    dirs = data.get("runnerDirectories", [])
    return [d for d in dirs if isinstance(d, str)]


@dataclass
class Entry:
    repo: str
    kind: str
    name: str
    user: str = ""        # mac: the macOS user
    directory: str = ""   # mac: the runner folder
    label: str = ""       # mac: the launchd label
    container: str = ""   # linux: the container, and its volume of the same name
    labels: list[str] = field(default_factory=list)

    def key(self) -> tuple[str, str]:
        return (self.repo.lower(), self.name)


class Registry:
    """The runners this tool manages, in ~/.config/mac-runners/runners.json."""

    def __init__(self, path: Path):
        self.path = path
        self.entries: list[Entry] = []
        if path.exists():
            data = json.loads(path.read_text())
            self.entries = [Entry(**e) for e in data.get("runners", [])]

    def find(self, repo: str, name: str | None = None) -> list[Entry]:
        return [e for e in self.entries if e.repo.lower() == repo.lower() and (name is None or e.name == name)]

    def put(self, entry: Entry) -> None:
        self.entries = [e for e in self.entries if e.key() != entry.key()] + [entry]

    def drop(self, entry: Entry) -> None:
        self.entries = [e for e in self.entries if e.key() != entry.key()]

    def users_in_use(self) -> set[str]:
        return {e.user for e in self.entries if e.user}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = {"runners": [asdict(e) for e in sorted(self.entries, key=Entry.key)]}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, indent=2) + "\n")
        tmp.replace(self.path)
