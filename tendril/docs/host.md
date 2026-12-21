# Tendril on the host

Tendril runs as a systemd service, `tendril.service`, under its own system user `tendril`. That user is in neither the
`docker` nor the `trellis` group, and reaches Trellis only through the sudoers rule Trellis installs for it (Trellis
ADR 0040). The operator's account is not Tendril's: Tendril's MCP port faces the agents, and nothing it runs has the
operator's GitHub login or sudo.

| What | Where |
|---|---|
| The program | `/usr/local/lib/tendril/tendril`, and the one before it at `tendril.prev` |
| The database | `/var/lib/tendril/tendril.db` |
| Settings: login, MCP address, principal, sprout profile, repos | `/etc/tendril/tendril.env` |
| What `tendril-ctl` installs from | `/etc/tendril/ctl.env` |
| The unit | `/etc/systemd/system/tendril.service`, from `host/tendril.service` |

## Setting it up, once

The operator runs `scripts/host-setup.sh` with sudo. It needs `trellis-deploy` (Trellis ADR 0044) on GitHub's
`main`, a release build, and the old Tendril stopped:

```
pnpm --dir web build && cargo build --release
sudo scripts/host-setup.sh --repo <owner>/<repo> --allow-login <tailscale-login> --db <old tendril.db> --check
sudo scripts/host-setup.sh --repo <owner>/<repo> --allow-login <tailscale-login> --db <old tendril.db>
```

It:

1. names `tendril` and the principal `td` in `/etc/trellis/site.env`, and opts in to `trellis-deploy`
   (`/etc/trellis/deploy.env`). From then on `/etc/trellis/site.env` is the site config, not a copy in a checkout;
2. creates the `tendril` user;
3. installs Trellis from GitHub's `main` and records that commit as deployed. Running the script is the operator's
   approval of that commit;
4. installs `tendril-ctl`, the unit and their sudoers rule, copies the old database, and starts the service.

## After that, without a password

| Command | What it does |
|---|---|
| `sudo tendril-ctl install` | installs `target/release/tendril` from the operator's checkout (read as the operator), restarts |
| `sudo tendril-ctl rollback` | puts back the program before the last install, restarts |
| `sudo tendril-ctl restart` | restarts |
| `sudo tendril-ctl add-repo <name>` | lets tasks name `https://github.com/<owner>/<name>`, restarts |
| `sudo trellis-deploy [--check]` | installs Trellis's `main`, once an approver merged every commit since the last deploy and `tests` passed |
| `sudo trellis-deploy add-repo <name>` | maps `<name>` in Trellis's `GITHUB_REPOS`, then deploys |

Tendril and Trellis share one repo (Trellis ADR 0045), which tasks name `pergola`, so sprouts already work on both.
Another repo for sprouts takes both `add-repo`s, push grants for it on the `sprout`, `gardener` and `tendril` profiles,
and the GitHub App installed on it.

## What this trusts

Whoever acts as the operator's account can install any Tendril program, which then runs as `tendril`. That user can do
nothing the operator can't already do through `sudo -u trellis trellis`, so this widens nothing. Trellis's deploy is
the wider grant: see Trellis ADR 0044, "Consequences".
