import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import conflict, unauthorized
from app.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    new_refresh_token,
    verify_password,
)
from app.modules.auth.models import OAuthProvider, RefreshToken, UserIdentity
from app.modules.auth.oauth import IdTokenVerifier
from app.modules.users.models import User

# Verified against when the email is unknown, so response time doesn't reveal
# which emails have accounts.
_DUMMY_HASH = hash_password("timing-equalizer")


async def _user_by_email(session: AsyncSession, email: str) -> User | None:
    stmt = select(User).where(func.lower(User.email) == email.strip().lower())
    return (await session.execute(stmt)).scalar_one_or_none()


async def issue_tokens(
    session: AsyncSession, user: User, family_id: uuid.UUID | None = None
) -> tuple[str, str]:
    """Returns (access, refresh). The caller commits."""
    refresh = new_refresh_token()
    ttl = timedelta(seconds=get_settings().refresh_token_ttl_seconds)
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_token(refresh),
            family_id=family_id or uuid.uuid4(),
            expires_at=datetime.now(UTC) + ttl,
        )
    )
    return create_access_token(user.id), refresh


async def signup(session: AsyncSession, email: str, password: str, display_name: str) -> User:
    if await _user_by_email(session, email) is not None:
        raise conflict("email_taken", "An account with this email already exists")
    user = User(
        email=email.strip(), password_hash=hash_password(password), display_name=display_name
    )
    session.add(user)
    await session.flush()
    return user


async def login(session: AsyncSession, email: str, password: str) -> User:
    user = await _user_by_email(session, email)
    hashed = user.password_hash if user and user.password_hash else _DUMMY_HASH
    if not verify_password(password, hashed) or user is None or user.password_hash is None:
        raise unauthorized("invalid_credentials", "Email or password is incorrect")
    return user


async def rotate_refresh_token(session: AsyncSession, token: str) -> tuple[User, str, str]:
    """Single-use rotation with reuse detection: presenting a token that was already
    rotated revokes its whole family (someone else may hold a copy)."""
    rejected = unauthorized("invalid_refresh_token", "Refresh token is invalid or expired")
    stmt = (
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(token)).with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise rejected
    now = datetime.now(UTC)
    if row.revoked_at is not None:
        await session.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == row.family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await session.commit()
        raise rejected
    user = await session.get(User, row.user_id)
    if row.expires_at <= now or user is None:
        raise rejected
    row.revoked_at = now
    access, refresh = await issue_tokens(session, user, family_id=row.family_id)
    return user, access, refresh


async def oauth_sign_in(
    session: AsyncSession,
    verifier: IdTokenVerifier,
    provider: OAuthProvider,
    token: str,
    display_name: str | None,
) -> User:
    identity = await verifier.verify(provider, token)
    stmt = select(UserIdentity).where(
        UserIdentity.provider == provider, UserIdentity.subject == identity.subject
    )
    link = (await session.execute(stmt)).scalar_one_or_none()
    if link is not None:
        user = await session.get(User, link.user_id)
        assert user is not None  # FK cascade
        return user

    # Link to an existing account only when the provider vouches for the email;
    # otherwise anyone could claim an address and take over its account.
    user = None
    existing = await _user_by_email(session, identity.email) if identity.email else None
    if existing is not None and identity.email_verified:
        user = existing
    if user is None:
        # An unverified address that someone else already uses isn't ours to claim.
        email = (
            identity.email
            if identity.email and existing is None
            else f"{provider}_{identity.subject}@users.noreply.hoardr.app"
        )
        name = (display_name or identity.name or email.split("@")[0]).strip()[:50] or "Collector"
        user = User(email=email, display_name=name)
        session.add(user)
        await session.flush()
    session.add(UserIdentity(user_id=user.id, provider=provider, subject=identity.subject))
    return user
