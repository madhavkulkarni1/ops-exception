import argparse
import asyncio
import getpass
import logging
import os

from app.auth.service import bootstrap_admin
from app.shared.config import settings
from app.shared.database import SessionLocal, engine, initialize_database

logger = logging.getLogger("opsexception.auth")


async def bootstrap_admin_if_configured() -> bool:
    email = settings.bootstrap_admin_email
    password_secret = settings.bootstrap_admin_password
    if not email or password_secret is None:
        return False
    password = password_secret.get_secret_value()
    if len(password) < 12:
        raise RuntimeError("BOOTSTRAP_ADMIN_PASSWORD must be at least 12 characters.")
    async with SessionLocal() as session:
        created = await bootstrap_admin(
            session,
            email=email,
            password=password,
            tenant_id=settings.default_tenant_id,
        )
    if created:
        logger.info("Bootstrap admin user created for tenant %s.", settings.default_tenant_id)
    return created


async def _cli() -> None:
    parser = argparse.ArgumentParser(description="Create the initial admin user.")
    parser.add_argument("--email", default=os.getenv("BOOTSTRAP_ADMIN_EMAIL"))
    parser.add_argument(
        "--tenant-id",
        default=os.getenv("BOOTSTRAP_ADMIN_TENANT_ID") or settings.default_tenant_id,
    )
    args = parser.parse_args()
    if not args.email:
        parser.error("Provide --email or set BOOTSTRAP_ADMIN_EMAIL.")

    password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD")
    if not password:
        password = getpass.getpass("Admin password (min 12 characters): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise SystemExit("Passwords do not match.")
    if len(password) < 12:
        raise SystemExit("Password must be at least 12 characters.")

    await initialize_database()
    async with SessionLocal() as session:
        created = await bootstrap_admin(
            session,
            email=args.email,
            password=password,
            tenant_id=args.tenant_id,
        )
    if created:
        print(f"Created initial admin user in tenant {args.tenant_id}.")
    else:
        print("Users already exist. No bootstrap admin was created.")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_cli())
