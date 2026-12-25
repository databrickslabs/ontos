from pydantic import BaseModel
from typing import Optional, List, Dict

from src.common.features import FeatureAccessLevel


class UserInfo(BaseModel):
    """Model representing user information from request headers"""
    email: str | None
    username: str | None
    user: str | None
    ip: str | None
    groups: Optional[List[str]] = None
    # Why the identity above is incomplete, if it is (None = fully resolved).
    # One of the IDENTITY_ISSUE_* codes below; the UI explains each one.
    identity_issue: Optional[str] = None


# The user's workspace groups could not be read (SCIM returned none), so the
# email stands in as the only group.
IDENTITY_ISSUE_GROUPS_UNAVAILABLE = "groups_unavailable"
# The Apps proxy forwarded no user token (x-forwarded-access-token), and the
# service principal could not look the user up either.
IDENTITY_ISSUE_USER_TOKEN_MISSING = "user_token_missing"
# The forwarded user token lacks the OAuth scopes to read the user
# (typically the consent prompt was not accepted for the current scope set).
IDENTITY_ISSUE_SCOPE_MISSING = "scope_missing"
# The user token was present but reading the user with it failed otherwise.
IDENTITY_ISSUE_LOOKUP_FAILED = "lookup_failed"

# Type alias for the permissions response
UserPermissions = Dict[str, FeatureAccessLevel]


class UserNavigation(BaseModel):
    """What the current user's menus hide (#1325). Visibility only, never access."""
    hidden_features: List[str] = []
