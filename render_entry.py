"""Free, isolated staging host. The live bot database and production guild are never accessed.
Real sandbox sending remains disabled by default; explicit sandbox config required.
"""
from __future__ import annotations
import os,base64,hashlib,sqlite3,re,tempfile
from pathlib import Path
from fastapi import FastAPI,HTTPException
from fastapi.responses import HTMLResponse,JSONResponse
from app import create_app
from access import Denied
from discord_oauth import DiscordProvider
from sessions import SessionStore
from guild_config import ConfigStore
from profiles import ProfileStore,OwnerBrand,MAX_IMAGE
from play_drafts import DraftStore,SPORT_ICON
from corrections import Rules,setup_demo_schema
from platform_catalog import LOOKUP
from sandbox_sender import SandboxSender

def fallback():
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    @app.get("/health")
    async def health():return {"ok":True,"mode":"sandbox","discord_configured":False,"publishing_enabled":False}
    @app.get("/",response_class=HTMLResponse)
    async def index():
        return """<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1"><title>BetTracker OAuth Test</title><body style="font-family:system-ui;background:#101622;color:#f4f6ff;max-width:760px;margin:4rem auto;padding:24px"><h1>BetTracker OAuth Test</h1><p>Isolated test service is online. Discord authorization has not been configured yet.</p><p>No production records, no live Discord publishing. The private PropKitchen results dashboard is unchanged.</p></body></html>"""
    @app.get("/auth/start")
    async def not_ready():raise HTTPException(503,"Discord staging credentials are not configured")
    return app

def calc(risk,odds,result):
    if result in {"push","void"}:return 0.0
    if result=="loss":return -risk
    if str(odds).endswith("x"):return risk*(float(odds[:-1])-1)
    n=int(odds);return risk*(n/100 if n>0 else 100/abs(n))
def canonical_odds(s):
    s=s.strip().lower()
    if re.fullmatch(r"[+-]\d{3,5}",s) and abs(int(s))>=100:return s
    if re.fullmatch(r"\d+(?:\.\d{1,3})?x",s) and float(s[:-1])>1:return s
    return ""
def canonical_platform(s):return LOOKUP.get(s.strip().casefold(),("",""))
def canonical_sport(s):return s.strip().upper() if s.strip().upper() in SPORT_ICON else None

class ScopedDiscordProvider(DiscordProvider):
    def __init__(self,*args,allowed_guilds,**kwargs):
        super().__init__(*args,**kwargs);self.allowed=frozenset(allowed_guilds)
    def check(self,guild):
        if str(guild) not in self.allowed:raise Denied("Server is outside isolated pilot")
    async def user(self,token):
        u=await super().user(token)
        if not await self.guilds(token):raise Denied("Account is not a member of an allowed test server")
        return u
    async def guilds(self,token):return [g for g in await super().guilds(token) if str(g["id"]) in self.allowed]
    async def context(self,token,guild_id,user_id):self.check(guild_id);return await super().context(token,guild_id,user_id)
    async def bot_context(self,ctx):self.check(ctx.guild_id);return await super().bot_context(ctx)
    async def install_url(self,token,guild_id):self.check(guild_id);return await super().install_url(token,guild_id)
    async def member(self,guild_id,user_id):self.check(guild_id);return await super().member(guild_id,user_id)
    async def search_members(self,guild_id,query):self.check(guild_id);return await super().search_members(guild_id,query)

def pilot_root(configured=None):
    # Explicitly opt in only to a dedicated new staging directory. Refuse any
    # existing unmarked directory that might contain production databases.
    if not configured:return Path(tempfile.mkdtemp(prefix="bettracker-sandbox-"))
    root=Path(configured)
    if not root.is_absolute() or root.name!="bettracker-staging" or root.is_symlink():
        raise ValueError("Separate bettracker-staging directory required")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    marker=root/".bettracker-isolated-staging"
    if not marker.exists():
        if any(root.iterdir()):raise ValueError("Existing unmarked directory is not staging")
        marker.write_text("isolated staging only\n")
    if marker.is_symlink() or marker.read_text()!="isolated staging only\n":
        raise ValueError("Staging marker invalid")
    names={"sandbox.db","sessions.db","config.db","drafts.db","profiles.db"}
    for path in root.iterdir():
        if path.is_symlink() or (path.name!=marker.name and path.name not in names and not any(path.name==n+suffix for n in names for suffix in ("-wal","-shm","-journal"))):raise ValueError("Unexpected file in staging directory")
    return root

