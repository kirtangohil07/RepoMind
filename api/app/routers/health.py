from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health():
    return {"status": "healthy", "service": "repomind-api"}


@router.get("/ready")
async def ready():
    from app.database import engine
    from repomind_common.queue import JobQueue

    try:
        async with engine.connect() as conn:
            await conn.execute(__import__("sqlalchemy").text("SELECT 1"))
        queue = JobQueue()
        depths = await queue.get_queue_depth()
        await queue.close()
        return {"status": "ready", "queues": depths}
    except Exception as e:
        return {"status": "not_ready", "error": str(e)}
