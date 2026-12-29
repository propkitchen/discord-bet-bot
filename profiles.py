"""Per-account, per-guild graphics profile. Never changes ledger identity or mappings."""

from dataclasses import dataclass
from contextlib import contextmanager
from base64 import b64decode, b64encode
import binascii
import hashlib
import io
import re
import sqlite3
import time
import unicodedata
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE = 512 * 1024
MAX_PROFILE_BODY = 720 * 1024

class ProfileConflict(ValueError):
    pass

class ProfileDenied(PermissionError):
    pass

def clean_name(value):
    if not isinstance(value, str):
        raise ValueError("Display name must be text")
    name = unicodedata.normalize("NFKC", value).strip()
    if not 1 <= len(name) <= 80 or any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("Display name must contain 1–80 visible characters")
    return name

def clean_handle(value):
    if not isinstance(value, str):
        raise ValueError("X username must be text")
    value = value.strip()
    if value and not re.fullmatch(r"@?[A-Za-z0-9_]{1,15}", value):
        raise ValueError("X username must contain at most 15 letters, digits or underscores")
    return "@" + value.lstrip("@") if value else ""

def normalized_png(raw):
    # Decode real image, restrict dimensions/size before load, discard metadata,
    # render one frame only, re-encode a safe same-origin PNG. No SVG/remote URLs.
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_IMAGE:
        raise ValueError("Choose a PNG, JPEG or WebP under 512 KB")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"PNG", "JPEG", "WEBP"} or getattr(probe, "is_animated", False) or probe.width * probe.height > 4_000_000:
                raise ValueError("Choose a static PNG, JPEG or WebP under 4 MP")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
            im.thumbnail((512, 512), Image.Resampling.LANCZOS)
            clean = Image.new("RGBA", im.size)
            clean.paste(im)
            out = io.BytesIO()
            clean.save(out, format="PNG", optimize=True)
            value = out.getvalue()
            if len(value)>MAX_IMAGE:
                raise ValueError("Image exceeds normalized size; choose a smaller logo")
            return value
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("Unsupported or corrupt image") from exc

def upload_png(encoded):
    if not isinstance(encoded,str) or len(encoded)>MAX_IMAGE*4//3+8:
        raise ValueError("Choose a logo under 512 KB")
    try:
        raw=b64decode(encoded,validate=True)
    except (ValueError,binascii.Error) as exc:
        raise ValueError("Invalid image") from exc
    return normalized_png(raw)

@dataclass(frozen=True)
class OwnerBrand:
    guild: str
    user: str
    png: bytes | None

    def __post_init__(self):
        if not self.guild.isdigit() or not self.user.isdigit():
            raise ValueError("Owner branding requires verified Discord guild and user IDs")
        if self.png is not None:
            object.__setattr__(self,"png",normalized_png(self.png))

    def matches(self,guild,user):
        return (str(guild),str(user))==(self.guild,self.user)

