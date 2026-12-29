"""Isolated draft/preview/publish outbox. No Discord credentials or real sender.

A future trusted worker must supply the actual bot sender and a registrar using the
authoritative BetTracker insert_pending path. Never retry an ambiguous send.
"""
import contextlib
import hashlib
from datetime import date
import json
import math
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from access import Denied, channel_permissions, VIEW_CHANNEL, SEND_MESSAGES, READ_MESSAGE_HISTORY
from platform_catalog import dashboard_platform

class PublishConflict(RuntimeError): pass

@dataclass(frozen=True)
class Mapping:
    guild_id: str
    channel_id: str
    capper_id: str
    capper_name: str

SPORT_ICON={"NFL":"🏈","NBA":"🏀","MLB":"⚾","NHL":"🏒","NCAAF":"🏈","NCAAB":"🏀","TENNIS":"🎾","WNBA":"🏀","SOCCER":"⚽","MIXED":"🍽️","UFC":"🥊","GOLF":"⛳","OTHER":"🎯"}
def clean(v,limit, multiline=False):
    if not isinstance(v,str) or not v.strip() or len(v)>limit:raise ValueError("Invalid text")
    if any(ord(c)<32 and not (multiline and c in "\n\t") for c in v):raise ValueError("Invalid control character")
    # Mentions deliberately disabled, including literal user-supplied role mentions.
    if re.search(r"<[@#]|@everyone|@here",v,re.I):raise ValueError("Mentions not supported in this pilot")
    if not multiline and re.search(r"[*_`~\\\[\]<>]",v):raise ValueError("Invalid formatting in field")
    return v.strip()

def authorize(ctx,botctx,policy,actor,mapping):
    if ctx.guild_id!=mapping.guild_id or policy.guild_id!=mapping.guild_id or ctx.member.guild_id!=mapping.guild_id or ctx.member.user_id!=actor or not ctx.member.present or ctx.member.timed_out:raise Denied("Current member required")
    # Avoid impersonating another chef. Manager posting for another capper will need an
    # explicit separately audited workflow; only self-posting is enabled in this pilot.
    if actor!=mapping.capper_id or mapping.channel_id not in policy.mapped_channel_ids:raise Denied("Choose your configured capper channel")
    if policy.capper_channels and (mapping.channel_id,actor) not in policy.capper_channels:raise Denied("Current capper mapping required")
    required=VIEW_CHANNEL|SEND_MESSAGES
    c=next((c for c in ctx.channels if c.id==mapping.channel_id),None)
    if c is None or channel_permissions(ctx,c)&required!=required:raise Denied("Channel posting permission required")
    if not botctx.member.present or botctx.guild_id!=mapping.guild_id or botctx.member.guild_id!=mapping.guild_id:raise Denied("Bot must be installed")
    bc=next((c for c in botctx.channels if c.id==mapping.channel_id),None)
    if bc is None or channel_permissions(botctx,bc)&(required|READ_MESSAGE_HISTORY)!=(required|READ_MESSAGE_HISTORY):raise Denied("Bot channel permission required")
    return c.name

MENTION_EVERYONE=1<<17
def authorize_roles(ctx,botctx,policy,mapping,role_ids):
    if not role_ids:return
    allowed={rid for ch,rid in getattr(policy,"notification_roles",()) if ch==mapping.channel_id}
    current={r.id:r for r in ctx.roles if r.id!=mapping.guild_id}
    if not set(role_ids)<=allowed&current.keys():raise Denied("Notification role not configured for this channel")
    ch=next(c for c in ctx.channels if c.id==mapping.channel_id);bc=next(c for c in botctx.channels if c.id==mapping.channel_id)
    for rid in role_ids:
        # Non-mentionable roles require the Discord permission for both user and bot.
        if not getattr(current[rid],"mentionable",False) and (not channel_permissions(ctx,ch)&MENTION_EVERYONE or not channel_permissions(botctx,bc)&MENTION_EVERYONE):raise Denied("Notification role cannot be mentioned")
