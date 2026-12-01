"""Expose the local route guide asset alongside the campus API."""

from pathlib import Path

from fastapi.responses import FileResponse

from .app import app


@app.get("/assets/route-mascot.png", include_in_schema=False)
def route_mascot():
    return FileResponse(Path(__file__).with_name("route-mascot.png"), media_type="image/png")
