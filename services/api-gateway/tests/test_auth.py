"""Proper tests for authentication endpoints."""

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker

from shared.database import get_db
from shared.models import Base, User, LdapConfig as LdapConfigRow
from shared.security import get_password_hash
from main import app

pytestmark = pytest.mark.asyncio


# Use async SQLite for isolated tests
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


async def override_get_db():
    async with TestSessionLocal() as session:
        yield session


app.dependency_overrides[get_db] = override_get_db


@pytest_asyncio.fixture(autouse=True)
async def setup_database():
    """Create all tables before each test and drop them after."""
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def test_user():
    """Create a standard test user in the database."""
    async with TestSessionLocal() as session:
        user = User(
            username="testuser",
            email="test@example.com",
            password_hash=get_password_hash("testpass"),
            auth_backend="local",
            role="user",
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def test_admin():
    """Create an admin test user in the database."""
    async with TestSessionLocal() as session:
        user = User(
            username="testadmin",
            email="admin@example.com",
            password_hash=get_password_hash("adminpass"),
            auth_backend="local",
            role="admin",
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def disabled_user():
    """Create a disabled test user in the database."""
    async with TestSessionLocal() as session:
        user = User(
            username="disableduser",
            email="disabled@example.com",
            password_hash=get_password_hash("disabledpass"),
            auth_backend="local",
            role="user",
            is_active=False,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def readonly_user():
    """Create a read-only test user in the database."""
    async with TestSessionLocal() as session:
        user = User(
            username="ldapreader",
            email="ldapreader@example.com",
            password_hash=get_password_hash("ldapreaderpass"),
            auth_backend="local",
            role="readonly",
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


class TestLogin:
    async def test_login_missing_fields(self, client: AsyncClient):
        response = await client.post("/api/v1/auth/login", json={})
        assert response.status_code == 422

    async def test_login_invalid_credentials(self, client: AsyncClient):
        response = await client.post("/api/v1/auth/login", json={
            "username": "nonexistent",
            "password": "wrongpass"
        })
        assert response.status_code == 401
        assert "detail" in response.json()

    async def test_login_valid_user(self, client: AsyncClient, test_user):
        response = await client.post("/api/v1/auth/login", json={
            "username": "testuser",
            "password": "testpass"
        })
        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert data["user"]["username"] == "testuser"
        assert data["user"]["email"] == "test@example.com"
        assert data["user"]["role"] == "user"

    async def test_login_disabled_user(self, client: AsyncClient, disabled_user):
        response = await client.post("/api/v1/auth/login", json={
            "username": "disableduser",
            "password": "disabledpass"
        })
        assert response.status_code == 403
        assert "disabled" in response.json()["detail"].lower()

    async def test_login_wrong_password(self, client: AsyncClient, test_user):
        response = await client.post("/api/v1/auth/login", json={
            "username": "testuser",
            "password": "wrongpassword"
        })
        assert response.status_code == 401


class TestGetCurrentUser:
    async def test_me_without_token(self, client: AsyncClient):
        # No token -> HTTPBearer auto_error rejects with 401 + WWW-Authenticate
        # (fastapi >= 0.115; 0.109 still returned 403).
        response = await client.get("/api/v1/auth/me")
        assert response.status_code == 401

    async def test_me_with_invalid_token(self, client: AsyncClient):
        response = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer invalidtoken"}
        )
        assert response.status_code == 401

    async def test_me_with_valid_token(self, client: AsyncClient, test_user):
        # Login to get token
        login_resp = await client.post("/api/v1/auth/login", json={
            "username": "testuser",
            "password": "testpass"
        })
        token = login_resp.json()["access_token"]

        # Use token to fetch current user
        response = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["username"] == "testuser"
        assert data["email"] == "test@example.com"

    async def test_me_admin_user(self, client: AsyncClient, test_admin):
        login_resp = await client.post("/api/v1/auth/login", json={
            "username": "testadmin",
            "password": "adminpass"
        })
        token = login_resp.json()["access_token"]

        response = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        assert response.json()["role"] == "admin"


async def _login_token(client: AsyncClient, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={
        "username": username,
        "password": password
    })
    assert resp.status_code == 200
    return resp.json()["access_token"]


class TestTokenLifecycle:
    """Auth dependencies must re-check the DB row on every request: a still-valid
    token dies with the user row, and admin rights follow the stored role."""

    async def test_deleted_user_token_rejected_with_401(self, client: AsyncClient, test_user):
        token = await _login_token(client, "testuser", "testpass")

        async with TestSessionLocal() as session:
            result = await session.execute(select(User).where(User.id == test_user.id))
            await session.delete(result.scalar_one())
            await session.commit()

        response = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 401, response.text

    async def test_disabled_user_token_rejected_with_401(self, client: AsyncClient, test_user):
        token = await _login_token(client, "testuser", "testpass")

        async with TestSessionLocal() as session:
            result = await session.execute(select(User).where(User.id == test_user.id))
            result.scalar_one().is_active = False
            await session.commit()

        response = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 401, response.text

    async def test_demoted_admin_loses_admin_access_with_403(self, client: AsyncClient, test_admin):
        token = await _login_token(client, "testadmin", "adminpass")

        async with TestSessionLocal() as session:
            result = await session.execute(select(User).where(User.id == test_admin.id))
            result.scalar_one().role = "user"
            await session.commit()

        response = await client.get(
            "/api/v1/audit",
            headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Admin access required"

    async def test_active_user_and_admin_still_authorized(self, client: AsyncClient, test_user, test_admin):
        user_token = await _login_token(client, "testuser", "testpass")
        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {user_token}"}
        )
        assert me_resp.status_code == 200
        assert me_resp.json()["username"] == "testuser"

        admin_token = await _login_token(client, "testadmin", "adminpass")
        audit_resp = await client.get(
            "/api/v1/audit",
            headers={"Authorization": f"Bearer {admin_token}"}
        )
        assert audit_resp.status_code == 200
        assert audit_resp.json() == []


class TestLdapAdminGate:
    """POST /auth/test-ldap is admin-only: it dials an operator-supplied LDAP
    server URL, a probe/SSRF primitive if left unauthenticated."""

    @staticmethod
    def _patch_ldap(monkeypatch):
        class _FakeConnection:
            def __init__(self, *args, **kwargs):
                pass

            def search(self, *args, **kwargs):
                return True

            def unbind(self):
                return True

        monkeypatch.setattr("ldap3.Server", lambda *args, **kwargs: object())
        monkeypatch.setattr("ldap3.Connection", _FakeConnection)

    @staticmethod
    def _ldap_payload() -> dict:
        return {
            "server_url": "ldap://ldap.example.test",
            "bind_dn": "cn=admin,dc=example,dc=test",
            "bind_password": "bind-secret",
            "base_dn": "dc=example,dc=test",
        }

    async def test_test_ldap_without_token_rejected_401(self, client: AsyncClient):
        response = await client.post("/api/v1/auth/test-ldap", json=self._ldap_payload())
        assert response.status_code == 401

    async def test_test_ldap_malformed_body_without_token_hits_auth_gate(self, client: AsyncClient):
        # Auth dependency runs before body validation: a body that would 422
        # must be rejected by the auth gate first.
        response = await client.post("/api/v1/auth/test-ldap", json={"garbage": True})
        assert response.status_code == 401

    async def test_test_ldap_readonly_user_rejected_403(self, client: AsyncClient, readonly_user, monkeypatch):
        self._patch_ldap(monkeypatch)
        token = await _login_token(client, "ldapreader", "ldapreaderpass")
        response = await client.post(
            "/api/v1/auth/test-ldap",
            json=self._ldap_payload(),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "Admin access required"

    async def test_test_ldap_admin_reaches_stubbed_ldap(self, client: AsyncClient, test_admin, monkeypatch):
        self._patch_ldap(monkeypatch)
        token = await _login_token(client, "testadmin", "adminpass")
        response = await client.post(
            "/api/v1/auth/test-ldap",
            json=self._ldap_payload(),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        assert response.json() == {"status": "success", "message": "LDAP connection successful"}


class TestLdapConfigPersistence:
    """LDAP config lives in the ldap_config table, not a module global: it is
    written through POST /auth/ldap-config, read back by a different engine,
    masked on GET, and removed by DELETE."""

    PAYLOAD = {
        "server_url": "ldap://ldap.example.test",
        "bind_dn": "cn=admin,dc=example,dc=test",
        "bind_password": "bind-secret",
        "base_dn": "dc=example,dc=test",
        "user_filter": "(objectClass=person)",
        "group_filter": "(objectClass=group)",
    }

    async def test_get_masks_bind_password(self, client: AsyncClient, test_admin):
        token = await _login_token(client, "testadmin", "adminpass")

        post = await client.post(
            "/api/v1/auth/ldap-config",
            json=self.PAYLOAD,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert post.status_code == 200, post.text
        assert post.json() == self.PAYLOAD  # POST echoes the input (unchanged shape)

        get = await client.get(
            "/api/v1/auth/ldap-config",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert get.status_code == 200, get.text
        data = get.json()
        assert data["bind_password"] == ""
        for field in ("server_url", "bind_dn", "base_dn", "user_filter", "group_filter"):
            assert data[field] == self.PAYLOAD[field]

    async def test_config_persists_for_a_fresh_engine(self, client: AsyncClient, tmp_path):
        # File-backed DB: a genuinely new engine must see what the app wrote.
        db_url = f"sqlite+aiosqlite:///{tmp_path / 'ldap-persist.db'}"
        file_engine = create_async_engine(db_url, future=True)
        FileSession = async_sessionmaker(file_engine, class_=AsyncSession, expire_on_commit=False)
        async with file_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with FileSession() as session:
            session.add(User(
                username="fileadmin",
                email="fileadmin@example.test",
                password_hash=get_password_hash("fileadminpass"),
                auth_backend="local",
                role="admin",
                is_active=True,
            ))
            await session.commit()

        async def override_file_db():
            async with FileSession() as session:
                yield session

        app.dependency_overrides[get_db] = override_file_db
        try:
            token = await _login_token(client, "fileadmin", "fileadminpass")
            resp = await client.post(
                "/api/v1/auth/ldap-config",
                json=self.PAYLOAD,
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200, resp.text
        finally:
            app.dependency_overrides[get_db] = override_get_db

        fresh_engine = create_async_engine(db_url, future=True)
        FreshSession = async_sessionmaker(fresh_engine, class_=AsyncSession, expire_on_commit=False)
        async with FreshSession() as session:
            result = await session.execute(select(LdapConfigRow))
            row = result.scalar_one()
            assert row.key == "default"
            assert row.server_url == self.PAYLOAD["server_url"]
            assert row.bind_dn == self.PAYLOAD["bind_dn"]
            assert row.bind_password == self.PAYLOAD["bind_password"]  # stored, not masked
            assert row.base_dn == self.PAYLOAD["base_dn"]
            assert row.user_filter == self.PAYLOAD["user_filter"]
            assert row.group_filter == self.PAYLOAD["group_filter"]
        await fresh_engine.dispose()
        await file_engine.dispose()

    async def test_delete_removes_config(self, client: AsyncClient, test_admin):
        token = await _login_token(client, "testadmin", "adminpass")
        post = await client.post(
            "/api/v1/auth/ldap-config",
            json=self.PAYLOAD,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert post.status_code == 200, post.text

        delete = await client.delete(
            "/api/v1/auth/ldap-config",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert delete.status_code == 200, delete.text
        assert delete.json() == {"status": "success", "message": "LDAP configuration cleared"}

        get = await client.get(
            "/api/v1/auth/ldap-config",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert get.status_code == 200, get.text
        assert get.json() is None

    async def test_login_via_ldap_reads_db_config(self, client: AsyncClient, test_admin, monkeypatch):
        token = await _login_token(client, "testadmin", "adminpass")
        post = await client.post(
            "/api/v1/auth/ldap-config",
            json=self.PAYLOAD,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert post.status_code == 200, post.text

        async with TestSessionLocal() as session:
            session.add(User(
                username="alice",
                email="alice@example.test",
                auth_backend="ldap",
                role="user",
                is_active=True,
            ))
            await session.commit()

        class _Attr:
            def __init__(self, value):
                self.value = value

        class _FakeEntry:
            entry_dn = "cn=alice,dc=example,dc=test"
            mail = _Attr("alice@example.test")
            givenName = _Attr("Alice")
            sn = _Attr("Doe")

        class _FakeConnection:
            def __init__(self, *args, **kwargs):
                self.entries = [_FakeEntry()]

            def search(self, *args, **kwargs):
                return True

            def unbind(self):
                return True

        monkeypatch.setattr("ldap3.Server", lambda *args, **kwargs: object())
        monkeypatch.setattr("ldap3.Connection", _FakeConnection)

        response = await client.post("/api/v1/auth/login", json={
            "username": "alice",
            "password": "ldapsecret",
        })
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["access_token"]
        assert data["user"]["username"] == "alice"
        assert data["user"]["email"] == "alice@example.test"

    async def test_update_with_empty_bind_password_preserves_stored(
        self, client: AsyncClient, test_admin
    ):
        """The web UI round-trips the masked GET; posting bind_password=""
        must not wipe the stored secret, other fields still update."""
        token = await _login_token(client, "testadmin", "adminpass")
        create_payload = dict(self.PAYLOAD)
        create_payload["bind_password"] = "real-secret"
        post = await client.post(
            "/api/v1/auth/ldap-config",
            json=create_payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert post.status_code == 200, post.text

        update_payload = dict(create_payload)
        update_payload["bind_password"] = ""  # masked value coming back
        update_payload["base_dn"] = "ou=people,dc=example,dc=test"
        update = await client.post(
            "/api/v1/auth/ldap-config",
            json=update_payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert update.status_code == 200, update.text

        async with TestSessionLocal() as session:
            result = await session.execute(select(LdapConfigRow))
            row = result.scalar_one()
            assert row.bind_password == "real-secret"
            assert row.base_dn == "ou=people,dc=example,dc=test"


class TestLdapLoginFilterEscaping:
    """A login username is interpolated into an LDAP search filter; filter
    metacharacters must be escaped so they cannot alter the expression."""

    async def test_metacharacter_username_401_and_escaped_filter(
        self, client: AsyncClient, test_admin, monkeypatch
    ):
        token = await _login_token(client, "testadmin", "adminpass")
        post = await client.post(
            "/api/v1/auth/ldap-config",
            json=TestLdapConfigPersistence.PAYLOAD,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert post.status_code == 200, post.text

        search_filters = []

        class _FakeConnection:
            def __init__(self, *args, **kwargs):
                self.entries = []

            def search(self, *args, **kwargs):
                search_filters.append(kwargs.get("search_filter"))
                return True

            def unbind(self):
                return True

        monkeypatch.setattr("ldap3.Server", lambda *args, **kwargs: object())
        monkeypatch.setattr("ldap3.Connection", _FakeConnection)

        response = await client.post("/api/v1/auth/login", json={
            "username": "*)(objectClass=*))(&(cn=*",
            "password": "ldapsecret",
        })
        assert response.status_code == 401, response.text

        assert len(search_filters) == 1
        # Escaped form is in the filter, the raw injection is not
        assert "\\2a\\29\\28objectClass" in search_filters[0]
        assert "objectClass=*))(&(cn=" not in search_filters[0]
