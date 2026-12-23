"""Campaign locations: where each brand markets, as a point plus a km radius, shown on the live map.

Admins add, edit, pause and remove locations; every change is audited and kept (remove = archived, restore works).
The page polls GET /locations/live every 10 s, so all signed-in team members see the same map.
Map tiles come from the VibeMap tile server when the admin sets settings.map_tiles, otherwise the free OpenStreetMap tiles.
India only: points outside India's box are refused.
"""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Table, Column, Integer, String, Float, Boolean, DateTime, select, update, func
from . import db

BRANDS = ("dendo", "nxa", "lv")
KINDS = ("city", "area", "pin", "district", "state", "point")
OSM = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

locs = Table("campaign_locations", db.metadata,
    Column("id", Integer, primary_key=True), Column("brand", String(10), nullable=False, index=True),
    Column("name", String(120), nullable=False), Column("kind", String(10), nullable=False, default="area"),
    Column("lat", Float, nullable=False), Column("lng", Float, nullable=False),
    Column("radius_km", Float, nullable=False, default=5), Column("lang", String(30), nullable=False, default="English"),
    Column("active", Boolean, nullable=False, default=True), Column("archived", Boolean, nullable=False, default=False),
    Column("updated_at", DateTime, server_default=func.now()))


class LocIn(BaseModel):
    brand: str
    name: str
    lat: float
    lng: float
    radius_km: float = 5
    kind: str = "area"
    lang: str = "English"


class LocUpd(BaseModel):
    name: str | None = None
    lat: float | None = None
    lng: float | None = None
    radius_km: float | None = None
    lang: str | None = None
    active: bool | None = None
    archived: bool | None = None


def _check(lat, lng, r):
    if lat is not None and not 6 <= lat <= 37.5 or lng is not None and not 68 <= lng <= 97.5:
        raise HTTPException(422, "the point must be inside India")
    if r is not None and not 0.5 <= r <= 500:
        raise HTTPException(422, "radius must be between 0.5 and 500 km")


def row(r):
    return {k: r._mapping[k] for k in ("id", "brand", "name", "kind", "lat", "lng", "radius_km", "lang", "active", "archived")} | {
        "updated_at": str(r.updated_at or "")}


def active_for(eng, brand):
    """Live, not archived locations of one brand: the planner and writer use these names."""
    with eng.connect() as c:
        return [row(r) for r in c.execute(select(locs).where(locs.c.brand == brand, locs.c.active, ~locs.c.archived))]


def router(eng, audit, need):
    r = APIRouter()

    @r.get("/locations/live")
    def live(brand: str = "", archived: bool = False, u=Depends(need("read"))):
        q = select(locs).where(locs.c.archived == archived).order_by(locs.c.id)
        if brand:
            q = q.where(locs.c.brand == brand)
        with eng.connect() as c:
            rows = [row(x) for x in c.execute(q)]
            tiles = c.execute(select(db.settings.c.value).where(db.settings.c.key == "map_tiles")).scalar()
            stamp = c.execute(select(func.max(locs.c.updated_at))).scalar()
        vm = isinstance(tiles, str) and tiles.startswith("https://")
        return {"locations": rows, "stamp": str(stamp or ""), "tiles": tiles if vm else OSM,
                "tiles_from": "VibeMap" if vm else "OpenStreetMap"}

    @r.post("/locations")
    def add(b: LocIn, u=Depends(need("post.write"))):
        if b.brand not in BRANDS or b.kind not in KINDS or not b.name.strip():
            raise HTTPException(422, "brand, kind and name are needed")
        _check(b.lat, b.lng, b.radius_km)
        with eng.begin() as c:
            i = c.execute(locs.insert().values(brand=b.brand, name=b.name.strip()[:120], kind=b.kind, lat=b.lat, lng=b.lng,
                          radius_km=b.radius_km, lang=b.lang[:30], updated_at=datetime.utcnow())).inserted_primary_key[0]
            audit(c, u["id"], "location.add", target=str(i), detail={"brand": b.brand, "name": b.name, "km": b.radius_km})
            return row(c.execute(select(locs).where(locs.c.id == i)).first())

    @r.post("/locations/{lid}")
    def edit(lid: int, b: LocUpd, u=Depends(need("post.write"))):
        v = {k: x for k, x in b.model_dump().items() if x is not None}
        _check(v.get("lat"), v.get("lng"), v.get("radius_km"))
        if not v:
            raise HTTPException(422, "nothing to change")
        v["updated_at"] = datetime.utcnow()
        with eng.begin() as c:
            if not c.execute(update(locs).where(locs.c.id == lid).values(**v)).rowcount:
                raise HTTPException(404, "no such location")
            audit(c, u["id"], "location.edit", target=str(lid), detail={k: x for k, x in v.items() if k != "updated_at"})
            return row(c.execute(select(locs).where(locs.c.id == lid)).first())

    return r
