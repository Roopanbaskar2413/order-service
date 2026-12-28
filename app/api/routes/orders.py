from collections import Counter
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from redis import Redis
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.routes.products import invalidate_products_cache
from app.core.cache import get_redis
from app.db.session import get_db
from app.models.order import Order, OrderItem
from app.models.product import Product
from app.models.user import User
from app.schemas.order import OrderCreate, OrderOut

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    r: Redis = Depends(get_redis),
) -> Order:
    product_ids = sorted({item.product_id for item in payload.items})

    # Lock in a stable order (by id) so two concurrent orders can't deadlock each other.
    products_by_id = {
        p.id: p
        for p in db.query(Product)
        .filter(Product.id.in_(product_ids))
        .order_by(Product.id)
        .with_for_update()
        .all()
    }

    # The same product can appear on more than one line, so check stock against the total.
    wanted: Counter[int] = Counter()
    for item in payload.items:
        wanted[item.product_id] += item.quantity

    for product_id, quantity in wanted.items():
        product = products_by_id.get(product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product {product_id} not found",
            )
        if product.stock < quantity:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Insufficient stock for product {product_id}",
            )

    order = Order(user_id=current_user.id, total_amount=Decimal("0"))
    db.add(order)

    total = Decimal("0")
    for item in payload.items:
        product = products_by_id[item.product_id]
        product.stock -= item.quantity
        db.add(
            OrderItem(
                order=order,
                product_id=product.id,
                quantity=item.quantity,
                unit_price=product.price,
            )
        )
        total += product.price * item.quantity

    order.total_amount = total
    db.commit()
    # Stock changed, so cached product lists are now out of date.
    invalidate_products_cache(r)
    db.refresh(order)
    return order


@router.get("", response_model=list[OrderOut])
def list_orders(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[Order]:
    return (
        db.query(Order)
        .filter(Order.user_id == current_user.id)
        .order_by(Order.id.desc())
        .all()
    )