class ProfileStore:
    def __init__(self,path,brand=None):
        self.path=path
        self.brand=brand
        with self.connection() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS creator_profiles(
              guild_id TEXT NOT NULL,discord_id TEXT NOT NULL,
              display_name TEXT NOT NULL,x_handle TEXT NOT NULL,
              logo_source TEXT NOT NULL,logo_png BLOB,
              revision INTEGER NOT NULL,updated REAL NOT NULL,
              PRIMARY KEY(guild_id,discord_id));
            CREATE TABLE IF NOT EXISTS creator_profile_audit(
              guild_id TEXT NOT NULL,discord_id TEXT NOT NULL,
              revision INTEGER NOT NULL,source TEXT NOT NULL,created REAL NOT NULL,
              PRIMARY KEY(guild_id,discord_id,revision));
            """)

    @contextmanager
    def connection(self):
        c=sqlite3.connect(self.path,timeout=5)
        c.row_factory=sqlite3.Row
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def is_owner_brand(self,guild,user):
        return bool(self.brand and self.brand.matches(guild,user))

    def _default(self,guild,user,discord_name):
        if self.is_owner_brand(guild,user):
            return {"display_name":"PropKitchen","x_handle":"@PropKitchen",
                    "logo_source":"owner_brand" if self.brand.png else "none",
                    "revision":0,"owner_brand_available":bool(self.brand.png)}
        try:
            name=clean_name(discord_name)
        except ValueError:
            name="Discord creator"
        # Even if a Discord display name is spoofed, the PK default stays reserved.
        if name.casefold()=="propkitchen":
            name="Discord creator"
        return {"display_name":name,"x_handle":"","logo_source":"none","revision":0,
                "owner_brand_available":False}

    def get(self,guild,user,discord_name):
        default=self._default(guild,user,discord_name)
        with self.connection() as c:
            row=c.execute("SELECT display_name,x_handle,logo_source,revision FROM creator_profiles WHERE guild_id=? AND discord_id=?",(guild,user)).fetchone()
        if not row:return default
        values=dict(row)
        if values["logo_source"]=="owner_brand" and not self.is_owner_brand(guild,user):
            values["logo_source"]="none"
            values["display_name"]="Discord creator"
            values["x_handle"]=""
        if not self.is_owner_brand(guild,user):
            if values["display_name"].casefold()=="propkitchen":values["display_name"]="Discord creator"
            if values["x_handle"].casefold()=="@propkitchen":values["x_handle"]=""
        return {**values,"owner_brand_available":default["owner_brand_available"]}

    def save(self,guild,user,*,revision,display_name,x_handle,logo_source,logo_png=None):
        if type(revision) is not int or revision<0:raise ValueError("Invalid profile revision")
        name,handle=clean_name(display_name),clean_handle(x_handle)
        owner=self.is_owner_brand(guild,user)
        if not owner and (name.casefold()=="propkitchen" or handle.casefold()=="@propkitchen"):
            raise ProfileDenied("That owner branding is reserved")
        if logo_source not in {"none","upload","discord_avatar","owner_brand","keep"}:
            raise ValueError("Choose a supported logo source")
        if logo_source=="owner_brand" and (not owner or not self.brand.png):
            raise ProfileDenied("Owner branding is unavailable")
        if logo_source in {"upload","discord_avatar"}:
            logo_png=normalized_png(logo_png)
            if not owner and self.brand and self.brand.png and hashlib.sha256(logo_png).digest()==hashlib.sha256(self.brand.png).digest():
                raise ProfileDenied("That owner logo is reserved")
        elif logo_png is not None:
            raise ValueError("Unexpected image data")
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            row=c.execute("SELECT * FROM creator_profiles WHERE guild_id=? AND discord_id=?",(guild,user)).fetchone()
            old_revision=row["revision"] if row else 0
            if old_revision!=revision:raise ProfileConflict("Profile changed; reload and try again")
            if logo_source=="keep":
                logo_source=row["logo_source"] if row else ("owner_brand" if owner and self.brand.png else "none")
                logo_png=row["logo_png"] if row else None
                if logo_source=="owner_brand" and not owner:
                    logo_source,logo_png="none",None
                if logo_png and not owner and self.brand and self.brand.png and hashlib.sha256(logo_png).digest()==hashlib.sha256(self.brand.png).digest():
                    logo_source,logo_png="none",None
            new=old_revision+1
            c.execute("""INSERT INTO creator_profiles VALUES(?,?,?,?,?,?,?,?)
              ON CONFLICT(guild_id,discord_id) DO UPDATE SET display_name=excluded.display_name,x_handle=excluded.x_handle,
              logo_source=excluded.logo_source,logo_png=excluded.logo_png,revision=excluded.revision,updated=excluded.updated""",
              (guild,user,name,handle,logo_source,logo_png,new,time.time()))
            c.execute("INSERT INTO creator_profile_audit VALUES(?,?,?,?,?)",(guild,user,new,logo_source,time.time()))
        return self.get(guild,user,name)

    def logo(self,guild,user,discord_name):
        # The HTTP layer must recheck membership and allowed channels every time.
        with self.connection() as c:
            row=c.execute("SELECT logo_source,logo_png FROM creator_profiles WHERE guild_id=? AND discord_id=?",(guild,user)).fetchone()
        if not row:
            return self.brand.png if self.is_owner_brand(guild,user) else None
        if row["logo_source"]=="owner_brand":
            return self.brand.png if self.is_owner_brand(guild,user) else None
        if row["logo_source"] in {"upload","discord_avatar"}:
            blob=row["logo_png"]
            if blob and not self.is_owner_brand(guild,user) and self.brand and self.brand.png and hashlib.sha256(blob).digest()==hashlib.sha256(self.brand.png).digest():
                return None
            return blob
        return None
