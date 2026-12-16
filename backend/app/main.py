import logging
import re

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import audio, users, analysis
from app.core.config import settings


class LocalMediaAccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return True
        path = str(record.args[2]).split("?", 1)[0]
        return not re.search(r"/api/v1/audio/[^/]+/content/?$", path)


logging.getLogger("uvicorn.access").addFilter(LocalMediaAccessLogFilter())

app = FastAPI(title="Harmonix API",
              description="Backend API for Harmonix.",
              version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Range"]
)

app.include_router(users.router, prefix="/api/v1")
app.include_router(audio.router, prefix="/api/v1")
app.include_router(analysis.router, prefix="/api/v1")

@app.get("/", tags=["Root"])
async def root():
    return {"message": "Welcome to Harmonix!"}

@app.get("/api/v1/health", tags=["Health"])
async def get_health():
    return {"status": "ok"}