def allowed_mentions(payload):
    out={"parse":[],"replied_user":False}
    if payload.get("notify_role_ids"):out["roles"]=payload["notify_role_ids"]
    return out

def _leg(fields):
    if not isinstance(fields,dict):raise ValueError("Invalid wager leg")
    if "game" in fields:
        if set(fields)!={"game"}:raise ValueError("Invalid game selection")
        text=clean(fields["game"],150)
        return {"game":text,"text":text}
    if not set(fields)<={"player","direction","line","market"}:raise ValueError("Unknown leg fields")
    player=clean(fields["player"],100);market=clean(fields["market"],80)
    direction=clean(fields["direction"],8).upper()
    if direction not in {"OVER","UNDER","YES","NO"}:raise ValueError("Choose over/under or yes/no")
    line=""
    if direction in {"OVER","UNDER"}:
        line=clean(str(fields["line"]),16)
        if not re.fullmatch(r"\d{1,4}(?:\.\d{1,3})?",line) or not 0<=float(line)<10000:raise ValueError("Invalid numeric line")
    elif fields.get("line") not in (None,""):raise ValueError("Yes/no selections do not have a line")
    text=f"{player} {direction} "+(line+" " if line else "")+market
    return {"player":player,"direction":direction,"line":line,"market":market,"text":text}
def normalize(data,rules):
    allowed={"sport","player","direction","line","market","odds","units","platform","date","writeup","number","wager_category","legs","slip_style","notify_role_ids"}
    if not isinstance(data,dict) or not set(data)<=allowed:raise ValueError("Unknown draft fields")
    sport=rules.canonical_sport(clean(data["sport"],30))
    if not sport or sport not in SPORT_ICON:raise ValueError("Choose a supported league")
    category=data.get("wager_category","STRAIGHT")
    if category not in {"STRAIGHT","DFS","SPORTSBOOK_PARLAY"}:raise ValueError("Unknown wager type")
    if "legs" in data:
        if any(k in data for k in ("player","direction","line","market")):raise ValueError("Use only one selection representation")
        raw=data["legs"]
        if not isinstance(raw,list) or len(raw)<1 or len(raw)>12:raise ValueError("Invalid number of legs")
    else:raw=[{k:data[k] for k in ("player","direction","line","market")}]
    if (category=="STRAIGHT" and len(raw)!=1) or (category!="STRAIGHT" and not 2<=len(raw)<=12):raise ValueError("Incorrect number of selections")
    legs=[_leg(l) for l in raw]
    if category=="DFS" and any("game" in l for l in legs):raise ValueError("DFS player selections only")
    if len({l["text"].casefold() for l in legs})!=len(legs):raise ValueError("Duplicate leg")
    price=clean(data["odds"],20)
    odds=rules.canonical_odds(price)
    if not odds:raise ValueError("Enter supported odds")
    american=bool(re.fullmatch(r"[+-]\d{3,5}",odds)) and abs(int(odds))>=100
    multiplier=bool(re.fullmatch(r"\d+(?:\.\d{1,3})?x",odds)) and float(odds[:-1])>1
    if not (american or multiplier) or (category=="DFS" and not multiplier):raise ValueError("Enter American odds or payout multiplier")
    if isinstance(data["units"],bool):raise ValueError("Invalid units")
    units=float(data["units"])
    if not math.isfinite(units) or not 0<units<=100 or round(units,3)!=units:raise ValueError("Invalid units")
    platform,kind=dashboard_platform(clean(data["platform"],55),rules)
    if not platform or kind.upper() not in {"SPORTSBOOK","DFS_APP","SOCIAL","PREDICTION","OFFSHORE"} or ((category=="DFS")!=(kind.upper()=="DFS_APP")):raise ValueError("Choose a compatible platform")
    bet_date=date.fromisoformat(clean(data["date"],10))
    raw_number=data.get("number",1)
    if isinstance(raw_number,bool) or not re.fullmatch(r"\d{1,2}",str(raw_number)) or not 1<=int(raw_number)<=99:raise ValueError("Invalid prop number")
    number=int(raw_number)
    style=data.get("slip_style","")
    if style not in {"","Power Play","Flex Play","Other"} or style and category!="DFS":raise ValueError("Invalid slip style")
    writeup=clean(data["writeup"],1000,True) if data.get("writeup") else ""
    roles=data.get("notify_role_ids",[])
    if not isinstance(roles,list) or len(roles)>10 or any(not isinstance(r,str) or not re.fullmatch(r"\d{1,20}",r) for r in roles) or len(set(roles))!=len(roles):raise ValueError("Invalid notification role IDs")
    # This field is never usable for posting unless current mapped role permissions happen
    # to authorize it. Verify again on the worker. Never allow @everyone or @here.
    result=dict(sport=sport,odds=odds,units=units,platform=platform,platform_type=kind.upper(),date=bet_date.isoformat(),writeup=writeup,number=number,wager_category=category,legs=legs,slip_style=style,notify_role_ids=roles)
    if category=="STRAIGHT" and "player" in legs[0]:result.update({k:legs[0][k] for k in ("player","direction","line","market")})
    else:result.update(player="",direction="",line="",market=" · ".join(l["text"] for l in legs))
    if category=="STRAIGHT":header=f"{sport} Prop #{number} {SPORT_ICON.get(sport,'')}";line_text=f"**{legs[0]['text']}**"
    elif category=="DFS":header=f"{platform} {sport} {style or 'Slip'} {odds}";line_text="\n".join("🍽️ "+l["text"] for l in legs)
    else:header=f"{sport} Parlay #{number} {SPORT_ICON.get(sport,'')}";line_text="\n".join("🍽️ "+l["text"] for l in legs)
    content=f"**{header} ({bet_date.month}/{bet_date.day})**\n\n{line_text}\n\n***{units:g}u*** | {odds} {platform}"
    if writeup:content+="\n\n"+writeup
    if roles:content+="\n\n"+" ".join(f"<@&{r}>" for r in roles)
    if len(content)>1900:raise ValueError("Preview too long")
    return result,content

