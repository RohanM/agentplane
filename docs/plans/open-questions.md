# Open questions for the operator

Collected while building the self-hosting MVP ([plan](self-hosting-mvp.md)). Each item says which branch
or step it blocks, and what is assumed meanwhile.

## Dev image (step 2, merged)
1. **pi-dev's budget** is the same as pi-web's: $5 and 200M tokens a day. Real dev tasks may need more.
   Assumed: keep it, and watch `agentctl ps` during the first task.
2. **Where pi runs vs where the repo is.** pi loads `CLAUDE.md` only from its working directory and the
   directories above it. `agentctl run` starts pi in `/workspace`, so a repo cloned into
   `/workspace/<repo>` doesn't get its CLAUDE.md loaded. Options: `run` takes a working directory (a
   validated repo name), or the orchestrator's task prompt says to read it. Assumed: decide with the
   orchestrator (step 6).
