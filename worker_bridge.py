"""Isolated worker-side execution contract for the future signed remote bridge.

A trusted portal must emit only explicitly confirmed commands. Worker verifies
signature, expiry, fresh authoritative guild membership/mapping/permissions,
then records an idempotent receipt. No real Discord or production DB access
unless an operator supplies adapters. No background loop starts on import.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib,hmac,json,re,sqlite3,time
from play_drafts import Mapping,normalize,authorize,authorize_roles,allowed_mentions,PublishConflict
from access import Denied

def sign_command(command,key):
    raw=json.dumps(command,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
    return hmac.new(key,raw,hashlib.sha256).hexdigest()

class WorkerBridge:
    def __init__(self,path,secret):
        if not isinstance(secret,bytes) or len(secret)<32:raise ValueError("Use a separate 256-bit bridge key")
        self.path=path;self.secret=secret
        with self.db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS bridge_receipts(
            request_id TEXT PRIMARY KEY,digest TEXT NOT NULL,state TEXT NOT NULL,
            message_id TEXT,updated REAL NOT NULL)""")
    @contextmanager
    def db(self):
        c=sqlite3.connect(self.path,timeout=5);c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except BaseException:c.rollback();raise
        finally:c.close()
    def execute(self,command,signature,context_provider,rules,sender,registrar,preflight):
        # Never accept arbitrary user-supplied commands: service signature only.
        if not isinstance(signature,str) or not hmac.compare_digest(signature,sign_command(command,self.secret)):raise Denied("Untrusted bridge command")
        expected={"id","type","confirmed","issued","guild","channel","actor","play","content","nonce"}
        if set(command)!=expected or command["type"] not in {"publish_straight","publish_wager"} or command["confirmed"] is not True:raise Denied("Invalid confirmed command")
        if not isinstance(command["issued"],(int,float)) or not 0<=time.time()-command["issued"]<=300:raise Denied("Stale confirmed command")
        for k in ("guild","channel","actor"):
            if not isinstance(command[k],str) or not re.fullmatch(r"\d{1,20}",command[k]):raise Denied("Invalid scope")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}",command["id"]) or not re.fullmatch(r"[a-f0-9]{24}",command["nonce"]):raise Denied("Invalid command identifier")
        payload,content=normalize(command["play"],rules)
        if content!=command["content"]:raise Denied("Preview differs from normalized fields")
        # Context provider resolves live guild, member, capper mapping and bot ACL independently
        # from the portal; never accept permission data or capper names from command fields.
        ctx,botctx,policy,mapping=context_provider(command["guild"],command["channel"],command["actor"])
        if (mapping.guild_id,mapping.channel_id,mapping.capper_id)!=(command["guild"],command["channel"],command["actor"]):raise Denied("Worker mapping mismatch")
        authorize(ctx,botctx,policy,command["actor"],mapping)
        authorize_roles(ctx,botctx,policy,mapping,payload["notify_role_ids"])
        reqid=command["id"];digest=hashlib.sha256(json.dumps(command,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            r=c.execute("SELECT * FROM bridge_receipts WHERE request_id=?",(reqid,)).fetchone()
            if r and r["digest"]!=digest:raise PublishConflict("Request ID has different content")
            if r and r["state"]=="registered":return {"status":"registered","message_id":r["message_id"],"duplicate":True}
            if r and r["state"] in ("sending","registering","needs_review"):raise PublishConflict("Uncertain previous outcome; never resend")
            if r and r["state"]=="sent":
                mid=r["message_id"];send=False
                c.execute("UPDATE bridge_receipts SET state='registering',updated=? WHERE request_id=?",(time.time(),reqid))
            else:
                if preflight(mapping,payload,content):raise PublishConflict("Equivalent wager already exists in authoritative ledger")
                c.execute("INSERT INTO bridge_receipts VALUES(?,?,?,?,?)",(reqid,digest,"sending",None,time.time()));send=True
        if send:
            try:
                response=sender(channel_id=mapping.channel_id,content=content,nonce=command["nonce"],enforce_nonce=True,allowed_mentions=allowed_mentions(payload))
                mid=str(response["id"])
                if not re.fullmatch(r"\d{1,20}",mid) or str(response["channel_id"])!=mapping.channel_id or str(response["author_id"])!=botctx.member.user_id or response["content"]!=content:raise PublishConflict("Discord receipt does not match confirmed destination, bot or content")
            except Exception as exc:
                with self.db() as c:c.execute("UPDATE bridge_receipts SET state='needs_review',updated=? WHERE request_id=?",(time.time(),reqid))
                raise PublishConflict("Unconfirmed send; do not retry automatically") from exc
            with self.db() as c:c.execute("UPDATE bridge_receipts SET state='registering',message_id=?,updated=? WHERE request_id=?",(mid,time.time(),reqid))
        try:registrar(message_id=mid,guild_id=mapping.guild_id,channel_id=mapping.channel_id,capper_id=mapping.capper_id,capper_name=mapping.capper_name,bot_user_id=botctx.member.user_id,payload=payload,content=content,request_id=reqid)
        except Exception as exc:
            with self.db() as c:c.execute("UPDATE bridge_receipts SET state='sent',updated=? WHERE request_id=?",(time.time(),reqid))
            raise PublishConflict("Discord message exists. Retry registration only.") from exc
        with self.db() as c:c.execute("UPDATE bridge_receipts SET state='registered',updated=? WHERE request_id=?",(time.time(),reqid))
        return {"status":"registered","message_id":mid,"duplicate":False}
