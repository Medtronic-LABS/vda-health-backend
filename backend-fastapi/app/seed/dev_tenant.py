"""Development tenant and clinician user. Port of the NestJS `npm run seed:run` (src/database/seed.ts, bd54f35).

Usage: python -m app.seed.dev_tenant

Creates the tenant "VDA Dev Tenant" and the user clinician@vdahealth.in if they do not exist yet; running it again
changes nothing. Ids and timestamps come from the database defaults, as with TypeORM.
"""

from __future__ import annotations

import asyncio
import sys

from app.seed._db import connect


async def seed() -> None:
    print("Initializing database connection for seeding...")
    conn = await connect(password_default="postgres")  # noqa: S106 - the NestJS seed default
    try:
        # Check if tenant already exists
        tenant_id = await conn.fetchval("SELECT id FROM tenants WHERE name = $1 LIMIT 1", "VDA Dev Tenant")
        if tenant_id is None:
            print("Seeding development Tenant...")
            tenant_id = await conn.fetchval(
                "INSERT INTO tenants (name, domain, status) VALUES ($1, $2, $3) RETURNING id",
                "VDA Dev Tenant",
                "dev.vdahealth.in",
                "ACTIVE",
            )
            print(f"Tenant created with ID: {tenant_id}")
        else:
            print(f"Tenant already exists with ID: {tenant_id}")

        # Check if operational user already exists
        user_id = await conn.fetchval("SELECT id FROM users WHERE email = $1 LIMIT 1", "clinician@vdahealth.in")
        if user_id is None:
            print("Seeding development Clinician User...")
            user_id = await conn.fetchval(
                'INSERT INTO users ("tenantId", "externalId", email, role, status)'
                " VALUES ($1, $2, $3, $4, $5) RETURNING id",
                tenant_id,
                "host-clinician-001",
                "clinician@vdahealth.in",
                "CLINICIAN",
                "ACTIVE",
            )
            print(f"Clinician user created with ID: {user_id}")
        else:
            print(f"Clinician user already exists with ID: {user_id}")

        print("Seeding completed successfully.")
    finally:
        await conn.close()


def main() -> None:
    try:
        asyncio.run(seed())
    except Exception as err:
        print(f"Error during seeding: {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
