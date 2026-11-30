"""Portal actor mapping for fastapi-audit."""

from types import SimpleNamespace

from middleware.audit import (
    PortalAuditMiddleware,
    _ANONYMOUS_ACTOR,
    _resolved_actor,
    actor_from_user,
    build_audit_config,
    is_auth_audit_path,
)
from starlette.datastructures import Headers


def test_superuser_is_platform_admin():
    actor = actor_from_user(user_id="11111111-1111-1111-1111-111111111111", email="a@b.c", is_superuser=True)
    assert actor["actor_type"] == "platform_admin"
    assert actor["actor_email"] == "a@b.c"


def test_member_is_tenant_user():
    actor = actor_from_user(user_id=SimpleNamespace(), email=None, is_superuser=False)
    assert actor["actor_type"] == "tenant_user"
    assert actor["actor_id"]


def test_auth_routes_are_audited_without_a_session():
    assert is_auth_audit_path("/auth/signin")
    assert is_auth_audit_path("/auth")
    assert not is_auth_audit_path("/datasets")
    assert not is_auth_audit_path("/authors")


def test_resolved_actor_is_used_instead_of_bearer_token():
    middleware = PortalAuditMiddleware(app=None, config=build_audit_config())
    token = _resolved_actor.set(
        {
            "actor_id": "user-1",
            "actor_type": "tenant_user",
            "actor_email": "user@example.com",
        }
    )
    try:
        actor = middleware._extract_actor(Headers({"authorization": "Bearer forged.token.value"}))
    finally:
        _resolved_actor.reset(token)

    assert actor is not None
    assert actor["actor_id"] == "user-1"


def test_missing_actor_does_not_fall_back_to_a_client_jwt():
    middleware = PortalAuditMiddleware(app=None, config=build_audit_config())
    token = _resolved_actor.set(None)
    try:
        actor = middleware._extract_actor(Headers({"authorization": "Bearer forged.token.value"}))
    finally:
        _resolved_actor.reset(token)

    assert actor is None


def test_anonymous_auth_actor_shape():
    assert _ANONYMOUS_ACTOR["actor_type"] == "anonymous"
