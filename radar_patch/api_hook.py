"""Optional: trigger your existing run from n8n Cloud (HTTP Request node, cron 09:00, timezone Asia/Kolkata).
n8n Cloud needs a publicly reachable URL for your FastAPI app. Keep the secret in an env var."""
import os
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException

router = APIRouter()

def make_router(run_callback):
    @router.post("/internal/run-daily")
    def run_daily(bg: BackgroundTasks, x_radar_token: str = Header(default="")):
        if not os.getenv("RADAR_TOKEN") or x_radar_token != os.getenv("RADAR_TOKEN"):
            raise HTTPException(401, "bad token")
        bg.add_task(run_callback)       # your existing scheduler entry point
        return {"accepted": True}
    return router
