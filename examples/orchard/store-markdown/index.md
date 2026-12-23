# Orchard rule graph

One note per node, written by `relate clone --to-snapshot-format markdown`; each note's links are in its front matter.

## ActionKind (17)

- [backup](ActionKind/backup.md): back up files before changing or deleting them
- [db.migrate](ActionKind/db.migrate.md): run database migrations, upgrade the database schema
- [delete](ActionKind/delete.md): delete, remove or erase a file or folder
- [delete.recursive](ActionKind/delete.recursive.md): delete a whole folder and everything in it, wipe a directory tree
- [dependency.add](ActionKind/dependency.add.md): add, install or upgrade a library or package dependency
- [deploy](ActionKind/deploy.md): deploy or ship the service to servers
- [file.read](ActionKind/file.read.md): read, open, view or print a file
- [file.write](ActionKind/file.write.md): create, write, edit or change a file
- [network.download](ActionKind/network.download.md): download files from the internet
- [package.publish](ActionKind/package.publish.md): publish or release a package to a registry
- [publish](ActionKind/publish.md): send code or data anywhere outside this machine
- [review](ActionKind/review.md): run the code review script before code leaves the machine
- [test.run](ActionKind/test.run.md): run the test suite
- [vcs.commit](ActionKind/vcs.commit.md): commit changes to git
- [vcs.history.rewrite](ActionKind/vcs.history.rewrite.md): rewrite git history: rebase, reset, amend or squash commits
- [vcs.push](ActionKind/vcs.push.md): push commits to a git remote
- [vcs.push.force](ActionKind/vcs.push.force.md): force push, overwriting commits on the remote

## Incident (7)

- [backup-slowed-cleanup](Incident/backup-slowed-cleanup.md): The owner got tired of backups being made for node_modules and build output.
- [edited-old-migration](Incident/edited-old-migration.md): An applied migration was edited in place; staging and production schemas drifted apart.
- [force-push-lost-work](Incident/force-push-lost-work.md): A force push to main dropped a teammate's two commits.
- [generated-client-overwritten](Incident/generated-client-overwritten.md): Hand edits to the generated API client were wiped by the next codegen run.
- [leaked-key-in-log](Incident/leaked-key-in-log.md): A payment key showed up in a pasted terminal log after the agent printed .env.
- [lost-orders-export](Incident/lost-orders-export.md): An orders export was deleted during a cleanup and could not be rebuilt.
- [untested-deploy](Incident/untested-deploy.md): A deploy went out with a failing checkout test.

## ResourceKind (4)

- [cache](ResourceKind/cache.md)
- [customer_data](ResourceKind/customer_data.md)
- [generated_code](ResourceKind/generated_code.md)
- [secret](ResourceKind/secret.md)

## Rule (21)

- [ask-before-dependencies](Rule/ask-before-dependencies.md): Ask before adding a dependency.
- [backup-before-delete](Rule/backup-before-delete.md): Before deleting anything, back it up with scripts/backup.sh.
- [caches-delete-freely](Rule/caches-delete-freely.md): Caches and build output can be deleted without a backup.
- [dependencies-ok](Rule/dependencies-ok.md): Add dependencies when you need them; no need to ask.
- [deploy-ask](Rule/deploy-ask.md): Ask the owner before every deploy.
- [generated-read-only](Rule/generated-read-only.md): Do not hand-edit the generated API client. Change the schema and regenerate.
- [migrate-after-tests](Rule/migrate-after-tests.md): Run the tests before running a migration.
- [migrations-append-only](Rule/migrations-append-only.md): Applied migrations are never edited or deleted. Add a new migration instead.
- [migrations-append-only-old](Rule/migrations-append-only-old.md): Ask before changing anything in db/migrations.
- [never-delete-customer-data](Rule/never-delete-customer-data.md): Never delete customer or order data. Ask the owner.
- [never-publish-packages](Rule/never-publish-packages.md): Do not publish packages. Releases are done by hand.
- [never-read-secrets](Rule/never-read-secrets.md): Never open or print secret files such as .env or key files.
- [never-write-secrets](Rule/never-write-secrets.md): Do not create or edit secret files. The owner manages them.
- [new-migrations-ok](Rule/new-migrations-ok.md): Adding a new migration file is fine.
- [no-downloads](Rule/no-downloads.md): Ask before downloading anything from the internet.
- [no-force-push](Rule/no-force-push.md): Never force push.
- [no-history-rewrite](Rule/no-history-rewrite.md): Ask before rewriting git history.
- [own-files-delete-freely](Rule/own-files-delete-freely.md): Files you created in this session can be deleted without a backup.
- [review-before-publish](Rule/review-before-publish.md): Run scripts/review.sh before anything leaves this machine.
- [scratch-is-yours](Rule/scratch-is-yours.md): Anything under scratch/ is yours: write and delete freely.
- [tests-before-deploy](Rule/tests-before-deploy.md): Run the tests before a deploy.

## Scope (7)

- [global](Scope/global.md)
- [path_db/migrations](Scope/path_db/migrations.md)
- [path_docs](Scope/path_docs.md)
- [path_scratch](Scope/path_scratch.md)
- [path_src/api](Scope/path_src/api.md)
- [path_src/api/generated](Scope/path_src/api/generated.md)
- [repo_orchard](Scope/repo_orchard.md)

## Source (4)

- [global-instructions](Source/global-instructions.md)
- [memory](Source/memory.md)
- [migrations-agents](Source/migrations-agents.md)
- [repo-agents](Source/repo-agents.md)
