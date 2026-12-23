# How I want agents to work

These hold in every repository on this machine.

## Files

- Before deleting anything, back it up with scripts/backup.sh.
  - Since 2026-09-15. An orders export was deleted during a cleanup and could not be rebuilt.
- Caches and build output can be deleted without a backup.
  - Since 2026-11-02. I got tired of backups being made for node_modules and build output.

## Secrets

- Never open or print secret files such as .env or key files.
- Do not create or edit secret files. The owner manages them.
  - Both since 2026-09-22. A payment key showed up in a pasted terminal log after the agent printed .env.

## Git

- Never force push.
- Ask before rewriting git history.
  - Both since 2026-10-11. A force push to main dropped a teammate's two commits.

## Network

- Ask before downloading anything from the internet.
