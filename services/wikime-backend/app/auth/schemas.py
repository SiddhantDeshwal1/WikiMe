from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    """Email and password credentials for user authentication."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class UserSummary(BaseModel):
    """Public user profile fields returned after authentication."""

    id: UUID
    email: str
    display_name: str | None = None
    is_active: bool


class WorkspaceSummary(BaseModel):
    """Primary workspace membership metadata for the authenticated user."""

    id: UUID
    org_id: UUID
    name: str
    role: str


class TokenResponse(BaseModel):
    """Access token payload returned by login and refresh endpoints."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserSummary
    workspace: WorkspaceSummary | None = None


class MeResponse(BaseModel):
    """Authenticated user and workspace context returned by /me."""

    user: UserSummary
    workspace: WorkspaceSummary | None = None


class LogoutResponse(BaseModel):
    """Logout confirmation payload."""

    status: str = "logged_out"