def build():
    required=["DISCORD_CLIENT_ID","DISCORD_CLIENT_SECRET","DISCORD_TEST_BOT_TOKEN","DISCORD_TEST_GUILDS","PILOT_SESSION_SECRET","RENDER_EXTERNAL_URL"]
    if any(not os.getenv(k) for k in required):return fallback()
    allowed=[x.strip() for x in os.environ["DISCORD_TEST_GUILDS"].split(",") if x.strip()]
    if not allowed or any(not re.fullmatch(r"\d{15,20}",x) for x in allowed) or len(allowed)>3:return fallback()
    origin=os.environ["RENDER_EXTERNAL_URL"].rstrip("/")
    if not origin.startswith("https://"):return fallback()
    key=base64.urlsafe_b64encode(hashlib.sha256(os.environ["PILOT_SESSION_SECRET"].encode()).digest())
    root=pilot_root(os.getenv("PILOT_DURABLE_ROOT"));ledger=root/"sandbox.db"
    with sqlite3.connect(ledger) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS bets(message_id INTEGER UNIQUE,guild_id INTEGER,channel_id INTEGER,capper_user_id INTEGER,result TEXT,risk_units REAL,net_units REAL,odds_text TEXT,bet_date TEXT,sport TEXT,market TEXT,player TEXT,line TEXT,platform TEXT,platform_type TEXT,sportsbook TEXT,wager_category TEXT,grade_reaction TEXT,grader_user_id INTEGER,admin_override INTEGER,graded_utc TEXT,odds_format TEXT,multiplier REAL,content TEXT,capper TEXT)""")
        con.execute("""CREATE TABLE IF NOT EXISTS pending(message_id INTEGER PRIMARY KEY,guild_id INTEGER,channel_id INTEGER,capper TEXT,capper_user_id INTEGER,author_user_id INTEGER,content TEXT,created_utc TEXT,bet_date TEXT,sport TEXT,risk_units REAL,odds_text TEXT,jump_url TEXT,league TEXT,event TEXT,player TEXT,team TEXT,opponent TEXT,bet_type TEXT,market TEXT,line TEXT,sportsbook TEXT,odds_format TEXT,multiplier REAL,wager_category TEXT,platform TEXT,platform_type TEXT,duplicate_key TEXT)""")
        con.execute("""CREATE TABLE IF NOT EXISTS correction_audit(message_id,table_name,field_name,old_value,new_value,changed_by_user_id,changed_utc,note)""")
        setup_demo_schema(con)
    provider=ScopedDiscordProvider(os.environ["DISCORD_CLIENT_ID"],os.environ["DISCORD_CLIENT_SECRET"],origin+"/auth/callback",os.environ["DISCORD_TEST_BOT_TOKEN"],allowed_guilds=allowed)
    sender=None;registrar=None
    if os.getenv("PILOT_ENABLE_SANDBOX_PUBLISH")=="1":
        channels=[c.strip() for c in os.environ.get("DISCORD_TEST_CHANNELS","").split(",") if c.strip()]
        if channels and all(re.fullmatch(r"\d{15,20}",c) for c in channels) and len(channels)<=3:
            transport=SandboxSender(os.environ["DISCORD_TEST_BOT_TOKEN"],allowed,channels);sender=transport.send;registrar=lambda **kw:transport.register(ledger,**kw)
    # In free staging this local store lasts only while the free instance lives.
    # A paid persistent mount or external durable store must precede a live rollout.
    owner_brand=None
    owner_id=os.getenv("PILOT_OWNER_DISCORD_USER_ID","")
    owner_guild=os.getenv("PILOT_OWNER_DISCORD_GUILD_ID","")
    logo_file=os.getenv("PILOT_OWNER_BRAND_LOGO_PATH","")
    if re.fullmatch(r"\d{15,20}",owner_id) and owner_guild in allowed and re.fullmatch(r"\d{15,20}",owner_guild):
        try:
            path=Path(logo_file) if logo_file else None
            png=path.read_bytes() if path and path.is_file() and path.stat().st_size<=MAX_IMAGE else None
            owner_brand=OwnerBrand(owner_guild,owner_id,png)
        except (OSError,ValueError):
            owner_brand=None
    profile_store=ProfileStore(root/"profiles.db",owner_brand)
    app=create_app(provider=provider,sessions=SessionStore(root/"sessions.db",key),policies={},ledger_path=ledger,rules=Rules(calc,canonical_odds,canonical_platform,canonical_sport),origin=origin,config_store=ConfigStore(root/"config.db"),draft_store=DraftStore(root/"drafts.db"),draft_sender=sender,draft_registrar=registrar,corrections_enabled=False,profile_store=profile_store)
    @app.get("/health")
    async def health():return JSONResponse({"ok":True,"mode":"sandbox","discord_configured":True,"publishing_enabled":bool(sender)})
    return app
app=build()
