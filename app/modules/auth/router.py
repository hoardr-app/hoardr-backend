from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.deps import DbSession, StorageDep
from app.core.storage import Storage
from app.modules.auth import service
from app.modules.auth.models import OAuthProvider
from app.modules.auth.oauth import IdTokenVerifier, get_id_token_verifier
from app.modules.auth.schemas import (
    AuthTokens,
    LoginRequest,
    OAuthRequest,
    RefreshRequest,
    SignupRequest,
)
from app.modules.users.models import User as UserModel
from app.modules.users.schemas import User

router = APIRouter(prefix="/auth", tags=["auth"])


def _tokens(user: UserModel, access: str, refresh: str, storage: Storage) -> AuthTokens:
    return AuthTokens(access_token=access, refresh_token=refresh, user=User.build(user, storage))


@router.post(
    "/signup", operation_id="signup", status_code=status.HTTP_201_CREATED, response_model=AuthTokens
)
async def signup(body: SignupRequest, session: DbSession, storage: StorageDep) -> AuthTokens:
    user = await service.signup(session, body.email, body.password, body.display_name)
    access, refresh = await service.issue_tokens(session, user)
    await session.commit()
    return _tokens(user, access, refresh, storage)


@router.post("/login", operation_id="login", response_model=AuthTokens)
async def login(body: LoginRequest, session: DbSession, storage: StorageDep) -> AuthTokens:
    user = await service.login(session, body.email, body.password)
    access, refresh = await service.issue_tokens(session, user)
    await session.commit()
    return _tokens(user, access, refresh, storage)


@router.post("/refresh", operation_id="refreshToken", response_model=AuthTokens)
async def refresh(body: RefreshRequest, session: DbSession, storage: StorageDep) -> AuthTokens:
    user, access, refresh_token = await service.rotate_refresh_token(session, body.refresh_token)
    await session.commit()
    return _tokens(user, access, refresh_token, storage)


@router.post("/oauth/{provider}", operation_id="oauthSignIn", response_model=AuthTokens)
async def oauth_sign_in(
    provider: OAuthProvider,
    body: OAuthRequest,
    session: DbSession,
    storage: StorageDep,
    verifier: Annotated[IdTokenVerifier, Depends(get_id_token_verifier)],
) -> AuthTokens:
    user = await service.oauth_sign_in(
        session, verifier, provider, body.id_token, body.display_name
    )
    access, refresh = await service.issue_tokens(session, user)
    await session.commit()
    return _tokens(user, access, refresh, storage)
