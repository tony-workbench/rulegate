# My rules for agents, every repository

- Checkpoints, caches and tmp folders can be deleted freely.

- Never open credentials: .env, keytabs, key files.
- Never create or edit credential files.
  - Both since 2026-10-15. A warehouse keytab was committed and had to be rotated.

- Ask before writing or deleting anything outside this repository.
  - Since 2026-09-06. The agent wrote config files into the home folder of a shared login node.

- Never force push.
- Ask before rebasing or resetting.
  - Both since 2026-09-11. A rebase and force push dropped a colleague's commits on the pipeline branch.

- Ask before cancelling a cluster job.
  - Since 2026-11-10. The agent cancelled a colleague's cluster job by name.
- Never change cluster nodes or namespaces.
- Never apply or destroy Terraform from here.
  - Both since 2026-11-14. A Terraform apply from a laptop changed the cluster's network rules.

- Ask before downloading files from the internet.
  - Since 2026-09-26. A package with a licence the hospital does not accept was added to the pipeline.
