# Plan: GitHub through the gateway, with stand-in tokens for git and gh

Date: 2026-12-18 · Status: stages 1 and 2 built 2026-12-19 (ADR 0032, "Built: step 4", has what changed
from this plan: git's credential goes up front, not through a helper; `SSL_CERT_DIR`, not a rendered bundle;
no body inspection); not yet run on the host. Stage 3 (GraphQL) not built. Builds ADR 0032's primitive 2 ("Git access, as a grant"). The stand-in idea is from
[speedshop/agent-plane](https://github.com/speedshop/agent-plane) (`spec/6_capabilities.md`, `grants.env`),
compared 2026-12-16.

## Goal
An agent with a `git` grant uses plain `git` and `gh` as if it had a GitHub token. What it holds is a
**stand-in**: its own gateway token, which works only at the gateway. The gateway checks the agent's grant
(repo, read or push, and which API calls), swaps in the real GitHub credential and forwards over TLS. The
real credential never enters a sandbox. Agents without the grant keep using bundles (ADR 0020).

## What was checked (2026-12-18, natively, pinned agentgateway v1.8.1, local mocks, not GitHub)
- **git smart HTTP, per agent and per repo.** A route matching
  `^/<owner>/<repo>(.git)?/(info/refs|git-upload-pack|git-receive-pack)$`, with an `apiKey` policy on
  `authorization` prefix `Basic ` (key = base64 of `x-access-token:<agent token>`, the same trick as the
  Telegram route, ADR 0024) and CEL `authorization` rules per agent:
  - agent A (read): fetch (`info/refs?service=git-upload-pack`, `POST git-upload-pack`) 200; push
    (`info/refs?service=git-receive-pack`, `POST git-receive-pack`) 403
  - agent B (push): `POST git-receive-pack` 200
  - another repo, or a repo whose name only starts the same (`acme/webby` vs `acme/web`) 403; no key 401
  - the upstream saw `Authorization: Basic <real>` only; the agent's credential was replaced, and neither
    value appeared in the access log
  - regex gotcha: write `[.]`, not `\\.`, inside CEL in YAML (the first attempt silently matched nothing)
- **gh, over TLS.** gh only speaks HTTPS to a non-github.com host (`gh api` against plain HTTP: "first
  record does not look like a TLS handshake"), and treats it as GitHub Enterprise: REST under
  `/api/v3/`, GraphQL at `/api/graphql`, token from `GH_ENTERPRISE_TOKEN`, sent as
  `Authorization: token …`. With an agentgateway listener (`protocol: HTTPS`, a cert for `gateway`
  trusted through `SSL_CERT_FILE`), `GH_HOST=<gateway>:<port>`, a `token ` prefixed `apiKey`, a
  `urlRewrite` of `/api/v3/` to `/`, and `backendAuth` setting `Authorization: Bearer <real>`:
  `gh api user` and `gh api repos/acme/web` 200, `repos/acme/other` 403, `POST …/issues` 403 (GET-only
  rule). Upstream saw only the real token.
- Not checked: real github.com and api.github.com (TLS re-origination and `authority` rewrite are the same
  as the Telegram route, verified live 2026-12-13); anything under `runsc`; `gh pr create` and other
  GraphQL commands against a GHES-looking host.

## Design
### One listener that looks like a GitHub Enterprise host
- New gateway port **4200**, TLS, on `ap-web` and `ap-sealed`; the firewall's gateway-port allowlist gains
  it (ADR 0024). It serves:
  - `/<owner>/<repo>.git/…` (git smart HTTP) → `https://github.com/…`
  - `/api/v3/…` → `https://api.github.com/…`
  - `/api/graphql` → `https://api.github.com/graphql`
  - nothing else (no `/api/uploads`, no LFS: `TODO` if a repo needs LFS)
- **TLS inside the agent network**: agentctl creates a small CA at `up gateway`, **name-constrained to
  `DNS:gateway`**, so its key can't sign for any other host, and a leaf for `gateway`. Key and cert live in
  `/var/lib/agentplane/gateway/tls/` (agentplane only), mounted into the gateway. Agents get a CA bundle
  (the image's system roots plus this CA), rendered per install and mounted read-only, with
  `SSL_CERT_FILE` and `GIT_SSL_CAINFO` pointing at it and `NODE_EXTRA_CA_CERTS` at the CA alone.
  Settled when built: `SSL_CERT_DIR` (the CA's directory, then `/etc/ssl/certs`) for gh, curl and
  Python's `ssl`, `NODE_EXTRA_CA_CERTS` for Node, git's `http.<gateway URL>.sslCAInfo`; no bundle file.
- Why not plain HTTP for git and TLS only for gh: one host, one URL scheme, and `gh repo clone` /
  `gh pr checkout` use the same host for git. Plain HTTP inside the agent network is fine for the
  Telegram route because nothing else uses that host.

### What the agent gets (only with a `git` grant)
- `GH_HOST=gateway:4200`, `GH_ENTERPRISE_TOKEN=<agent token>`, `GH_TOKEN` unset.
- A read-only git config (system level, mounted, since HOME is a tmpfs):
  ```
  [url "https://gateway:4200/"]
      insteadOf = https://github.com/
  [credential "https://gateway:4200"]
      helper = "!f() { echo username=x-access-token; echo \"password=$GH_ENTERPRISE_TOKEN\"; }; f"
  ```
  So `git clone https://github.com/acme/web` goes to the gateway, and the stand-in is sent as Basic auth.
  Settled when built: git sends a helper's answer only after a 401 that names a scheme, and the gateway's
  names none (no `WWW-Authenticate`), so the helper never takes effect. Agents get an `extraHeader` with the
  Basic value instead, sent on the first request (ADR 0032, step 4).
- The stand-in is the agent's existing gateway token (64 hex). No new secret per agent, and revoking the
  agent's key (destroy, reload, kill-all) ends its GitHub access at the same time.

### Per-agent policy, rendered from grants
`render.py` turns each agent's profile `grants.git` (ADR 0032: `{repo: read|push}`, repo names mapped to
`owner/repo` in the site config) into CEL rules on the 4200 routes:
- **git**: read → `info/refs?service=git-upload-pack` and `POST git-upload-pack`; push adds
  `git-receive-pack`. Rule shape as tested above (path regex per repo, `request.uri` checked for the
  `service=` query).
- **REST** (`/api/v3/`): read → `GET` under `repos/<owner>/<repo>` (plus `user`, `rate_limit`, `meta`, which
  gh calls). Push adds a short write list: create and update pull requests, comment on issues and PRs,
  request reviews. Everything else is refused even when the token could do it: contents and git-data
  writes (`PUT …/contents`, `…/git/refs`), merges, releases, Actions dispatch, settings, hooks,
  collaborators, deployments, deletes. Merging becomes a separate `merge` grant later (ADR 0032 leaves it to
  the git host's rules; see "Rulesets").
- **GraphQL**: one endpoint, the operation is in the body, so the gateway can't tell repos or operations
  apart by path. `gh pr create`, `gh pr view` and most `gh pr`/`gh issue` commands need it. Options:
  1. **Per-agent GitHub tokens** (recommended): the App mints one installation token per agent, limited by
     GitHub to that agent's repos and permissions (the access-token API takes `repositories` and
     `permissions`). Then GraphQL is bounded by GitHub itself, and the gateway rules are a second layer.
     Needs one route per agent, matched on that agent's credential header, each with its own token file.
     `TODO`: check header `matches` in v1.8.1 and that per-route `backendAuth` files reload.
  2. One shared token, and GraphQL refused: agents use `gh api` REST calls instead of `gh pr create`.
     Works with stage 1 only.

### The real credential: a GitHub App
| | GitHub App (recommended) | Fine-grained PAT |
|---|---|---|
| Identity on GitHub | `<app>[bot]`, separate from the operator | the operator |
| Rulesets can tell agents from the operator | yes | no: the operator's bypass applies to agents |
| Lifetime | 1-hour installation tokens, minted as needed | up to a year; leaks stay valid |
| Scope | per installation; each token can be narrowed per agent | fixed per token |
| Cost to build | a minter (below) | none |

A machine-user account with a PAT is a middle way. `TODO`: check GitHub's terms on machine accounts.

**Minting**: `agentctl github-token` (new fixed subcommand, no arguments), on a systemd timer every 30
minutes, as `agentplane`:
- reads the App's private key from `secrets/github/app.pem` (root:agentplane 0640, never mounted anywhere)
- signs a JWT with `openssl dgst -sha256 -sign` (no new dependency), calls
  `POST /app/installations/<id>/access_tokens` (App and installation ids in the site config)
- writes the token into the gateway **from inside the container** (`docker exec -i`, as `apply_gateway_config`
  does), to a tmpfs path the `backendAuth` `{file:}` watches: host-side changes aren't seen under `runsc`
  (architecture.md Phase 0 item 11). The token never touches the host disk.
- on failure, `agentctl notify`; access then fails closed within the hour.
- A rewritten `backendAuth` file takes effect within a second, natively (in place or renamed in).
  `TODO`: the same inside the runsc gateway (`tests/smoke.sh github` checks it).

### `web` vs `sealed`
- `sealed`: the gateway is the only way to GitHub, so the grant is the whole policy. A push grant is also an
  exfiltration channel to that repo: that's what the grant means.
- `web`: the agent can reach github.com directly, but its stand-in is worthless there, which is the
  point. It can still clone public repos directly, as now. `insteadOf` sends github.com through the
  gateway by default, so the logs see granted traffic; a direct clone of a public repo is in the DNS log.

### Logging
The access log already records listener, route, method, path and `apiKey.user`: which agent fetched or
pushed which repo, and which API calls it made, refused ones included. Credentials aren't logged (checked).
Pushed ref names are in the request body and not logged. GitHub's own record: the App's activity on the
repo; the org audit log, if the repo is in an org.

## Rulesets the repos must carry (GitHub's side)
- **Default branch**: require a pull request, required status checks (Actions), block force pushes and
  deletion. No bypass for the App.
- **Where agents may push**: restrict creation and updates of every branch outside `agents/**` to the
  operator (bypass list). Then the App, so every agent, can push only `agents/**`.
- **Per-agent prefixes** (`agents/<name>/**`) can't be enforced by GitHub with one App identity. `TODO`:
  test whether a CEL rule can read the ref names at the start of a `git-receive-pack` body (pkt-lines, text
  before the pack); otherwise accept that an agent with push may overwrite another agent's `agents/**`
  branch in the same repo.
- **Tags**: block creation and deletion by the App.
- **Workflows**: don't give the App the `workflows` permission. GitHub then refuses pushes that change
  `.github/workflows/`, so an agent can't make Actions run its own code with the repo's secrets. Keep
  secrets out of workflows that run on `agents/**` pushes; use `pull_request`, never `pull_request_target`.
- **Merging**: open question for the operator. GitHub won't let the App approve its own PRs, so "required
  approvals ≥ 1" means the operator (or a second App, a "reviewer" identity) approves. With 0 required
  approvals, an agent with a future `merge` grant merges once checks pass.

## Stages
1. **git only, shared App token**: listener, CA, git routes and rules, minting, `grants.git` in
   render.py, git config and env in agents.sh. Enough for ADR 0032's "merging is solved with git access".
2. **gh REST**: `/api/v3/` routes and the write list.
3. **GraphQL** via per-agent tokens (option 1), once header-matched routes are checked.

## Tests
- `tests/test_render.py`: grants render the right rules; an agent without a grant has no key on 4200; a
  repo not in the site's map is refused at render time; no credential value in the rendered config.
- `tests/test_gateway_validate.py`: the 4200 listener validates under the pinned binary.
- A native test with the pinned binary and local mocks (as above): the read/push/other-repo/prefix
  matrix, the credential swap, the CA's name constraint (a leaf for another name fails verification).
- `tests/test_agentctl.py`: `github-token` under stubs (JWT shape, the token written only via `docker exec`
  stdin, never argv); spawn mounts the CA bundle and git config only with a grant.
- `tests/smoke.sh`: an opt-in `github` test on a scratch agent with a read grant on a test repo: clone
  works through the gateway, push is refused (403), a direct clone with the stand-in from `web` fails.

## Open questions for the operator
Answered 2026-12-19; ADR 0032's "Decisions for implementation" has the detail and wins over this plan
where they differ.
1. A GitHub App.
2. No required approvals: checks only, and an agent with a `merge` grant merges the reviewed `sha`.
3. Accept the gap. agentplane enforces repos and levels (read, push, merge) only; body inspection is
   dropped, and the REST write list becomes a coarse mapping by level.
4. `agentplane=RohanM/agentplane` only, granted to `pi-lead` alone.
