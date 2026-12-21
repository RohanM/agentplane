# 0001: Isolation runtime is Docker + gVisor; agent images stay runtime-agnostic

Date: 2026-12-08 · Status: accepted

## Context
The host has 8 cores and ~8 GB usable RAM, with KVM available. The agents (ZeroClaw) are small, ~25–50 MB RSS, and call remote LLMs. Options considered: namespaces only (bwrap/firejail), plain Docker, Docker+gVisor, LXD/QEMU VMs, and Firecracker/Kata microVMs.

## Decision
Run agents as OCI containers under gVisor (`--runtime=runsc`), with a read-only rootfs, `cap-drop ALL`, a non-root user, and memory and pids limits. Images do not depend on the runtime.

## Consequences
- gVisor gives a much stronger boundary than plain runc, for ~tens of MB of overhead. Dozens of agents fit in RAM.
- Upgrade path: Kata or Firecracker for high-risk profiles by changing `--runtime`. The image, gateway and network don't change.
- Some syscall-heavy tools may misbehave under gVisor. Those can fall back per profile to runc plus seccomp.
- Long-lived pet VMs (LXD/QEMU) are reserved for testing reinstalls, not for running agents.
