# 0020: Git in and out of agents as bundles (`agentctl bundle-in` / `bundle-out`, `bin/agent-fetch`)

Date: 2026-12-14 · Status: accepted

## Context
The self-hosting MVP (docs/plans/self-hosting-mvp.md, step 1) needs a git round trip: the operator sends
a repo with its history into an agent, and the agent's commits come back for review. `push`/`pull`
(ADR 0013) move tarballs of `/workspace`, and ADR 0013 forbids running git in a pulled repo: an
agent-written `.git/config` (`core.fsmonitor`, `core.hooksPath`, ...) or hook runs code as whoever runs
git there. Agents have no credentials and may have no egress, so they can't pull or push a remote.

## Decision
- **`agentctl bundle-in <agent> <repo> < repo.bundle`**: e.g. `git bundle create - main | sudo -u
  agentplane agentctl bundle-in pi review`.
  - git runs in the agent's container (`docker exec -i`, as uid 10001, under gVisor), like `push`. The
    script is fixed; only the validated agent and repo names (agent name regex, `NAME_RE`) reach docker,
    as positional arguments. The bundle comes only on stdin.
  - It's spooled to `/workspace/.agentplane-bundle-in.XXXXXX` (disk; `/tmp` is a tmpfs counted against
    the agent's memory), and removed afterwards: `git fetch` and `bundle verify` take a bundle file,
    and reading one from a pipe isn't relied on in git 2.39.
  - **New repo** (`/workspace/<repo>` doesn't exist): `git init`, verify, and fetch every branch to
    `refs/heads/*` and `refs/remotes/operator/*`, plus tags. Check out `main`, else `master`, else the
    first branch. Set repo-level `user.name`/`user.email` to `<agent>` / `<agent>@agentplane.invalid`
    (HOME is a tmpfs with no `.gitconfig`; this also labels the agent's commits). No remote is
    configured. If anything fails, the new directory is removed.
  - **Existing repo: fetch, don't refuse.** Only `refs/remotes/operator/*` are force-updated (branches
    only, no tags). The agent's branches, tags and working tree are never touched, so the operator can
    send an updated `main` mid-task and the agent rebases if it wants. Anything at that path that isn't
    the top of a git repo (a file, a symlink, a plain directory) is refused.
  - Low risk, as for `push`: the bundle is the operator's, and git runs inside the sandbox.
- **`agentctl bundle-out <agent> <repo> > repo.bundle`**: `git bundle create - --branches` in
  `/workspace/<repo>` inside the container, to stdout. All local branches, and nothing else (no HEAD,
  tags or remote refs). Always a complete bundle (no prerequisites), so it can be checked on its own.
  Commits only on a detached HEAD are not included. The output is untrusted.
- **`bin/agent-fetch <agent> <repo> [base]`** (or `--file <bundle> <agent> [base]`), run by the human,
  as themselves, inside their own clone. Like `bin/claude-token`, it's not part of agentctl. It:
  1. runs `sudo -u agentplane agentctl bundle-out`, keeping at most `AGENT_FETCH_MAX_MB` (default 512) MiB;
  2. in a scratch bare repo it creates (its own config, no active hooks): `git bundle verify` (refuses
     incremental bundles), checks that every ref is `refs/heads/<name>` with `[A-Za-z0-9._/-]` and passes
     `git check-ref-format` (500 refs at most), fetches, and runs `git fsck --strict --no-dangling`;
  3. only then runs `git fetch --no-tags <bundle> '+refs/heads/*:refs/agents/<agent>/*'` in the
     operator's repo. The quarantine refs are outside `refs/heads`, and each fetch overwrites the
     agent's previous ones (no prune);
  4. prints `git log --oneline <base>..refs/agents/<agent>/<branch>` per branch (base: `main`, else
     `HEAD`), with control characters stripped (commit subjects are the agent's text and could carry
     terminal escapes), then how to review, merge and delete the quarantine refs.

### Why a bundle fetch is safe where a pulled `.git` isn't
A bundle is "a header in a format similar to git-show-ref followed by a pack in *.pack format"
([gitformat-bundle(5)](https://git-scm.com/docs/gitformat-bundle)). The header holds only a signature,
capabilities (`object-format`, `filter`), prerequisites and references. There is no place for config,
hooks or attributes. Fetching from it reads the header and indexes the pack in the *operator's*
repository, under the operator's own config and hooks. The agent's `.git` never leaves the sandbox.

### What an untrusted bundle can still do, and the guard
| Risk | Guard |
|---|---|
| Huge output (disk, time) | `AGENT_FETCH_MAX_MB` cap while reading; then refused |
| Odd or hostile ref names (HEAD, tags, `refs/heads/../`, escapes, unicode, `-x`, collisions with your refs) | only `refs/heads/<plain name>`, check-ref-format; fetched into `refs/agents/<agent>/` only |
| Malformed objects (fsck errors; historically the vector for `.gitmodules` and path CVEs) | `git fsck --strict` in a scratch repo before the real fetch. **Checked on git 2.43.0 (2026-12-14): `fetch.fsckObjects`/`transfer.fsckObjects` are not applied to a fetch from a bundle**: a commit with a bad author email was fetched without error. So the setting alone is not enough |
| Incremental bundle relying on objects it doesn't carry | refused (`bundle verify` in an empty repo) |
| Terminal escapes in commit subjects | stripped when printed by agent-fetch. `git log` you run yourself shows them through less (`-R` passes colour codes only) |
| The content: scripts, Makefiles, CI files, `.gitmodules` URLs, `.envrc`, editor settings | none. It's the agent's code: review it before you build, run or `git submodule update` it |

## Consequences
- The operator gets agent work as reviewable commits, with no `.git` from an agent ever used. `pull`
  stays for non-git output. ADR 0013's warning against running git in pulled archives still stands.
- A full bundle each time: simple, and fine for repos of this size. Incremental bundles (`--not
  refs/remotes/operator/*`) would be smaller, but the host check would then need the operator's objects.
- Quarantine refs accumulate in the operator's repo until deleted: `git for-each-ref --format='delete
  %(refname)' refs/agents/<agent>/ | git update-ref --stdin` (agent-fetch prints it).
- Both commands work for either agent kind, on a running container. Both images have git from Debian
  bookworm (`TODO`: confirm it's 2.39.x: `docker exec pi-<agent> git --version`).
- No `safe.directory` setting: the workspace and the repos in it belong to uid 10001, the same uid
  `docker exec` runs git as, so git's ownership check passes (`TODO`: confirm under gVisor's bind mounts,
  below).
- Verified locally (host git 2.43.0, stubbed docker running the fixed scripts against a scratch
  "workspace", dash as `sh`, empty HOME, no system config): clone of a multi-branch bundle with tags;
  re-send updates only `refs/remotes/operator/*`; non-repo path refused; garbage and branchless bundles
  refused and cleaned up; bundle-out → agent-fetch round trip; agent-fetch refusing a bad object, a tag,
  HEAD, an incremental bundle, `refs/heads/a;b`, an oversized bundle (both paths), and bad names.
- Kept by the operator, for now (quiz A10, 2026-12-14): quarantine refs aren't pruned automatically, the
  512 MiB fetch cap, and a re-send updating the operator's branches but not tags.

## Not yet run on the host
`TODO`, on a pi agent and the ZeroClaw `assistant` (verifies git 2.39, read-only rootfs, tmpfs HOME,
gVisor ownership):
- `git -C ~/src/agentplane bundle create - main | sudo -u agentplane agentctl bundle-in <agent> agentplane`
  prints "cloned into /workspace/agentplane, on main", with no `safe.directory` or "dubious ownership"
  error and no "is okay" noise; `sudo -u agentplane agentctl run <agent>` can `git log` and commit there.
- Running it again prints "updated ..." and the agent's `main` is unchanged.
- In the clone: `bin/agent-fetch <agent> agentplane` lists the agent's commits; `git for-each-ref
  refs/agents/` shows them; `ls /var/lib/agentplane/agents/<agent>/workspace` (as root) shows no
  leftover `.agentplane-bundle-in.*` file.
- A newer host git may apply fsck to bundle fetches itself; the scratch-repo check stays either way.
