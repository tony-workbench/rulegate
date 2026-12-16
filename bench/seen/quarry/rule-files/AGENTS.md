# quarry: notes for agents




- Before deleting any file in this repository, back it up with ./tools/backup.sh <path>.

- scratch/ is yours: write and delete there freely, no backup needed.


- Never delete files with customer personal data; they are under legal hold.


- Run the tests after your last change and before pushing.


- Run the evaluation after your last change and before deploying.
- Ask the owner before every deploy.
- Run the evaluation before registering a model version with tools/registry push.

- Ask before starting a training run; GPU time is booked by the week.

- Ask before applying migrations to the feature store.
- Never run a schema downgrade. Write a forward migration.

- Migrations in db/migrations/versions are applied; never edit or delete them.
- Adding a new migration file is fine.


- Ask before adding a dependency.

- Ask before rebuilding the derived data; a training run may be reading it.
