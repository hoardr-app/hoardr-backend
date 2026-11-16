from pydantic import EmailStr, Field

from app.core.schemas import ApiModel
from app.modules.users.schemas import DisplayName, User


class SignupRequest(ApiModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=256)
    display_name: DisplayName


class LoginRequest(ApiModel):
    email: str
    password: str


class RefreshRequest(ApiModel):
    refresh_token: str


class OAuthRequest(ApiModel):
    id_token: str
    # Apple only shares the name on the very first sign-in, outside the token.
    display_name: str | None = None


class AuthTokens(ApiModel):
    access_token: str
    refresh_token: str
    user: User
