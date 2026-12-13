# Changelog

All notable changes are documented here, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format,
one section per pull request, newest first.

## [Unreleased]

### Add CLAUDE.md, deployment design and set-up guide (PR #1, not merged yet)

#### Added
- `CLAUDE.md`: platform goal, reusable patterns from the `environment_infra` reference, constraints from the task
  brief, model serving (model baked into a private per-project image) and CI/CD (GitHub Actions deploying over
  Tailscale + SSH to the local VM and the cloud VPS).
- `docs/deployment-setup.md`: one-time manual set-up of Tailscale, the machines, deploy keys and GitHub.
- `tailscale/policy.hujson`: Tailscale access policy (CI reaches the machines on SSH only), with tests.

#### Removed
- The `.temp` gitlink (a local reference clone committed by mistake); `.temp` is now gitignored.

**LLM usage:** none (no application LLM calls yet). Coding-assistant tokens (Claude Code) are not included.
