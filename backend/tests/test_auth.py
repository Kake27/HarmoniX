import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.deps import get_db
from app.core.auth import LOCAL_AUTH_HEADER, LOCAL_USER_ID, get_current_user
from app.core.config import Settings
from app.main import app
from app.models.user import User


class AuthDatabase:
    def __init__(self, user=None, *, fail_commit=False) -> None:
        self.user = user
        self.fail_commit = fail_commit
        self.statement = None
        self.committed = False
        self.rolled_back = False

    def execute(self, statement) -> None:
        self.statement = statement

    def commit(self) -> None:
        if self.fail_commit:
            raise RuntimeError("database password must not be exposed")
        self.committed = True

    def get(self, model, user_id):
        self.lookup = (model, user_id)
        return self.user

    def rollback(self) -> None:
        self.rolled_back = True


def credentials(token: str = "test-token") -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def auth_response(status_code: int, payload=None):
    return SimpleNamespace(
        status_code=status_code,
        json=lambda: payload,
    )


class CurrentUserTests(unittest.TestCase):
    @patch("app.core.auth.settings.college_only", True)
    @patch("app.core.auth.httpx.get")
    def test_college_policy_requires_confirmed_exact_domain(self, get):
        for email, confirmed, allowed in [
            ("student@itbhu.ac.in", True, True),
            ("student@IITBHU.AC.IN", True, True),
            ("student@gmail.com", True, False),
            ("student@iitbhu.ac.in.fake.com", True, False),
            ("student@iitbhu.ac.in", False, False),
        ]:
            with self.subTest(email=email, confirmed=confirmed):
                user = User(id=uuid.uuid4(), email=email)
                get.return_value = auth_response(200, {
                    "id": str(user.id), "email": email,
                    "email_confirmed_at": "2026-12-23T00:00:00Z" if confirmed else None,
                })
                db = AuthDatabase(user)
                if allowed:
                    self.assertIs(get_current_user(credentials(), db), user)
                else:
                    with self.assertRaises(HTTPException) as caught:
                        get_current_user(credentials(), db)
                    self.assertEqual(caught.exception.status_code, 403)
                    self.assertFalse(db.committed)

    @patch("app.core.auth.settings.college_only", True)
    @patch("app.core.auth.httpx.get")
    def test_grandfathering_requires_trusted_boolean_flag_and_confirmed_email(self, get):
        for app_metadata, user_metadata, confirmed, allowed in [
            ({"harmonix_grandfathered": True}, {}, True, True),
            ({"harmonix_grandfathered": True}, {}, False, False),
            ({"harmonix_grandfathered": False}, {}, True, False),
            ({"harmonix_grandfathered": "true"}, {}, True, False),
            (None, {"harmonix_grandfathered": True}, True, False),
            ({}, {}, True, False),
        ]:
            with self.subTest(app_metadata=app_metadata, user_metadata=user_metadata, confirmed=confirmed):
                user = User(id=uuid.uuid4(), email="legacy@example.com")
                get.return_value = auth_response(200, {
                    "id": str(user.id), "email": user.email,
                    "app_metadata": app_metadata, "user_metadata": user_metadata,
                    "email_confirmed_at": "2026-12-23T00:00:00Z" if confirmed else None,
                })
                # Even an existing local profile must not bypass the policy.
                db = AuthDatabase(user)
                if allowed:
                    self.assertIs(get_current_user(credentials(), db), user)
                else:
                    with self.assertRaises(HTTPException) as caught:
                        get_current_user(credentials(), db)
                    self.assertEqual(caught.exception.status_code, 403)
                    self.assertFalse(db.committed)

    def test_requires_bearer_credentials(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            get_current_user(None, AuthDatabase())

        self.assertEqual(raised.exception.status_code, 401)
        self.assertEqual(raised.exception.headers["WWW-Authenticate"], "Bearer")

    @patch("app.core.auth.httpx.get", side_effect=httpx.TimeoutException("timeout"))
    def test_auth_service_timeout_returns_service_unavailable(self, get) -> None:
        with self.assertRaises(HTTPException) as raised:
            get_current_user(credentials(), AuthDatabase())

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.detail, "Authentication service timed out")
        get.assert_called_once()

    @patch("app.core.auth.httpx.get", side_effect=httpx.ConnectError("offline"))
    def test_auth_service_request_error_returns_service_unavailable(self, get) -> None:
        with self.assertRaises(HTTPException) as raised:
            get_current_user(credentials(), AuthDatabase())

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            "Authentication service is unavailable",
        )
        get.assert_called_once()

    @patch("app.core.auth.httpx.get")
    def test_rejects_invalid_or_expired_tokens(self, get) -> None:
        for status_code in (401, 403):
            with self.subTest(status_code=status_code):
                get.return_value = auth_response(status_code)
                with self.assertRaises(HTTPException) as raised:
                    get_current_user(credentials(), AuthDatabase())
                self.assertEqual(raised.exception.status_code, 401)
                self.assertEqual(
                    raised.exception.headers["WWW-Authenticate"],
                    "Bearer",
                )

    @patch("app.core.auth.httpx.get")
    def test_non_success_auth_service_response_is_not_exposed(self, get) -> None:
        get.return_value = auth_response(500, {"message": "internal details"})

        with self.assertRaises(HTTPException) as raised:
            get_current_user(credentials(), AuthDatabase())

        self.assertEqual(raised.exception.status_code, 502)
        self.assertNotIn("internal details", raised.exception.detail)

    @patch("app.core.auth.httpx.get")
    def test_rejects_malformed_identity_responses(self, get) -> None:
        for payload in (None, {}, {"id": "not-a-uuid"}):
            with self.subTest(payload=payload):
                get.return_value = auth_response(200, payload)
                with self.assertRaises(HTTPException) as raised:
                    get_current_user(credentials(), AuthDatabase())
                self.assertEqual(raised.exception.status_code, 502)

    @patch("app.core.auth.httpx.get")
    def test_requires_email_from_validated_identity(self, get) -> None:
        get.return_value = auth_response(
            200,
            {"id": str(uuid.uuid4()), "email": ""},
        )

        with self.assertRaises(HTTPException) as raised:
            get_current_user(credentials(), AuthDatabase())

        self.assertEqual(raised.exception.status_code, 403)

    @patch("app.core.auth.httpx.get")
    def test_syncs_user_identity_and_limits_optional_name(self, get) -> None:
        user_id = uuid.uuid4()
        name = "n" * 150
        user = User(
            id=user_id,
            email="listener@example.com",
            name=name[:100],
            created_at=datetime.now(timezone.utc),
        )
        db = AuthDatabase(user)
        get.return_value = auth_response(
            200,
            {
                "id": str(user_id),
                "email": user.email,
                "user_metadata": {"full_name": name},
            },
        )

        result = get_current_user(credentials(), db)

        self.assertIs(result, user)
        self.assertTrue(db.committed)
        self.assertFalse(db.rolled_back)
        self.assertIsNotNone(db.statement)
        self.assertEqual(db.lookup, (User, user_id))
        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertTrue(args[0].endswith("/auth/v1/user"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-token")
        self.assertTrue(kwargs["headers"]["apikey"])
        self.assertEqual(kwargs["timeout"], 10.0)

    @patch("app.core.auth.httpx.get")
    def test_ignores_malformed_optional_metadata(self, get) -> None:
        user_id = uuid.uuid4()
        user = User(
            id=user_id,
            email="listener@example.com",
            name=None,
            created_at=datetime.now(timezone.utc),
        )
        db = AuthDatabase(user)
        get.return_value = auth_response(
            200,
            {
                "id": str(user_id),
                "email": user.email,
                "user_metadata": ["not", "an", "object"],
            },
        )

        result = get_current_user(credentials(), db)

        self.assertIs(result, user)
        self.assertTrue(db.committed)

    @patch("app.core.auth.httpx.get")
    def test_database_failure_rolls_back_without_leaking_details(self, get) -> None:
        user_id = uuid.uuid4()
        get.return_value = auth_response(
            200,
            {"id": str(user_id), "email": "listener@example.com"},
        )
        db = AuthDatabase(fail_commit=True)

        with self.assertRaises(HTTPException) as raised:
            get_current_user(credentials(), db)

        self.assertEqual(raised.exception.status_code, 500)
        self.assertEqual(
            raised.exception.detail,
            "Could not synchronize the user profile",
        )
        self.assertNotIn("password", raised.exception.detail)
        self.assertTrue(db.rolled_back)

    @patch("app.core.auth.httpx.get")
    def test_missing_database_profile_is_rolled_back(self, get) -> None:
        get.return_value = auth_response(
            200,
            {"id": str(uuid.uuid4()), "email": "listener@example.com"},
        )
        db = AuthDatabase()

        with self.assertRaises(HTTPException) as raised:
            get_current_user(credentials(), db)

        self.assertEqual(raised.exception.status_code, 500)
        self.assertEqual(raised.exception.detail, "Could not load the user profile")
        self.assertTrue(db.rolled_back)


class AuthenticationApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.client.close()

    def test_protected_profile_route_rejects_missing_token(self) -> None:
        def override_db():
            yield AuthDatabase()

        app.dependency_overrides[get_db] = override_db
        response = self.client.get("/api/v1/users/me", headers={LOCAL_AUTH_HEADER: "1"})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")

    def test_profile_route_returns_only_authenticated_profile(self) -> None:
        user = User(
            id=uuid.uuid4(),
            email="listener@example.com",
            name="Listener",
            created_at=datetime.now(timezone.utc),
        )
        app.dependency_overrides[get_db] = lambda: iter((AuthDatabase(),))
        from app.core.auth import get_current_user

        app.dependency_overrides[get_current_user] = lambda: user
        response = self.client.get("/api/v1/users/me")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["id"], str(user.id))
        self.assertEqual(response.json()["email"], user.email)
        self.assertNotIn("password", response.json())

    @patch("app.core.auth.settings.auth_mode", "local")
    @patch("app.core.auth.httpx.get")
    def test_local_profile_is_created_without_supabase_and_reused(self, supabase_request) -> None:
        user = User(
            id=LOCAL_USER_ID,
            email="local-user@example.com",
            name="Local user",
            created_at=datetime.now(timezone.utc),
        )
        db = AuthDatabase(user)
        app.dependency_overrides[get_db] = lambda: db
        headers = {LOCAL_AUTH_HEADER: "1"}

        self.assertEqual(self.client.get("/api/v1/users/me").status_code, 403)
        with patch.object(db, "get", side_effect=(None, user, user)) as get:
            for _ in range(2):
                response = self.client.get("/api/v1/users/me", headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["id"], str(LOCAL_USER_ID))

        self.assertEqual(get.call_count, 3)
        self.assertTrue(db.committed)
        self.assertEqual(db.statement.compile().params["id"], LOCAL_USER_ID)
        supabase_request.assert_not_called()


class AuthSettingsTests(unittest.TestCase):
    def test_auto_selects_local_only_for_local_configuration(self) -> None:
        values = {
            "auth_mode": "auto",
            "supabase_url": "",
            "supabase_publishable_key": "",
            "database_url": "postgresql+psycopg://test:test@db:5432/harmonix",
            "frontend_url": "http://localhost:5173",
        }
        self.assertEqual(Settings(_env_file=None, **values).auth_mode, "local")
        hosted = {
            **values,
            "database_url": "postgresql+psycopg://test:test@postgres.example.com/harmonix",
            "supabase_url": "https://project.supabase.co",
            "supabase_publishable_key": "test-key",
        }
        self.assertEqual(Settings(_env_file=None, **hosted).auth_mode, "supabase")
        for overrides in (
            {"database_url": hosted["database_url"]},
            {"frontend_url": "https://app.example.com"},
            {"supabase_url": hosted["supabase_url"]},
            {"auth_mode": "supabase"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                Settings(_env_file=None, **(values | overrides))


if __name__ == "__main__":
    unittest.main()
