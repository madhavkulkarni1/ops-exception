"""Idempotent reference data seeds for the fixed B2B entity and SKU universe."""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config import settings
from app.shared.models import Distributor, Product, Vendor, new_id

VENDORS: tuple[tuple[str, str], ...] = (
    ("V001", "Madhav"),
    ("V002", "Kavya"),
    ("V003", "Aadit"),
    ("V004", "Karan"),
)

DISTRIBUTORS: tuple[tuple[str, str], ...] = (
    ("D001", "A"),
    ("D002", "B"),
    ("D003", "C"),
    ("D004", "D"),
)

PRODUCTS: tuple[tuple[str, str], ...] = (
    ("SKU-001", "Car"),
    ("SKU-002", "Truck"),
    ("SKU-003", "Bike"),
    ("SKU-004", "Aeroplane"),
    ("SKU-005", "Submarine"),
)

VENDOR_CODES = frozenset(code for code, _ in VENDORS)
DISTRIBUTOR_CODES = frozenset(code for code, _ in DISTRIBUTORS)
PRODUCT_SKUS = frozenset(sku for sku, _ in PRODUCTS)


async def seed_b2b_reference_data(
    session: AsyncSession, *, tenant_id: str | None = None
) -> dict[str, int]:
    """Create missing predefined records without modifying or deleting existing ones.

    Vendor and distributor tables are strictly separate. A legacy vendor that has
    no entity_code yet is only enriched with its code when its name matches a
    predefined vendor; no other existing row is changed.
    """
    tid = tenant_id or settings.default_tenant_id
    created = {"vendors": 0, "distributors": 0, "products": 0}

    for sku, name in PRODUCTS:
        existing = await session.scalar(select(Product).where(Product.sku == sku))
        if existing is None:
            session.add(Product(id=new_id("prd"), sku=sku, name=name, is_active=True))
            created["products"] += 1

    for code, name in VENDORS:
        existing = await session.scalar(
            select(Vendor).where(Vendor.tenant_id == tid, Vendor.entity_code == code)
        )
        if existing is not None:
            continue
        legacy = await session.scalar(
            select(Vendor).where(
                Vendor.tenant_id == tid,
                Vendor.name == name,
                Vendor.entity_code.is_(None),
            )
        )
        if legacy is not None:
            legacy.entity_code = code
            legacy.status = legacy.status or "active"
            continue
        session.add(
            Vendor(
                id=new_id("vnd"),
                tenant_id=tid,
                entity_code=code,
                name=name,
                status="active",
                verification_status="verified",
            )
        )
        created["vendors"] += 1

    for code, name in DISTRIBUTORS:
        existing = await session.scalar(
            select(Distributor).where(
                Distributor.tenant_id == tid, Distributor.entity_code == code
            )
        )
        if existing is not None:
            continue
        session.add(
            Distributor(
                id=new_id("dst"),
                tenant_id=tid,
                entity_code=code,
                name=name,
                status="active",
                verification_status="verified",
            )
        )
        created["distributors"] += 1

    # Portable single-row counter; PostgreSQL uses global_bill_number_seq instead.
    await session.execute(
        text(
            "INSERT INTO bill_number_counter (id, next_value) VALUES (1, :start) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {"start": settings.bill_number_sequence_start},
    )

    await session.commit()
    return created
