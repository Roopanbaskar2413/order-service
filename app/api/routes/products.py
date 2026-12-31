import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.cache import get_redis
from app.db.session import get_db
from app.models.product import Product
from app.models.user import User
from app.schemas.product import ProductCreate, ProductOut, ProductUpdate

router = APIRouter(prefix="/products", tags=["products"])
logger = logging.getLogger(__name__)

PRODUCTS_LIST_CACHE_PATTERN = "products:list:*"
PRODUCTS_LIST_CACHE_TTL_SECONDS = 60


def invalidate_products_cache(r: Redis) -> None:
    # Called after the database commit, so a Redis failure must not turn a saved
    # change into an error. Any old entry expires by itself within the TTL.
    try:
        keys = list(r.scan_iter(match=PRODUCTS_LIST_CACHE_PATTERN))
        if keys:
            r.delete(*keys)
    except RedisError:
        logger.warning("Could not clear the product list cache", exc_info=True)


# Product endpoints: anyone can read, only admins can change.
@router.get("", response_model=list[ProductOut])
def list_products(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    r: Redis = Depends(get_redis),
) -> list[dict]:
    cache_key = f"products:list:{limit}:{offset}"
    cached = r.get(cache_key)
    if cached is not None:
        return json.loads(cached)

    products = (
        db.query(Product)
        .order_by(Product.id)
        .limit(limit)
        .offset(offset)
        .all()
    )
    data = [ProductOut.model_validate(p).model_dump(mode="json") for p in products]
    r.setex(cache_key, PRODUCTS_LIST_CACHE_TTL_SECONDS, json.dumps(data))
    return data


@router.get("/{product_id}", response_model=ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db)) -> Product:
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


@router.post("", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
    r: Redis = Depends(get_redis),
) -> Product:
    product = Product(**payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    invalidate_products_cache(r)
    return product


@router.put("/{product_id}", response_model=ProductOut)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
    r: Redis = Depends(get_redis),
) -> Product:
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(product, field, value)

    db.commit()
    db.refresh(product)
    invalidate_products_cache(r)
    return product


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
    r: Redis = Depends(get_redis),
) -> None:
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    db.delete(product)
    try:
        db.commit()
    except IntegrityError:
        # order_items points at this product (ondelete RESTRICT), so old orders keep it.
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Product is part of an order and can't be deleted",
        )
    invalidate_products_cache(r)
