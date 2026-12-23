"""Seed tools, ported from the NestJS backend (commit bd54f35) with the same data and behaviour.

- `python -m app.seed.dev_tenant`: the development tenant and clinician user (NestJS `npm run seed:run`).
- `python -m app.seed.iphs check|apply|verify|remove-conflict`: the three IPHS 2022 knowledge documents with their
  928 chunks and embeddings (NestJS `scripts/iphs-seed/seed-ec2.cjs`).
"""
