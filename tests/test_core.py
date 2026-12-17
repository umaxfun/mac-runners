import plistlib

import pytest

from mac_runners import core
from mac_runners.core import Entry, Registry, UsageError


def test_parse_repo():
    assert core.parse_repo("umaxfun/orbit") == ("umaxfun", "orbit")
    for bad in ["orbit", "a/b/c", "/orbit", "umaxfun/", "-x/y", "a b/c", "a/b."]:
        with pytest.raises(UsageError):
            core.parse_repo(bad)


def test_slug_and_names():
    assert core.slug("My_Repo.JS") == "my-repo-js"
    with pytest.raises(UsageError):
        core.slug("__")
    assert core.default_user("umaxfun/orbit") == "ghr-orbit"
    long = core.default_user("o/" + "a" * 40)
    assert len(long) <= 24 and not long.endswith("-")
    assert core.default_name("Mikes-MacBook-Pro.local", "mac") == "mikes-macbook-pro-mac"
    assert core.default_labels("umaxfun/Orbit.App") == ["orbit-app"]
    assert core.launchd_label("umaxfun/orbit", "m-mac") == "actions.runner.umaxfun-orbit.m-mac"
    assert core.container_name("UmaxFun/orbit", "m-linux") == "ghr-umaxfun-orbit-m-linux"
    assert core.runner_dir("/Users/ghr-orbit", "umaxfun/orbit", "m-mac") == "/Users/ghr-orbit/runners/umaxfun-orbit-m-mac"


def test_daemon_plist():
    d = "/Users/ghr-orbit/runners/x"
    p = plistlib.loads(core.daemon_plist("actions.runner.a-b.c", "ghr-orbit", "/Users/ghr-orbit", d))
    assert p["UserName"] == "ghr-orbit"
    assert p["ProgramArguments"] == [f"{d}/run.sh"]
    assert p["WorkingDirectory"] == d
    assert p["KeepAlive"] is True and p["RunAtLoad"] is True
    assert p["EnvironmentVariables"]["HOME"] == "/Users/ghr-orbit"
    assert p["StandardOutPath"] == f"{d}/runner.log"


def test_arch_of():
    assert core.arch_of("arm64") == core.arch_of("aarch64") == "arm64"
    assert core.arch_of("x86_64") == "x64"
    with pytest.raises(UsageError):
        core.arch_of("riscv64")


RELEASE = {
    "tag_name": "v2.339.1",
    "assets": [
        {"name": "actions-runner-osx-arm64-2.339.1.tar.gz", "browser_download_url": "https://x/osx",
         "digest": "sha256:abc"},
        {"name": "actions-runner-linux-arm64-2.339.1.tar.gz", "browser_download_url": "https://x/linux"},
    ],
}


def test_runner_asset():
    a = core.runner_asset(RELEASE, "osx", "arm64")
    assert (a.version, a.url, a.sha256) == ("2.339.1", "https://x/osx", "abc")
    with pytest.raises(UsageError, match="no sha256"):
        core.runner_asset(RELEASE, "linux", "arm64")
    with pytest.raises(UsageError, match="has no"):
        core.runner_asset(RELEASE, "linux", "x64")


def test_runner_config_and_monitor_dirs():
    assert core.runner_config('\ufeff{"agentName": "m"}') == {"agentName": "m"}
    assert core.monitor_dirs(b"") == []
    xml = plistlib.dumps({"runnerDirectories": ["/a", "/b"], "refreshInterval": 3})
    assert core.monitor_dirs(xml) == ["/a", "/b"]


def test_registry_roundtrip(tmp_path):
    path = tmp_path / "r" / "runners.json"
    reg = Registry(path)
    reg.put(Entry(repo="a/b", kind="mac", name="n", user="ghr-b"))
    reg.put(Entry(repo="a/b", kind="linux", name="l", container="c"))
    reg.put(Entry(repo="A/b", kind="mac", name="n", user="ghr-b2"))  # same key: replaces
    reg.save()
    again = Registry(path)
    assert {e.name for e in again.find("a/B")} == {"n", "l"}
    assert again.find("a/b", "n")[0].user == "ghr-b2"
    assert again.users_in_use() == {"ghr-b2"}
    again.drop(again.find("a/b", "n")[0])
    assert again.users_in_use() == set()
