# mac-runners

GitHub Actions self-hosted runners on your own Mac, for any number of repositories, with no
terminal window kept open:

- **mac**: a native macOS runner (Apple clang, Metal, Xcode). Each repository's runner runs as
  its own hidden macOS user (`ghr-<repo>`) from a LaunchDaemon, so it starts at boot, comes back
  when it stops, and its jobs can read neither your files nor another repository's runner.
- **linux**: an Ubuntu 24.04 runner in Docker (Docker Desktop, OrbStack or colima), one
  container per runner, restarted with Docker.

The [Actions Runner Monitor](https://github.com/thibauult/actions-runner-monitor) menu bar app
shows the mac runners: `add` and `adopt` put their folders into its `runnerDirectories` setting.

## Run

The repository is private, so `uvx` fetches it with your git sign-in (`gh auth setup-git` once):

```sh
uvx --from git+https://github.com/umaxfun/mac-runners mac-runners list
```

Or install it once: `uv tool install git+https://github.com/umaxfun/mac-runners`, then call
`mac-runners`. Needs macOS, `gh` signed in with admin rights on the repositories, and `sudo` for
the mac runners. Every command takes `--dry-run` (print the commands with an effect, run none)
and `-v` (print every command).

## Commands

```sh
mac-runners add umaxfun/orbit                       # native runner, user ghr-orbit, label orbit
mac-runners add umaxfun/site --kind linux           # Ubuntu runner in Docker, label site
mac-runners add umaxfun/orbit --labels orbit,gpu    # other labels
mac-runners adopt umaxfun/orbit --dir /Users/orbitci/actions-runner --user orbitci
mac-runners list                                    # state here and on GitHub
mac-runners logs umaxfun/orbit -f
mac-runners restart umaxfun/orbit
mac-runners remove umaxfun/orbit --delete-user
```

In a workflow: `runs-on: [self-hosted, macOS, ARM64, orbit]` or
`runs-on: [self-hosted, Linux, ARM64, site]`. GitHub adds `self-hosted`, the OS and the
architecture itself; the extra label (the repository's name by default) picks the runner.

A repository with several runners here needs `--name` for `logs`, `restart` and `remove`. The
default runner name is `<short host name>-<kind>`.

## What `add --kind mac` does

1. Closes your own home to other users (`chmod 700`) when it is open.
2. Creates the hidden user `ghr-<repo>` with a random password that is never stored, closes its
   home (`chmod 700`) and gives you read access to it through an inherited ACL (logs, `.runner`).
3. Downloads the latest `actions/runner` release for macOS into
   `~/Library/Caches/mac-runners/`, checks its sha256 against the release, and unpacks it into
   `/Users/ghr-<repo>/runners/<owner>-<repo>-<name>/`.
4. Takes a registration token with `gh` and runs `config.sh` as that user.
5. Writes `.path` (Homebrew first) and `/Library/LaunchDaemons/actions.runner.<owner>-<repo>.<name>.plist`,
   which runs `run.sh` as that user with `KeepAlive`, and loads it.
6. Adds the folder to the monitor's `runnerDirectories`, and the runner to
   `~/.config/mac-runners/runners.json`.

Tools the jobs need (for example `brew install gmp coreutils`) are installed once by you: the
runner's user cannot run `brew`.

`adopt` does steps 1, 2 (without creating the user), 5 and 6 for a runner you already configured
by hand. Stop its `./run.sh` first; `adopt` refuses while it runs outside launchd.

## What `add --kind linux` does

Builds `mac-runners-linux:<runner version>` from `src/mac_runners/linux/Dockerfile` (Ubuntu
24.04, git, curl, jq, python3, build-essential, the runner checked by sha256, passwordless `sudo`
inside the container), then runs the container `ghr-<owner>-<repo>-<name>` with
`--restart unless-stopped` and a named volume of the same name at `/runner`. The first start
registers the runner with the token from the environment (valid one hour; it is never in a
command line); later starts reuse the registration in the volume.

The container has no Docker socket, so jobs cannot start containers (`container:`,
`services:`, Docker actions).

## Security

- A runner runs the code of every workflow run it takes. Register runners only for private
  repositories you trust; on a public repository, a fork's pull request could run code here.
- The mac runner's user cannot read your home or other runners' homes; it can read what any
  local user can (`/Applications`, `/opt/homebrew`).
- A mac runner from a LaunchDaemon has no login session: jobs that need the GUI (iOS Simulator,
  UI tests) do not work there. Metal compute needs no session, but check it with the first job
  of a repository that uses the GPU.

## Undo

`mac-runners remove <repo>` unregisters the runner on GitHub (and deletes it through the API
when `config.sh remove` could not), unloads and deletes the LaunchDaemon and the folder, or the
container and its volume. `--delete-user` also deletes the macOS user when no other runner uses
it.

## Develop

```sh
uv run --group dev pytest -q
```

The tests replace every command (`Sys._exec`), so they need no sudo, Docker or network.
