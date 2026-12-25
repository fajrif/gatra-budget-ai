"""Every error response is {"error": "..."}, like the Go backend's, because the frontend reads
body.error. FastAPI's default would be {"detail": ...}."""

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


def install_error_handlers(app: FastAPI) -> None:
    # Starlette's HTTPException also covers routing errors (404 unknown path, 405 method),
    # and FastAPI's HTTPException is a subclass of it.
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {"error": "Data permintaan tidak valid", "errors": jsonable_encoder(exc.errors())},
            status_code=422,
        )
