from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import make_url, text

from app.core.config import Settings, get_settings
from app.db.engine import SessionDep


def test_session_dep_uses_the_database_from_settings(test_database_url: str) -> None:
    app = FastAPI()

    @app.get("/db")
    async def which_database(session: SessionDep) -> dict[str, str | None]:
        return {"database": await session.scalar(text("SELECT current_database()"))}

    # Set before startup: the engine is created once, when the lifespan starts.
    app.dependency_overrides[get_settings] = lambda: Settings(
        jwt_secret=SecretStr("unused"), ai_database_url=SecretStr(test_database_url)
    )
    with TestClient(app) as client:
        response = client.get("/db")

    assert response.json() == {"database": make_url(test_database_url).database}
