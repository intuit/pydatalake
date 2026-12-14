# Setup pydatalake

Run `pydatalake <command> --help` for current flags. This is the flow, not a flag list.

## 1. Install / update

- `which pydatalake` — if missing, run [install.sh](../scripts/install.sh).
- If any `pydatalake` command prints "Update available", run [upgrade.sh](../scripts/upgrade.sh).
  Both only act on pipx installs — virtualenv (library) installs are skipped automatically.
- Verify: `pydatalake version`.

## 2. Check status

```shell
pydatalake status --format json
```

- `"status": "not_configured"` → nothing set up → go to **First-time login**.
- any other status (`ok` / `partial` / `failed`) → connections exist → go to **Refresh auth**.

This reads the last saved state. Add `--live` to check the credentials now. With `--live`, read
each connection's `state` before acting on the top-level `status`: `unreachable` means a network
problem, not expired credentials, so do not re-authenticate that connection.

On macOS, a user who wants to see this all the time can run `pydatalake install-menubar`
(requires SwiftBar) for live status in the menubar. Suggest it; don't run it for them.

> The agent must **not** run `pydatalake config ...` to set up or edit connections — configuration
> is owned entirely by `pydatalake login`. Never write `~/.pydatalake.toml` directly.

## 3a. First-time login

**Preferred — user runs it** (guided; configures Databricks + AWS; opens a browser):

```shell
pydatalake login                          # guided setup
pydatalake login --connection databricks  # or aws
pydatalake login --team <name>            # team preset, no prompts (see `pydatalake teams`)
```

**Headless Databricks-only — the agent may run it directly:**

```shell
pydatalake login --auto                    # implies --connection databricks; no prompts; in-context OAuth
```

Tell the user: *"A browser window should have opened for Databricks authentication — please
complete the login there."* `--auto` cannot configure AWS.

## 3b. Refresh authentication

Connections already configured — refresh tokens without the wizard (works in-context, browser opens):

```shell
pydatalake auth                            # all connections
pydatalake auth --connection databricks    # or aws
pydatalake auth --connection databricks --reset-profile   # after a workspace URL rename
```

- **Browser didn't open** → URL copied to clipboard; user pastes it.
- **In-context flow fails** → user runs the same command in their own terminal.
- **Hangs after "Databricks authentication successful"** → corporate SSL proxy; fix with
  `pipx inject pydatalake pip-system-certs` then retry
  (see [troubleshoot](./troubleshoot.md#ssl-certificate-errors)).

## 4. Verify

```shell
pydatalake query "SELECT 1" --format table
```
