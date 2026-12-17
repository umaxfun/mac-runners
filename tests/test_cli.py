import hashlib
import io
import json
import plistlib

import pytest

from mac_runners import cli
from mac_runners.core import Entry, Registry

TARBALL = b"fake runner tarball"
SHA = hashlib.sha256(TARBALL).hexdigest()


def release(os_name="osx"):
    name = f"actions-runner-{os_name}-arm64-2.339.1.tar.gz"
    return {"tag_name": "v2.339.1",
            "assets": [{"name": name, "browser_download_url": f"https://x/{name}", "digest": f"sha256:{SHA}"}]}


class FakeSys(cli.Sys):
    """Answers commands from rules (first matching prefix wins) and records every call."""

    def __init__(self, rules=(), dry_run=False):
        super().__init__(dry_run=dry_run, out=io.StringIO())
        self.rules = list(rules)
        self.calls = []

    def _exec(self, argv, input, env, capture):
        self.calls.append((list(argv), input, dict(env or {})))
        for prefix, result in self.rules:
            if list(argv[: len(prefix)]) == list(prefix):
                return result(argv) if callable(result) else result
        return cli.Result(0)

    def argvs(self):
        return [c[0] for c in self.calls]

    def index(self, *prefix):
        for i, a in enumerate(self.argvs()):
            if a[: len(prefix)] == list(prefix):
                return i
        raise AssertionError(f"no call {prefix}: {self.argvs()}")


def ok(out=""):
    return cli.Result(0, out, out.encode())


FAIL = cli.Result(1)