def wager_fingerprint(payload):
    # Price, stake, date, product and selection identity define the wager;
    # notification roles, writeup, post number and target channel do not.
    value={k:payload.get(k) for k in ("sport","date","platform","wager_category","odds","units")}
    value["legs"]=sorted(l["text"].casefold().strip() for l in payload.get("legs",[]))
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()

class DraftStore:
    def __init__(self,path):
        self.path=path
        with self.connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS draft_outbox (
                id TEXT PRIMARY KEY,nonce TEXT UNIQUE NOT NULL,guild TEXT NOT NULL,
                channel TEXT NOT NULL,actor TEXT NOT NULL,capper TEXT NOT NULL,
                payload TEXT NOT NULL,content TEXT NOT NULL,state TEXT NOT NULL,
                expires REAL NOT NULL,message_id TEXT UNIQUE,updated REAL NOT NULL,wager_key TEXT)""")
            if "wager_key" not in {r[1] for r in c.execute("PRAGMA table_info(draft_outbox)").fetchall()}:c.execute("ALTER TABLE draft_outbox ADD COLUMN wager_key TEXT")
            for row in c.execute("SELECT id,payload FROM draft_outbox WHERE wager_key IS NULL").fetchall():
                try:c.execute("UPDATE draft_outbox SET wager_key=? WHERE id=?",(wager_fingerprint(json.loads(row["payload"])),row["id"]))
                except (TypeError,ValueError,KeyError):pass
    @contextlib.contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=5)
        c.row_factory=sqlite3.Row
        try:
            yield c;c.commit()
        except BaseException:
            c.rollback();raise
        finally:c.close()
    def preview(self,ctx,botctx,policy,actor,mapping,data,rules):
        name=authorize(ctx,botctx,policy,actor,mapping);payload,content=normalize(data,rules)
        authorize_roles(ctx,botctx,policy,mapping,payload["notify_role_ids"])
        pid=secrets.token_urlsafe(24);nonce=secrets.token_hex(12);now=time.time()
        with self.connect() as c:
            c.execute("INSERT INTO draft_outbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",(pid,nonce,mapping.guild_id,mapping.channel_id,actor,mapping.capper_name,json.dumps(payload),content,"draft",now+900,None,now,wager_fingerprint(payload)))
        return {"preview_id":pid,"channel":name,"capper":mapping.capper_name,"content":content,"status":"draft","warnings":["No Discord message or ledger entry has been created.","Notification roles selected explicitly." if payload["notify_role_ids"] else "Role pings are off."]}
    def publish(self,ctx,botctx,policy,actor,mapping,pid,sender,registrar):
        # Sender and registrar are server-side injected adapters, never client-provided.
        authorize(ctx,botctx,policy,actor,mapping)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            r=c.execute("SELECT * FROM draft_outbox WHERE id=?",(pid,)).fetchone()
            if not r or (r["guild"],r["channel"],r["actor"],r["capper"])!=(mapping.guild_id,mapping.channel_id,actor,mapping.capper_name):raise Denied("Draft not owned by this posting account")
            authorize_roles(ctx,botctx,policy,mapping,json.loads(r["payload"]).get("notify_role_ids",[]))
            if r["state"]=="registered":return {"status":"registered","message_id":r["message_id"],"duplicate":True}
            if r["state"] in ("sending","registering","needs_review"):raise PublishConflict("Previous send outcome needs review; do not resend")
            if r["state"]=="draft":
                if r["expires"]<time.time():raise PublishConflict("Preview expired")
                other=c.execute("SELECT id FROM draft_outbox WHERE id!=? AND guild=? AND actor=? AND wager_key=? AND state IN ('sending','registering','sent','registered','needs_review') LIMIT 1",(pid,r["guild"],r["actor"],r["wager_key"])).fetchone()
                if other:raise PublishConflict("An identical play has already been posted or is awaiting review")
                c.execute("UPDATE draft_outbox SET state='sending',updated=? WHERE id=?",(time.time(),pid))
                send=True
            elif r["state"]=="sent":
                c.execute("UPDATE draft_outbox SET state='registering',updated=? WHERE id=?",(time.time(),pid))
                send=False
            else:raise PublishConflict("Invalid outbox state")
            r=dict(r)
        if send:
            try:
                result=sender(channel_id=r["channel"],content=r["content"],nonce=r["nonce"],enforce_nonce=True,allowed_mentions=allowed_mentions(json.loads(r["payload"])))
                mid=str(result["id"])
                if not re.fullmatch(r"\d{1,22}",mid) or result["channel_id"]!=r["channel"]:raise PublishConflict("Unverified Discord message response")
            except Exception as exc:
                with self.connect() as c:c.execute("UPDATE draft_outbox SET state='needs_review',updated=? WHERE id=?",(time.time(),pid))
                raise PublishConflict("Discord send not confirmed. Review before retrying.") from exc
            with self.connect() as c:c.execute("UPDATE draft_outbox SET state='registering',message_id=?,updated=? WHERE id=?",(mid,time.time(),pid))
        else:mid=r["message_id"]
        try:
            # Registrar must idempotently insert a PENDING row by real message ID, with
            # explicit capper attribution and the same normalized fields. No grading.
            registrar(message_id=mid,guild_id=r["guild"],channel_id=r["channel"],capper_id=r["actor"],capper_name=r["capper"],payload=json.loads(r["payload"]),content=r["content"],request_id=pid)
        except Exception as exc:
            with self.connect() as c:c.execute("UPDATE draft_outbox SET state='sent',updated=? WHERE id=?",(time.time(),pid))
            raise PublishConflict("Discord message exists; only registration may be retried.") from exc
        with self.connect() as c:c.execute("UPDATE draft_outbox SET state='registered',updated=? WHERE id=?",(time.time(),pid))
        return {"status":"registered","message_id":mid,"duplicate":False}
