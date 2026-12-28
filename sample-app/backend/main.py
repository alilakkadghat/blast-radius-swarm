"""FastAPI backend serving /api/* endpoints and the built React SPA."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db

FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


class CartAddRequest(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1)


class OrderCreateRequest(BaseModel):
    customer_name: str = Field(min_length=1)
    shipping_address: str = Field(min_length=1)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db(reset=True)
    yield


app = FastAPI(title="Blast Radius Demo Storefront", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/products")
def get_products() -> dict[str, list[dict[str, Any]]]:
    return {"products": db.list_products()}


@app.get("/api/products/{product_id}")
def get_product_detail(product_id: int) -> dict[str, Any]:
    product = db.get_product(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


@app.post("/api/cart")
def add_cart_item(payload: CartAddRequest) -> dict[str, Any]:
    product = db.get_product(payload.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return db.add_to_cart(payload.product_id, payload.quantity)


@app.get("/api/checkout")
def get_checkout() -> dict[str, Any]:
    summary = db.get_checkout_summary()
    return {
        "items": summary["items"],
        "item_count": summary["item_count"],
        "subtotal": summary["subtotal"],
        "tax": summary["tax"],
        "total_price": summary["total_price"],
    }


@app.post("/api/orders")
def post_order(payload: OrderCreateRequest) -> dict[str, Any]:
    return db.create_order(
        customer_name=payload.customer_name.strip(),
        shipping_address=payload.shipping_address.strip(),
    )


@app.get("/api/orders")
def get_orders() -> dict[str, list[dict[str, Any]]]:
    return {"orders": db.list_orders()}


if (FRONTEND_DIST / "assets").exists():
    app.mount(
        "/assets",
        StaticFiles(directory=str(FRONTEND_DIST / "assets")),
        name="assets",
    )


@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail=f"API route /{full_path} not found")

    index_file = FRONTEND_DIST / "index.html"
    if not index_file.exists():
        raise HTTPException(
            status_code=503,
            detail="Frontend build missing. Run `npm run build` inside sample-app/frontend.",
        )

    candidate = FRONTEND_DIST / full_path
    if full_path and candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(index_file)
