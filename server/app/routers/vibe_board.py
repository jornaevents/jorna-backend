"""GET /vibe-board — the photos a client hearts to show their vibe
(Suggest vendors plan, PR 3). Public reference data, like /taxonomy; a
client's hearts are saved on the event (PATCH /events/{id} vibe_picks)."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.services.vibe_board_service import board

router = APIRouter(tags=["vibe board"])


@router.get("/vibe-board", summary="The vibe board's photos, each with its vibe words")
def vibe_board_route(db: Session = Depends(get_db)):
    return {"images": board(db)}
