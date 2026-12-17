# mac-runners

Run GitHub Actions jobs of your repositories on your own Mac instead of GitHub's paid
runners. One command per repository; nothing to keep open in a terminal.

Two kinds of runner:

| Kind | Jobs run on | Good for | `runs-on` |
|---|---|---|---|
| `mac` (default) | macOS itself, as a hidden user of its own | Xcode, Apple clang, Metal, Homebrew tools | `[self-hosted, macOS, ARM64, <repo>]` |
| `linux` | Ubuntu 24.04 in a Docker container | Linux builds and tests | `[self-hosted, Linux, ARM64, <repo>]` |

Both start when the Mac boots and come back when they stop. While the Mac is off or asleep,
jobs wait in the queue on GitHub.

## Before the first use

Once per Mac:

1. Install and sign in to the GitHub CLI, and let git use that sign-in (this repository is
   private, so `uvx` needs it):

   ```sh
   brew install gh uv
   gh auth login
   gh auth setup-git
   ```

   Your account needs admin rights on every repository you add a runner to.

2. For `linux` runners only: install and start Docker Desktop, OrbStack or colima.

3. Optional: the [Actions Runner Monitor](https://github.com/thibauult/actions-runner-monitor)
   menu bar app. mac-runners adds each mac runner to it; quit and reopen the app after you add
   one.

4. Optional: install the command, so you can type `mac-runners` instead of the `uvx` line:

   ```sh
   uv tool install git+https://github.com/umaxfun/mac-runners
   ```

   Update it later with `uv tool upgrade mac-runners`. Without installing, every command below
   works as `uvx --from git+https://github.com/umaxfun/mac-runners mac-runners <command>`
   (add `--refresh` to get the newest version).

## Add a runner to a repository

### A Mac runner

```sh
mac-runners add <owner>/<repo>
```

It asks for your password once (`sudo`), then prints the `runs-on` line to use. Example:

```sh
mac-runners add umaxfun/orbit
# umaxfun/orbit: runner mikes-macbook-pro-mac (mac) added. In a workflow: runs-on: [self-hosted, macOS, ARM64, orbit]
```

Install the tools your jobs need yourself, once, as your own user (for example
`brew install gmp coreutils`). The runner's user can use them but cannot run `brew`.

### A Linux runner

```sh
mac-runners add <owner>/<repo> --kind linux
```

The first time it builds the Ubuntu image, which takes a few minutes. The image has git, curl,
jq, zip, python3 and build-essential; jobs can `sudo apt-get install` more inside the container.

### Then use it in a workflow

In `.github/workflows/<file>.yml` of that repository, set the job's `runs-on`:

```yaml
jobs:
  test:
    runs-on: [self-hosted, macOS, ARM64, orbit]   # or [self-hosted, Linux, ARM64, orbit]
    steps:
      - uses: actions/checkout@v4
      - run: ./run-tests.sh
```

The last label is the repository's name by default. Choose others with
`--labels a,b` when you add the runner.

### Options of `add`

| Option | Meaning | Default |
|---|---|---|
| `--kind mac\|linux` | which kind of runner | `mac` |
| `--labels a,b` | extra labels for `runs-on` | the repository's name |
| `--name NAME` | the runner's name on GitHub | `<host>-<kind>` |
| `--user USER` | mac: the macOS user it runs as | `ghr-<repo>` |

One repository can have a mac runner and a linux runner at the same time. Two runners of the
same kind for one repository need different `--name`s.

## Every day

```sh
mac-runners list                      # all runners: state here and on GitHub
mac-runners logs <owner>/<repo>       # the last 50 lines of a runner's log
mac-runners logs <owner>/<repo> -f    # follow the log
mac-runners restart <owner>/<repo>    # restart a runner
```

`list` looks like this:

```
REPO           KIND   NAME                     HERE     GITHUB
umaxfun/orbit  mac    mikes-macbook-pro-mac    running  online, busy
umaxfun/site   linux  mikes-macbook-pro-linux  running  online
```

`HERE` is the state on this Mac, `GITHUB` what GitHub sees. When a repository has several
runners here, add `--name <name>` to `logs`, `restart` and `remove`.

## Remove a runner

```sh
mac-runners remove <owner>/<repo>                  # keeps the mac runner's macOS user
mac-runners remove <owner>/<repo> --delete-user    # also deletes that user, if no other runner uses it
```

It unregisters the runner on GitHub and deletes it here: the mac runner's service and folder, or
the linux runner's container and volume. Point the workflow's `runs-on` somewhere else first,
or its jobs will wait for a runner that no longer exists.

## A runner you set up by hand

A runner you configured yourself with `config.sh` and run with `./run.sh` in a terminal can be
moved to a service:

```sh
mac-runners adopt <owner>/<repo> --dir /Users/<user>/actions-runner --user <user>
```

Stop its `./run.sh` first (Ctrl-C in its terminal); `adopt` refuses while it runs.

## When something is wrong

| What you see | What to do |
|---|---|
| Jobs stay "Queued" on GitHub | `mac-runners list`. `HERE` not `running`: `mac-runners restart`. `GITHUB` `offline`: look at `mac-runners logs`. Also check that the job's `runs-on` labels match the runner's labels. |
| `docker does not answer` | start Docker Desktop, OrbStack or colima |
| `already has a runner named ...` | `mac-runners remove` it first, or use another `--name` |
| A job cannot find a tool (`brew`, `gmp`, ...) | install it once as yourself with Homebrew; the runner finds `/opt/homebrew/bin` |
| A job needs the screen (iOS Simulator, UI tests) | not supported: the mac runner has no login session |
| A linux job needs Docker (`container:`, `services:`) | not supported: the container has no Docker socket |
| See exactly what a command would do | add `--dry-run` (prints the commands with an effect, runs none) or `-v` (prints every command) |

## Safety

- A runner runs whatever the workflow of its repository says, on your Mac. Add runners only to
  **private** repositories you trust. On a public repository, anyone's pull request from a fork
  could run code here.
- A mac runner runs as its own hidden user. Its jobs cannot read your home folder or another
  repository's runner. They can read what every user on the Mac can (`/Applications`,
  `/opt/homebrew`). `add` closes your home folder to other users (`chmod 700`) if it is open.
- A linux runner's jobs see only their container.

## What it does underneath

`add --kind mac`:

1. Creates the hidden user `ghr-<repo>` (a random password that is never stored), closes its
   home (`chmod 700`) and gives you read access to its runner folder through an ACL.
2. Downloads the latest [actions/runner](https://github.com/actions/runner) release for macOS
   into `~/Library/Caches/mac-runners/`, checks its sha256 against the release, and unpacks it
   into `/Users/ghr-<repo>/runners/<owner>-<repo>-<name>/`.
3. Registers it with a token from `gh` (valid one hour).
4. Writes `/Library/LaunchDaemons/actions.runner.<owner>-<repo>.<name>.plist`, which runs it as
   that user from boot and restarts it, and loads it.

`add --kind linux` builds the image `mac-runners-linux:<runner version>` from
`src/mac_runners/linux/Dockerfile` and runs the container `ghr-<owner>-<repo>-<name>` with
`--restart unless-stopped` and a volume of the same name, which keeps its registration.

The list of runners is in `~/.config/mac-runners/runners.json`.

## Develop

```sh
uv run --group dev pytest -q
```

The tests replace every command, so they need no sudo, Docker or network.
