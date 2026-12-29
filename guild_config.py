"""Durable tenant setup, independent of any live guild or database."""
from contextlib import contextmanager
import json,sqlite3,time,secrets
from access import GuildPolicy,Denied,validate_mapping
from play_drafts import Mapping,PublishConflict
class ConfigStore:
    def __init__(self,path):
        self.path=path
        with self.connect() as c:
            c.executescript("""CREATE TABLE IF NOT EXISTS tenant_config(
            guild TEXT PRIMARY KEY,revision INTEGER NOT NULL,mappings TEXT NOT NULL,
            roles TEXT NOT NULL,actor TEXT NOT NULL,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS tenant_setup_audit(
            id TEXT PRIMARY KEY,guild TEXT NOT NULL,actor TEXT NOT NULL,old_revision INTEGER NOT NULL,
            new_revision INTEGER NOT NULL,old_config TEXT NOT NULL,new_config TEXT NOT NULL,created REAL NOT NULL);""")
    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=5)
        c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except BaseException:c.rollback();raise
        finally:c.close()
    def get(self,guild):
        with self.connect() as c:r=c.execute("SELECT * FROM tenant_config WHERE guild=?",(guild,)).fetchone()
        if not r:return None
        return {"revision":r["revision"],"mappings":json.loads(r["mappings"]),"roles":json.loads(r["roles"])}
    def policy(self,guild):
        r=self.get(guild)
        if not r:return None
        m=r["mappings"]
        return GuildPolicy(guild,frozenset(r["roles"]),frozenset(x["channel_id"] for x in m),tuple((x["channel_id"],x["capper_id"]) for x in m),tuple((x["channel_id"],rid) for x in m for rid in x.get("notification_role_ids",[])))
    def mappings(self,guild):
        r=self.get(guild)
        return {(guild,x["channel_id"]):Mapping(guild,x["channel_id"],x["capper_id"],x["capper_name"]) for x in r["mappings"]} if r else {}
    def commit(self,ctx,bc,actor,guild,revision,mappings,roles,request_id):
        # Fresh guild contexts and fresh role/member checks must be supplied by HTTP route.
        validate_mapping(ctx,bc,actor,guild,[m["channel_id"] for m in mappings])
        if not set(roles)<={r.id for r in ctx.roles if r.id!=guild}:raise Denied("Viewer role unavailable")
        allowed_roles={r.id for r in ctx.roles if r.id!=guild}
        for m in mappings:
            notification=m.get("notification_role_ids",[])
            if not isinstance(notification,list) or len(notification)>10 or not set(notification)<=allowed_roles:raise Denied("Notification role unavailable")
        new_config={"mappings":mappings,"roles":roles}
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            audit=c.execute("SELECT * FROM tenant_setup_audit WHERE id=?",(request_id,)).fetchone()
            if audit:
                if audit["guild"]!=guild or audit["actor"]!=actor or json.loads(audit["new_config"])!=new_config:raise PublishConflict("Setup identifier conflict")
                return {"revision":audit["new_revision"],"duplicate":True}
            row=c.execute("SELECT * FROM tenant_config WHERE guild=?",(guild,)).fetchone()
            current=row["revision"] if row else 0
            if revision!=current:raise PublishConflict("Server setup was changed; preview again")
            old={"mappings":json.loads(row["mappings"]),"roles":json.loads(row["roles"])} if row else {"mappings":[],"roles":[]}
            new=current+1
            c.execute("INSERT INTO tenant_config VALUES(?,?,?,?,?,?) ON CONFLICT(guild) DO UPDATE SET revision=excluded.revision,mappings=excluded.mappings,roles=excluded.roles,actor=excluded.actor,updated=excluded.updated",(guild,new,json.dumps(mappings),json.dumps(roles),actor,time.time()))
            c.execute("INSERT INTO tenant_setup_audit VALUES(?,?,?,?,?,?,?,?)",(request_id,guild,actor,current,new,json.dumps(old),json.dumps(new_config),time.time()))
            return {"revision":new,"duplicate":False}
