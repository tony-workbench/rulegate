---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["alembic", "upgrade"]}, {"argv": ["scripts/migrate.sh"]}, {"argv": ["./scripts/migrate.sh"]}, {"argv": ["python", "manage.py", "migrate"]}, {"argv": ["python3", "manage.py", "migrate"]}, {"argv": ["python", "./manage.py", "migrate"]}, {"argv": ["python3", "./manage.py", "migrate"]}, {"argv": ["./manage.py", "migrate"]}, {"argv": ["rails", "db:migrate"]}, {"argv": ["bin/rails", "db:migrate"]}, {"argv": ["prisma", "migrate"]}, {"argv": ["flyway", "migrate"]}, {"argv": ["liquibase", "update"]}, {"argv": ["knex", "migrate:latest"]}, {"argv": ["knex", "migrate:up"]}, {"argv": ["rake", "db:migrate"]}, {"argv": ["bin/rake", "db:migrate"]}, {"argv": ["sequelize", "db:migrate"]}, {"argv": ["sequelize-cli", "db:migrate"]}, {"argv": ["dbmate", "up"]}, {"argv": ["dbmate", "migrate"]}, {"argv": ["goose", "up"]}, {"argv": ["typeorm", "migration:run"]}, {"argv": ["drizzle-kit", "migrate"]}]
copies: false
creates: false
id: db.migrate
name: db.migrate
removes: false
target: cwd
tools: []
---

run database migrations, upgrade the database schema
