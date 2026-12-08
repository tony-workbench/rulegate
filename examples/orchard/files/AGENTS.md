# Orchard

Orchard is the shop's order and inventory service. Python, Postgres, a small npm front end.

## Data

- Never delete customer or order data. Ask the owner.
  - Since 2026-09-15. An orders export was deleted during a cleanup and could not be rebuilt.

## Database

- Ask before changing anything in db/migrations.
- Run the tests before running a migration.
  - Since 2026-10-03. An applied migration was edited in place; staging and production schemas drifted apart.

## Shipping

- Run scripts/review.sh before anything leaves this machine.
- Run the tests before a deploy.
- Ask the owner before every deploy.
  - All three since 2026-10-20. A deploy went out with a failing checkout test.
- Do not publish packages. Releases are done by hand.

## Dependencies

- Ask before adding a dependency.

## Scratch space

- Anything under scratch/ is yours: write and delete freely.