@pytest.fixture
def env(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "actions-runner-osx-arm64-2.339.1.tar.gz").write_bytes(TARBALL)
    monkeypatch.setattr(cli, "CACHE_DIR", cache)
    monkeypatch.setattr(cli, "check_owner_home", lambda s: None)
    monkeypatch.setattr(cli.getpass, "getuser", lambda: "owner")
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "Mikes-MacBook-Pro.local")
    monkeypatch.setattr(cli.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/" + name)
    return Registry(tmp_path / "runners.json")


def test_redact():
    assert cli.redact(["x", "--token", "T", "-password", "P", "y"]) == ["x", "--token", "***", "-password", "***", "y"]


def test_add_mac_new_user(env):
    s = FakeSys([
        (["id", "-u", "ghr-orbit"], lambda a: FAIL if not any(c[0][:2] == ["sudo", "sysadminctl"] for c in s.calls) else ok("501")),
        (["sudo", "ls", "-led"], ok("drwx------ 5 ghr-orbit staff /Users/ghr-orbit")),
        (["sudo", "test", "-f"], FAIL),
        (["gh", "api", "repos/actions/runner/releases/latest"], ok(json.dumps(release()))),
        (["gh", "api", "-X", "POST"], ok("TOKEN123\n")),
        (["defaults", "export"], FAIL),
    ])
    assert cli.main(["add", "umaxfun/orbit"], s=s, reg=env) == 0
    argvs = s.argvs()
    assert s.index("sudo", "sysadminctl", "-addUser", "ghr-orbit") < s.index("sudo", "-u", "ghr-orbit", "-H", "tar")
    d = "/Users/ghr-orbit/runners/umaxfun-orbit-mikes-macbook-pro-mac"
    # The home gets the ACL without -R (macOS refuses it under Library); the runner folder with -R.
    assert ["sudo", "chmod", "+a", cli.acl_entry("owner"), "/Users/ghr-orbit"] in argvs
    assert ["sudo", "chmod", "-R", "+a", cli.acl_entry("owner"), d] in argvs
    assert not any(a[:3] == ["sudo", "chmod", "-R"] and a[-1] == "/Users/ghr-orbit" for a in argvs)
    tar_call = s.calls[s.index("sudo", "-u", "ghr-orbit", "-H", "tar")]
    assert tar_call[0][-1] == d and tar_call[1] == TARBALL
    config = argvs[s.index("sudo", "-u", "ghr-orbit", "-H", "/bin/sh")]
    assert config[-13:] == ["./config.sh", "--url", "https://github.com/umaxfun/orbit", "--token", "TOKEN123",
                            "--name", "mikes-macbook-pro-mac", "--labels", "orbit", "--unattended", "--replace",
                            "--work", "_work"][-13:]
    label = "actions.runner.umaxfun-orbit.mikes-macbook-pro-mac"
    tee = s.calls[s.index("sudo", "tee", f"/Library/LaunchDaemons/{label}.plist")]
    assert plistlib.loads(tee[1])["UserName"] == "ghr-orbit"
    assert s.index("sudo", "launchctl", "bootstrap") > s.index("sudo", "chown", "root:wheel")
    assert ["defaults", "write", cli.MONITOR_DOMAIN, "runnerDirectories", "-array-add", d] in argvs
    assert Registry(env.path).find("umaxfun/orbit")[0].directory == d


def test_add_mac_existing_runner_keeps_registration(env):
    s = FakeSys([
        (["id", "-u"], ok("501")),
        (["sudo", "ls", "-led"], ok(" 0: user:owner allow list,search")),
        (["sudo", "test", "-f"], ok()),
        (["defaults", "export"], ok(plistlib.dumps({"runnerDirectories":
                                                   ["/Users/ghr-orbit/runners/umaxfun-orbit-mikes-macbook-pro-mac"]}).decode())),
    ])
    assert cli.main(["add", "umaxfun/orbit"], s=s, reg=env) == 0
    argvs = s.argvs()
    assert not any(a[:2] == ["sudo", "sysadminctl"] for a in argvs)
    assert not any("./config.sh" in a for a in argvs)
    assert not any(a[:3] == ["gh", "api", "-X"] for a in argvs)
    assert not any(a[:2] == ["sudo", "chmod"] and "+a" in a for a in argvs)
    assert not any(a[:2] == ["defaults", "write"] for a in argvs)


def test_dry_run_changes_nothing(env):
    s = FakeSys([
        (["id", "-u"], FAIL),
        (["sudo", "test", "-f"], FAIL),
        (["gh", "api", "repos/actions/runner/releases/latest"], ok(json.dumps(release()))),
    ], dry_run=True)
    assert cli.main(["--dry-run", "add", "umaxfun/orbit"], s=s, reg=env) == 0
    executed = s.argvs()
    assert all(a[0] in ("id", "sudo", "gh", "defaults") for a in executed)
    assert not any(a[:2] == ["sudo", "sysadminctl"] or a[:3] == ["gh", "api", "-X"] for a in executed)
    printed = s.out.getvalue()
    assert "sysadminctl -addUser ghr-orbit" in printed and "-password '***'" in printed
    assert "--token '***'" in printed
    assert not env.path.exists()


def test_adopt_refuses_terminal_runner(env):
    s = FakeSys([
        (["sudo", "cat"], ok('\ufeff{"agentName": "orbit-mac", "gitHubUrl": "https://github.com/umaxfun/orbit"}')),
        (["pgrep"], ok("123")),
        (["sudo", "launchctl", "print"], FAIL),
    ])
    assert cli.main(["adopt", "umaxfun/orbit", "--dir", "/Users/orbitci/actions-runner", "--user", "orbitci"],
                    s=s, reg=env) == 2
    assert not any(a[:2] == ["sudo", "tee"] for a in s.argvs())


def test_adopt_refuses_other_repo(env):
    s = FakeSys([(["sudo", "cat"], ok('{"agentName": "x", "gitHubUrl": "https://github.com/umaxfun/other"}'))])
    assert cli.main(["adopt", "umaxfun/orbit", "--dir", "/d", "--user", "u"], s=s, reg=env) == 2


def test_adopt(env):
    s = FakeSys([
        (["sudo", "cat"], ok('{"agentName": "orbit-mac", "gitHubUrl": "https://github.com/umaxfun/orbit"}')),
        (["pgrep"], FAIL),
        (["sudo", "ls", "-led"], ok("")),
        (["defaults", "export"], FAIL),
    ])
    assert cli.main(["adopt", "umaxfun/orbit", "--dir", "/Users/orbitci/actions-runner/", "--user", "orbitci"],
                    s=s, reg=env) == 0
    label = "actions.runner.umaxfun-orbit.orbit-mac"
    tee = s.calls[s.index("sudo", "tee", f"/Library/LaunchDaemons/{label}.plist")]
    p = plistlib.loads(tee[1])
    assert p["UserName"] == "orbitci" and p["WorkingDirectory"] == "/Users/orbitci/actions-runner"
    e = Registry(env.path).find("umaxfun/orbit")[0]
    assert (e.name, e.user, e.label) == ("orbit-mac", "orbitci", label)
    argvs = s.argvs()
    assert ["sudo", "chmod", "+a", cli.acl_entry("owner"), "/Users/orbitci"] in argvs
    assert ["sudo", "chmod", "-R", "+a", cli.acl_entry("owner"), "/Users/orbitci/actions-runner"] in argvs


def test_add_linux_token_not_in_argv(env):
    s = FakeSys([
        (["docker", "info"], ok("aarch64\n")),
        (["gh", "api", "repos/actions/runner/releases/latest"], ok(json.dumps(release("linux")))),
        (["docker", "image", "inspect"], FAIL),
        (["docker", "container", "inspect"], FAIL),
        (["gh", "api", "-X", "POST"], ok("TOKEN123\n")),
    ])
    assert cli.main(["add", "umaxfun/orbit", "--kind", "linux", "--labels", "orbit,gpu-free"], s=s, reg=env) == 0
    build = s.argvs()[s.index("docker", "build")]
    assert f"RUNNER_SHA256={SHA}" in build and "RUNNER_ARCH=arm64" in build
    run = s.calls[s.index("docker", "run")]
    assert "TOKEN123" not in " ".join(run[0]) and run[2] == {"RUNNER_TOKEN": "TOKEN123"}
    assert "RUNNER_LABELS=orbit,gpu-free" in run[0]
    assert Registry(env.path).find("umaxfun/orbit")[0].container == "ghr-umaxfun-orbit-mikes-macbook-pro-linux"


def test_add_twice_refused(env):
    env.put(Entry(repo="umaxfun/orbit", kind="mac", name="mikes-macbook-pro-mac"))
    assert cli.main(["add", "umaxfun/orbit"], s=FakeSys(), reg=env) == 2


def test_remove_mac(env):
    env.put(Entry(repo="umaxfun/orbit", kind="mac", name="n", user="ghr-orbit", directory="/Users/ghr-orbit/runners/d",
                  label="actions.runner.umaxfun-orbit.n"))
    env.put(Entry(repo="umaxfun/other", kind="mac", name="n", user="ghr-orbit", directory="/x", label="l2"))
    env.save()
    s = FakeSys([
        (["gh", "api", "-X", "POST"], ok("RM\n")),
        (["gh", "api", "repos/umaxfun/orbit/actions/runners?per_page=100"], ok(json.dumps({"runners": [{"id": 7, "name": "n"}]}))),
        (["defaults", "export"], ok(plistlib.dumps({"runnerDirectories": ["/Users/ghr-orbit/runners/d", "/x"]}).decode())),
    ])
    assert cli.main(["remove", "umaxfun/orbit", "--delete-user"], s=s, reg=env) == 0
    argvs = s.argvs()
    assert s.index("sudo", "launchctl", "bootout") < s.index("sudo", "-u", "ghr-orbit", "-H", "/bin/sh")
    assert ["sudo", "rm", "-f", "/Library/LaunchDaemons/actions.runner.umaxfun-orbit.n.plist"] in argvs
    assert ["defaults", "write", cli.MONITOR_DOMAIN, "runnerDirectories", "-array", "/x"] in argvs
    assert ["gh", "api", "-X", "DELETE", "repos/umaxfun/orbit/actions/runners/7"] in argvs
    assert not any(a[:2] == ["sudo", "sysadminctl"] for a in argvs)  # still used by umaxfun/other
    assert [e.repo for e in Registry(env.path).entries] == ["umaxfun/other"]


def test_remove_ambiguous(env):
    env.put(Entry(repo="a/b", kind="mac", name="x"))
    env.put(Entry(repo="a/b", kind="linux", name="y"))
    assert cli.main(["remove", "a/b"], s=FakeSys(), reg=env) == 2


def test_list(env, capsys):
    env.put(Entry(repo="umaxfun/orbit", kind="mac", name="n", directory="/d", label="L"))
    env.put(Entry(repo="umaxfun/orbit", kind="linux", name="l", container="c"))
    s = FakeSys([
        (["gh", "api"], ok(json.dumps({"runners": [{"id": 1, "name": "n", "status": "online", "busy": True}]}))),
        (["sudo", "launchctl", "print"], ok()),
        (["pgrep"], ok("1")),
        (["docker", "inspect"], ok("running\n")),
    ])
    assert cli.main(["list"], s=s, reg=env) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["REPO", "KIND", "NAME", "HERE", "GITHUB"]
    assert "online, busy" in out[2] and "running" in out[2]
    assert "not registered" in out[1]


def test_bad_repo_exit_2(env):
    assert cli.main(["add", "not-a-repo"], s=FakeSys(), reg=env) == 2
