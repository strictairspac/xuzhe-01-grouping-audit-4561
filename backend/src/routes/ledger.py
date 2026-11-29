from fastapi import APIRouter, Depends, HTTPException, Query

from src.repositories import ledger
from src.security.access import actor


router = APIRouter(prefix="/api/ledger", tags=["ledger"])


@router.get("/accounts", dependencies=[Depends(actor)])
def accounts():
    return {"items": ledger.read_account()}


@router.get("/accounts/{carrier}", dependencies=[Depends(actor)])
def account(carrier: str):
    value = ledger.read_account(carrier)
    if value is None:
        raise HTTPException(404, "Carrier account not found")
    return value


@router.get("/holds/{batch_id}", dependencies=[Depends(actor)])
def hold(batch_id: str):
    from src.database import engine

    with engine.connect() as connection:
        value = ledger.read_hold(connection, batch_id)
        if value is None:
            raise HTTPException(404, "No prepayment hold for this batch")
        return value


@router.get("/deductions/{batch_id}", dependencies=[Depends(actor)])
def deduction(batch_id: str):
    from src.database import engine

    with engine.connect() as connection:
        value = ledger.read_deduction(connection, batch_id)
    if value is None:
        raise HTTPException(404, "No deduction for this batch")
    return value
