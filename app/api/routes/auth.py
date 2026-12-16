from fastapi import APIRouter, Depends, HTTPException, Request, status
from redis import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.cache import get_redis
from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import LoginRequest, Token
from app.schemas.user import UserCreate, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])

LOGIN_FAIL_EMAIL_PREFIX = "login_fail:"
LOGIN_FAIL_IP_PREFIX = "login_fail_ip:"


def _register_failed_attempt(r: Redis, key: str, window_seconds: int) -> int:
    """Count a failed attempt and make sure the key expires, in one atomic round trip.

    INCR and EXPIRE run together as a single Redis transaction, so there's no gap
    where a crash between them could leave the key with no expiry. NX keeps the
    expiry from being pushed back on every later failure.
    """
    pipe = r.pipeline()
    pipe.incr(key)
    pipe.expire(key, window_seconds, nx=True)
    count, _ = pipe.execute()
    return count


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(payload: UserCreate, db: Session = Depends(get_db)) -> User:
    email = payload.email.lower()

    existing = db.query(User).filter(User.email == email).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )

    user = User(
        email=email,
        full_name=payload.full_name,
        hashed_password=hash_password(payload.password),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )
    db.refresh(user)
    return user


@router.post("/login", response_model=Token)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    r: Redis = Depends(get_redis),
) -> Token:
    settings = get_settings()
    email = payload.email.lower()
    client_ip = request.client.host if request.client else "unknown"

    email_key = f"{LOGIN_FAIL_EMAIL_PREFIX}{email}"
    ip_key = f"{LOGIN_FAIL_IP_PREFIX}{client_ip}"

    too_many_requests = HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many failed login attempts. Try again later.",
    )

    email_attempts = r.get(email_key)
    if email_attempts is not None and int(email_attempts) >= settings.login_fail_max_attempts_per_email:
        raise too_many_requests

    ip_attempts = r.get(ip_key)
    if ip_attempts is not None and int(ip_attempts) >= settings.login_fail_max_attempts_per_ip:
        raise too_many_requests

    user = db.query(User).filter(User.email == email).first()

    if user is None or not verify_password(payload.password, user.hashed_password):
        _register_failed_attempt(r, email_key, settings.login_fail_window_seconds)
        _register_failed_attempt(r, ip_key, settings.login_fail_window_seconds)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    r.delete(email_key)
    access_token = create_access_token(subject=str(user.id))
    return Token(access_token=access_token)
