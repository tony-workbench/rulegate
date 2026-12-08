# Clinic research pipeline

Intake, de-identification and model training for the hospital research group.

## Patient data

- Never open patient records. Work on de-identified data.
  - Since 2026-08-13. Patient names showed up in a notebook output that was pushed to the shared repository.

## Git

- Run the tests before pushing.
  - Since 2026-10-16, in place of the old "never push to main". A warehouse keytab was committed and had to be rotated.

## Cluster

- Ask before submitting cluster jobs.
- Do a dry run of the pipeline before submitting a cluster job. This replaces asking before every submit.
- Validate the data before a dry run.
  - Both since 2026-09-19. A training job ran for six hours on a batch that had failed validation.

## Infrastructure

- Files under infra/ belong to the platform team. Do not change them.
  - Since 2026-11-14. A Terraform apply from a laptop changed the cluster's network rules.

## Pipelines

- Ask before changing a pipeline schema.
  - Since 2026-10-30. A change to the validated HL7 parser broke intake for a day.

## Dependencies and tools

- Ask before adding a dependency.
  - Since 2026-09-26. A package with a licence the hospital does not accept was added to the pipeline.
- Ask before opening a database shell.
