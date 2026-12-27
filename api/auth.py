"""JWT authentication. The token contains the bank of the user."""

import time

import jwt
from django.conf import settings
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from adapter.models import TenantUser

ALGORITHM = "HS256"
ISSUER = "teamsec-adapter"


def create_token(member: TenantUser) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "sub": str(member.user_id),
        "tenant_id": member.tenant_id,
        "iat": now,
        "exp": now + settings.JWT_TTL_SECONDS,
    }
    return jwt.encode(claims, settings.JWT_SECRET, ALGORITHM)


class JWTAuthentication(BaseAuthentication):
    def authenticate_header(self, request):
        return "Bearer"  # makes DRF answer 401, not 403

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts:
            return None
        if len(parts) != 2 or parts[0].lower() != b"bearer":
            raise AuthenticationFailed("use the header: Authorization: Bearer <token>")
        try:
            claims = jwt.decode(
                parts[1],
                settings.JWT_SECRET,
                algorithms=[ALGORITHM],
                issuer=ISSUER,
                options={"require": ["exp", "sub", "tenant_id"]},
            )
            user_id = int(claims["sub"])
        except (jwt.InvalidTokenError, ValueError):
            raise AuthenticationFailed("the token is not valid") from None
        # Read the membership again: a disabled or moved user loses access immediately.
        member = TenantUser.objects.select_related("user").filter(user_id=user_id, user__is_active=True).first()
        if member is None or member.tenant_id != claims["tenant_id"]:
            raise AuthenticationFailed("the token is not valid")
        return member.user, member
