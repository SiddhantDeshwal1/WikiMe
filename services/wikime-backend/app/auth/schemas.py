from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    """Email and password credentials for user authentication."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class SignupStartRequest(BaseModel):
    """Registration payload to initiate an email OTP signup challenge."""

    display_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class SignupResendRequest(BaseModel):
    """Payload to resend an OTP code for an unverified signup challenge."""

    email: EmailStr


class SignupVerifyRequest(BaseModel):
    """Payload to verify a 6-digit signup OTP code and create the account."""

    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class SignupChallengeResponse(BaseModel):
    """Metadata returned when an email OTP verification challenge is active."""

    status: str = "verification_required"
    email: str
    expires_in: int
    resend_cooldown_seconds: int


class OAuthLinkStartResponse(BaseModel):
    """Authorization URL returned when starting an authenticated OAuth link flow."""

    authorization_url: str


class OAuthExchangeRequest(BaseModel):
    """One-time callback exchange code payload for completing an OAuth flow."""

    code: str = Field(min_length=16, max_length=256)


class ConnectedIdentityItem(BaseModel):
    """Metadata describing a linked OAuth provider identity on a user account."""

    provider: str
    provider_email: str | None = None
    connected_at: datetime
    can_unlink: bool


class IdentitiesResponse(BaseModel):
    """Connected sign-in methods and provider availability for the current user."""

    email: str
    has_password: bool
    enabled_providers: list[str]
    identities: list[ConnectedIdentityItem]


class UserSummary(BaseModel):
    """Public user profile fields returned after authentication."""

    id: UUID
    email: str
    display_name: str | None = None
    is_active: bool
    share_testing_data: bool = False
    privacy_notice_acknowledged: bool = False
    privacy_notice_acknowledged_at: datetime | None = None
    preferred_model_profile: Literal["everyday", "reasoning"] = "everyday"
    preferred_effort_everyday: Literal["low", "medium", "high"] = "low"
    preferred_effort_reasoning: Literal["low", "medium", "high"] = "high"


class UpdatePreferencesRequest(BaseModel):
    """Payload to update user display name, testing data sharing, and privacy acknowledgement."""

    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    share_testing_data: bool | None = None
    acknowledge_privacy_notice: bool = False
    preferred_model_profile: Literal["everyday", "reasoning"] | None = None
    preferred_effort_everyday: Literal["low", "medium", "high"] | None = None
    preferred_effort_reasoning: Literal["low", "medium", "high"] | None = None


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


class CapabilityFlag(BaseModel):
    """Boolean availability flag for a public authentication capability."""

    enabled: bool


class OAuthCapabilities(BaseModel):
    """Configured OAuth provider availability flags."""

    google: CapabilityFlag
    github: CapabilityFlag


class AuthCapabilitiesResponse(BaseModel):
    """Public non-secret authentication capabilities exposed to clients."""

    email_signup: CapabilityFlag
    oauth: OAuthCapabilities
