"""Tests that save a product use the developer's own database, so they remove exactly what they saved."""
import asyncio

from sqlalchemy import text


def forget_product(sku: str) -> None:
    """Delete the product a test saved, found by the random SKU that only this test used."""
    from app.db.session import async_session_factory, engine

    async def run() -> None:
        async with async_session_factory() as db:
            rows = (await db.execute(
                text("SELECT id, canonical_product_id FROM retailer_listings WHERE external_sku = :sku"), {"sku": sku}
            )).all()
            for listing, product in rows:
                for table in ("price_observations", "bank_offer_rules"):
                    await db.execute(text(f"DELETE FROM {table} WHERE listing_id = :id"), {"id": listing})
                await db.execute(text("DELETE FROM retailer_listings WHERE id = :id"), {"id": listing})
                await db.execute(text(
                    "DELETE FROM canonical_products p WHERE id = :id"
                    " AND NOT EXISTS (SELECT 1 FROM retailer_listings l WHERE l.canonical_product_id = p.id)"
                ), {"id": product})
            await db.commit()
        await engine.dispose()

    asyncio.run(run())
