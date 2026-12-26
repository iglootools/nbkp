# Setup Development Environment

For contributors getting nbkp running from a clone: the toolchain, Docker, and
the editor and Claude Code setup. Then follow
[Building and Testing](building-and-testing.md) for the tasks and test suites,
and [CONTRIBUTING.md](../CONTRIBUTING.md) for every other contributor document.

<!-- toc -->
**On this page**

- [System Setup](#system-setup)
- [Use Colima instead of Docker Desktop](#use-colima-instead-of-docker-desktop)
- [Editor and Claude Code Setup](#editor-and-claude-code-setup)
<!-- tocstop -->

## System Setup

1. [Install and activate mise](https://mise.jdx.dev/installing-mise.html)

2. Install Docker Desktop, or Docker Engine on Linux. On a Mac,
   [Colima](#use-colima-instead-of-docker-desktop) works too.

3. Configure github CLI with `gh auth login` and ensure you have access to the
   repository (optional, for convenience).

4. Install the graphviz dependency
   - macOS: `brew install graphviz`
   - Linux: `apt install graphviz`

5. Activate the virtual environment:

   ```bash
   # Install all the tools defined in mise.toml (python, uv, pv for the demo, ...), then .venv,
   # through the postinstall hook in mise.toml. mise activates it from then on.
   mise install

   # Usually unnecessary: [deps.uv] in mise.toml runs `uv sync --all-extras` automatically
   # before any `mise run` when uv.lock or pyproject.toml changed, or .venv is missing.
   mise run install

   # To recreate the virtualenv from scratch
   mise run reinstall
   ```

   Add and remove dependencies with `uv add` / `uv remove`, which update
   `pyproject.toml` and `uv.lock` together. (`mise deps add` does not support
   uv.)

   Run tools with `uv run --no-sync <tool>` rather than bare, or
   `mise exec -- <tool>` from a shell where mise is not activated — see
   [Building and Testing](building-and-testing.md) for why that matters when
   more than one project's virtualenv is in play.

6. Upgrade rsync if you're on macOS, as the default version is too old and lacks
   some features nbkp relies on:

   ```bash
   brew install rsync
   ```

## Use Colima instead of Docker Desktop

[Colima](https://colima.run) runs Docker Engine in a Linux VM on a Mac, and can
be installed beside Docker Desktop. It provides no `docker` command: keep Docker
Desktop's, or install the `docker` CLI and its buildx plugin, which the local
btrfs test builds with.

```bash
mise use --global colima lima   # Colima runs Lima's limactl
colima start nbkp --cpus 6 --memory 8 --activate=false --ssh-config=false
```

`--activate=false` leaves the current Docker context alone, and
`--ssh-config=false` leaves `~/.ssh/config` alone.

There are two ways to run the Docker suites and `nbkp demo seed --docker` on it:

- **`DOCKER_HOST`, for one command.** Everything else stays on Docker Desktop:

  ```bash
  DOCKER_HOST="unix://$HOME/.colima/nbkp/docker.sock" mise run test-integration-remote
  ```

- **`docker context use`, for every command from now on.** It is simpler day to
  day, but more intrusive: it changes a setting of your user, so the `docker`
  commands of your other projects go to Colima too, without Docker Desktop's
  images and containers:

  ```bash
  docker context use colima-nbkp
  docker context use desktop-linux   # goes back to Docker Desktop
  docker context ls                  # the * marks the one in use
  ```

  `DOCKER_HOST` takes precedence over the context when both are set.

Do not select the engine with `DOCKER_CONTEXT`: testcontainers ignores it, so
the tests would use two engines at once.

`colima stop nbkp` stops the VM, and `colima delete nbkp --data` deletes it with
its images, as does
[`mise run clean --everything`](building-and-testing.md#clean-up-after-development)
once it is stopped.

## Editor and Claude Code Setup

The repository is already configured; what is left is per-machine installation.

- **Extensions** — accept the prompt on first open; the set is committed in
  [.vscode/extensions.json](../.vscode/extensions.json).
  [What each one is for, and which committed settings silently stop working without it][vscode].
- **Interpreter** — nothing to select. `.vscode/settings.json` and
  `[tool.ty.environment]` already point at `.venv`.
  [What those settings do, and why a reload is needed after changing them][ty].
- **Plugins** — `.claude/settings.json` enables `iglootools` for the shared
  guidelines and `ty-lsp` so Claude resolves symbols instead of grepping for
  them. A plugin the project enables still installs once per machine:
  [install per project][install], then [update one][update-one] or
  [all at once][update-all] on each release. For `ty-lsp` see
  [Claude Code setup][claude-code] — it needs the virtualenv step above done
  first.

[vscode]: https://github.com/iglootools/common/blob/main/guidelines/project-setup/ide.md#vscode
[ty]: https://github.com/iglootools/common/blob/main/guidelines/project-setup/ide.md#pin-the-venv-for-ty-in-tooltyenvironment
[claude-code]: https://github.com/iglootools/common/blob/main/guidelines/project-setup/claude-code.md
[install]: https://github.com/iglootools/common/blob/main/docs/installation.md#install-it-per-project-not-per-user
[update-one]: https://github.com/iglootools/common/blob/main/docs/installation.md#updating-one-project
[update-all]: https://github.com/iglootools/common/blob/main/docs/installation.md#updating-every-project
