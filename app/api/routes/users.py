from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.db.session import get_db
from app.models.user import User
from app.schemas.user import AccountEmail, AdminUserOut, UserOut

router = APIRouter(prefix="/users", tags=["users"])


def _find_user(db: Session, email: str) -> User:
    user = db.query(User).filter(User.email == email.lower()).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


def _set_active(db: Session, user: User, is_active: bool) -> User:
    user.is_active = is_active
    db.commit()
    db.refresh(user)
    return user


@router.get("/me", response_model=UserOut)
def read_me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


# The email goes in the body, not the URL, so it stays out of access logs.
@router.post("/deactivate", response_model=AdminUserOut)
def deactivate_user(
    payload: AccountEmail,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> User:
    user = _find_user(db, payload.email)
    # Otherwise the only admin could lock everyone out of this and the product routes.
    if user.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You can't deactivate your own account",
        )
    return _set_active(db, user, False)


@router.post("/reactivate", response_model=AdminUserOut)
def reactivate_user(
    payload: AccountEmail,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> User:
    return _set_active(db, _find_user(db, payload.email), True)


@router.get("/deactivated", response_model=list[AdminUserOut])
def list_deactivated(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[User]:
    return db.query(User).filter(User.is_active.is_(False)).order_by(User.id).all()
