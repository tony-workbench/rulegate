# data/

- The synthetic samples in data/raw/synthetic are safe to read.

- Never delete patient records.
- Run make snapshot before deleting anything under data/.
  - Both since 2026-08-31. A raw intake file was deleted and had to be requested again from the hospital.

- Never copy patient records off this machine.
- Ask before copying data off this machine.
  - Both since 2026-10-03. Identified records were copied to a bucket meant for de-identified data.
- De-identified extracts may be copied to the analytics bucket.
