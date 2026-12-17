"""Bootstrap the first superadmin from ADMIN_USERNAME / ADMIN_PASSWORD.

Plan todo 11 (fix-test-instance-defects): a fresh installation has an empty
users table and no way to log in. When the operator provides ADMIN_USERNAME
and ADMIN_PASSWORD in the environment, the API creates exactly one superadmin
on startup, with a hashed password and an audit row.

Every other case is logged and skipped: variables unset or half-set, values
that fail UserCreate validation, a users table that is not empty, and a
racing worker that created the admin between the empty-table check and the
insert. Bootstrap never raises and never invents a default password — an
API that cannot start a bootstrap must still start.
"""

import logging
import os
from collections.abc import Mapping

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from shared.audit_logger import log_audit
from shared.models import User
from shared.schemas import AuthBackend, UserCreate, UserRole
from shared.security import get_password_hash

logger = logging.getLogger(__name__)

DEFAULT_ADMIN_EMAIL = "admin@viswall.local"
MIN_STRONG_PASSWORD_LENGTH = 12


async def _user_count(db: AsyncSession) -> int:
    """Number of rows in the users table (monkeypatch target for race tests)."""
    result = await db.execute(select(func.count()).select_from(User))
    return int(result.scalar_one())


async def bootstrap_first_admin(
    db: AsyncSession, env: Mapping[str, str] | None = None
) -> int | None:
    """Create the first superadmin when configured and the users table is empty.

    Returns the new user id, or None when nothing was created. Any skip is
    logged; this function never raises.
    """
    env = os.environ if env is None else env
    username = env.get("ADMIN_USERNAME")
    password = env.get("ADMIN_PASSWORD")
    email = env.get("ADMIN_EMAIL") or DEFAULT_ADMIN_EMAIL

    if not username and not password:
        logger.info("ADMIN_USERNAME and ADMIN_PASSWORD not set; skipping first-admin bootstrap")
        return None
    if not username or not password:
        logger.warning(
            "ADMIN_USERNAME and ADMIN_PASSWORD must both be set; skipping first-admin bootstrap"
        )
        return None

    try:
        user_data = UserCreate(
            username=username,
            email=email,
            password=password,
            role=UserRole.SUPERADMIN,
            auth_backend=AuthBackend.LOCAL,
        )
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(map(str, error.get('loc', ())))}: {error.get('msg', '')}"
            for error in exc.errors(include_input=False)
        )
        logger.warning("ADMIN_* environment variables failed validation: %s", details)
        return None

    if len(password) < MIN_STRONG_PASSWORD_LENGTH:
        logger.warning(
            "ADMIN_PASSWORD is shorter than %d characters; consider a stronger password",
            MIN_STRONG_PASSWORD_LENGTH,
        )

    if await _user_count(db) > 0:
        return None

    user = User(
        username=user_data.username,
        email=user_data.email,
        auth_backend="local",
        role="superadmin",
        is_active=True,
        password_hash=get_password_hash(user_data.password),
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        # Two API workers can race on the same empty table; the loser
        # rolls back and leaves the winner's admin in place.
        await db.rollback()
        logger.info("first admin already created concurrently")
        return None

    # log_audit commits the user row together with the audit row.
    await log_audit(
        db=db,
        user_id=user.id,
        action="create",
        resource_type="user",
        resource_id=str(user.id),
        new_value={"username": user.username, "role": "superadmin", "via": "bootstrap"},
    )
    logger.info("created first superadmin user %r from ADMIN_USERNAME", user.username)
    return user.id
