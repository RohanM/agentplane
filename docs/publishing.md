# Publishing checklist

Before making this repository public, the operator must decide the items below. The tree was cleaned
up for publication (personal login names replaced, Phase 0 paths turned into `$SPIKE`), but git history
was not rewritten.

## Decisions

- **History.** The author email, the old login name and old home paths remain in git history. Either
  publish a fresh squashed history (a new orphan commit or a fresh `git init` with the current tree) or
  accept that they stay visible.
- **Licence.** The repository does not state a licence. Choose one and add a `LICENSE` file (there is a
  TODO in `README.md`).
- **`DREAM.md` and `docs/plans/next-session.md`.** These were deliberately left untouched: `DREAM.md`
  is the operator's own notes (it names the operator and other personal material), and
  `docs/plans/next-session.md` still mentions the operator's login name and host details. Decide
  whether to keep, edit or drop them before publishing.
- **Remote visibility.** Decide the remote repository's visibility and settings (issues, wiki,
  actions, deploy keys) and check that no `site/` config or secrets are tracked. `site/` is gitignored;
  no `site/` directory was present in the working tree when this checklist was added.

## Re-check commands

```sh
# Personal details still in the tree (expected until decided: DREAM.md, docs/plans/next-session.md,
# and this file's own pattern below). -i also catches capitalised names.
git grep -nIiE 'rohan|devnull@|RohanM|/home/rohan'

# Author emails in history
git log --format=%ae | sort -u

# Tracked site config or secret-like files (site/ is gitignored; should print nothing)
git ls-files 'site/*' '*.secret' '*.key' '*.env.local'
```
