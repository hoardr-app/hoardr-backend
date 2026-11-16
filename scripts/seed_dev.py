"""Dev seed: the media bucket, the demo account and the mock server's catalog
(hoardr/mock-server/src/data/catalogSeed.js), so the demo barcodes scan and search
works offline. Idempotent — safe to re-run.

    make seed     # demo@hoardr.app / password123
"""

import asyncio
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db import models  # noqa: F401
from app.db.session import SessionLocal, engine
from app.modules.catalog.models import CatalogSource
from app.modules.catalog.providers.base import ProviderResult
from app.modules.catalog.service import upsert_result
from app.modules.users.models import User

DEMO_EMAIL = "demo@hoardr.app"
DEMO_PASSWORD = "password123"

S = CatalogSource
# (external_id, source, name, barcode, estimated_value, metadata)
CATALOG: list[tuple[str, CatalogSource, str, str | None, float | None, dict[str, Any]]] = [
    (
        "cat_zelda_totk",
        S.igdb,
        "The Legend of Zelda: Tears of the Kingdom",
        "0045496590741",
        45,
        {"platform": "Nintendo Switch"},
    ),
    (
        "cat_lego_xwing",
        S.bricklink,
        "LEGO Star Wars X-Wing Starfighter",
        "5702017415498",
        85,
        {"pieceCount": 731, "setNumber": "75355"},
    ),
    (
        "cat_pkmn_obsidian_etb",
        S.tcg,
        "Pokémon TCG: Obsidian Flames Elite Trainer Box",
        "0820650850813",
        62.5,
        {"set": "Obsidian Flames", "productType": "Elite Trainer Box"},
    ),
    (
        "cat_funko_vader",
        S.upc,
        "Funko Pop! Star Wars: Darth Vader #01",
        "0045557340018",
        None,
        {"brand": "Funko"},
    ),
    (
        "cat_lego_falcon_ucs",
        S.bricklink,
        "LEGO Star Wars Millennium Falcon UCS",
        None,
        850,
        {"setNumber": "75192"},
    ),
    (
        "cat_lego_atat_ucs",
        S.bricklink,
        "LEGO Star Wars AT-AT UCS",
        None,
        900,
        {"setNumber": "75313"},
    ),
    (
        "cat_lego_slave1",
        S.bricklink,
        "LEGO Star Wars Slave I UCS",
        None,
        400,
        {"setNumber": "75060"},
    ),
    (
        "cat_lego_snowspeeder",
        S.bricklink,
        "LEGO Star Wars Snowspeeder UCS",
        None,
        250,
        {"setNumber": "75144"},
    ),
    (
        "cat_lego_cloud_city",
        S.bricklink,
        "LEGO Star Wars Cloud City",
        None,
        700,
        {"setNumber": "10123"},
    ),
    (
        "cat_lego_razor_crest",
        S.bricklink,
        "LEGO Star Wars The Razor Crest UCS",
        None,
        600,
        {"setNumber": "75331"},
    ),
    (
        "cat_lego_hogwarts",
        S.bricklink,
        "LEGO Harry Potter Hogwarts Castle",
        None,
        470,
        {"setNumber": "71043"},
    ),
    (
        "cat_pkmn_charizard_base",
        S.tcg,
        "Charizard — Base Set 4/102",
        None,
        350,
        {"set": "Base Set"},
    ),
    (
        "cat_pkmn_blastoise_base",
        S.tcg,
        "Blastoise — Base Set 2/102",
        None,
        220,
        {"set": "Base Set"},
    ),
    ("cat_pkmn_venusaur_base", S.tcg, "Venusaur — Base Set 15/102", None, 90, {"set": "Base Set"}),
    ("cat_pkmn_mewtwo_base", S.tcg, "Mewtwo — Base Set 10/102", None, 30, {"set": "Base Set"}),
    ("cat_pkmn_pikachu_base", S.tcg, "Pikachu — Base Set 58/102", None, 3, {"set": "Base Set"}),
    ("cat_pkmn_lugia_neo", S.tcg, "Lugia — Neo Genesis 9/111", None, 280, {"set": "Neo Genesis"}),
    (
        "cat_pkmn_surging_etb",
        S.tcg,
        "Pokémon TCG: Surging Sparks Elite Trainer Box",
        None,
        55,
        {"productType": "Elite Trainer Box"},
    ),
    ("cat_earthbound_snes", S.igdb, "EarthBound", None, 420, {"platform": "SNES"}),
    ("cat_chrono_trigger_snes", S.igdb, "Chrono Trigger", None, 250, {"platform": "SNES"}),
    ("cat_super_metroid_snes", S.igdb, "Super Metroid", None, 120, {"platform": "SNES"}),
    ("cat_ff6_snes", S.igdb, "Final Fantasy III (VI)", None, 150, {"platform": "SNES"}),
    (
        "cat_zelda_botw",
        S.igdb,
        "The Legend of Zelda: Breath of the Wild",
        None,
        35,
        {"platform": "Nintendo Switch"},
    ),
    ("cat_metroid_dread", S.igdb, "Metroid Dread", None, 40, {"platform": "Nintendo Switch"}),
    ("cat_hollow_knight", S.igdb, "Hollow Knight", None, 15, {"platform": "PC"}),
    (
        "cat_funko_mando",
        S.upc,
        "Funko Pop! Star Wars: The Mandalorian #326",
        None,
        15,
        {"brand": "Funko"},
    ),
    ("cat_funko_grogu", S.upc, "Funko Pop! Star Wars: Grogu #368", None, 12, {"brand": "Funko"}),
    (
        "cat_gameboy_color",
        S.manual,
        "Nintendo Game Boy Color (Atomic Purple)",
        None,
        90,
        {"category": "Retro tech"},
    ),
]


def ensure_bucket() -> None:
    s = get_settings()
    client = boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint_url,
        region_name=s.s3_region,
        aws_access_key_id=s.s3_access_key_id,
        aws_secret_access_key=s.s3_secret_access_key,
    )
    try:
        client.head_bucket(Bucket=s.s3_bucket)
    except ClientError:
        client.create_bucket(Bucket=s.s3_bucket)
        print(f"Created bucket {s.s3_bucket}")


async def seed() -> None:
    ensure_bucket()
    async with SessionLocal() as session:
        for external_id, source, name, barcode, value, metadata in CATALOG:
            await upsert_result(
                session,
                ProviderResult(
                    source=source,
                    external_id=external_id,
                    name=name,
                    estimated_value=None if value is None else Decimal(str(value)),
                    metadata=metadata,
                    barcodes=(barcode,) if barcode else (),
                ),
            )
        exists = await session.execute(select(User.id).where(func.lower(User.email) == DEMO_EMAIL))
        if exists.first() is None:
            session.add(
                User(
                    email=DEMO_EMAIL,
                    password_hash=hash_password(DEMO_PASSWORD),
                    display_name="Demo Collector",
                )
            )
        await session.commit()
    await engine.dispose()
    print(f"Seeded {len(CATALOG)} catalog entries; login {DEMO_EMAIL} / {DEMO_PASSWORD}")
    print("Scannable:", ", ".join(c[3] for c in CATALOG if c[3]))


if __name__ == "__main__":
    asyncio.run(seed())
