import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agent.checkpointer import open_agent_checkpointer
from app.agent.graph import create_agent_graph
from app.api.routes import router, run_durable_worker
from app.core.config import get_settings
from app.core.database import get_session_factory

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

settings = get_settings()


@asynccontextmanager
async def lifespan(application: FastAPI):
    async with open_agent_checkpointer() as checkpointer:
        application.state.agent_graph = create_agent_graph(checkpointer)
        stop_worker = asyncio.Event()
        worker_task = asyncio.create_task(run_durable_worker(application, stop_worker))
        try:
            yield
        finally:
            stop_worker.set()
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.state.agent_graph = create_agent_graph()
app.state.agent_session_factory = get_session_factory()
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router, prefix=settings.api_prefix)


@app.get("/")
async def root() -> dict:
    return {"name": settings.app_name, "version": "0.1.0", "docs": "/docs"}
