"""Staged admin correction kernel, no live DB connection or network calls.
A future bot adapter must supply fresh Discord authorization and its exact odds helpers.
Schema migration is additive and must be tested on the isolated sandbox before production.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import math
import secrets
import sqlite3
from typing import Callable
from access import GuildContext, GuildPolicy, authorize_correction, Denied

RESULT_EMOJI={"win":"✅","loss":"❌","push":"➖","void":"↩️"}
EDIT_FIELDS={"result","risk_units","odds_text","bet_date","sport","market","player","line","platform","wager_category","display_label"}
LEDGER_FIELDS=("message_id","guild_id","channel_id","capper_user_id","result","risk_units","net_units","odds_text","bet_date","sport","market","player","line","platform","platform_type","sportsbook","wager_category","grade_reaction","grader_user_id","admin_override","graded_utc","odds_format","multiplier")
class Conflict(RuntimeError):pass

@dataclass(frozen=True)
class Rules:
    compute_net_units:Callable[[float,str,str],float]
    canonical_odds:Callable[[str],str]
    canonical_platform:Callable[[str],tuple[str,str]]
    canonical_sport:Callable[[str],str|None]

@dataclass(frozen=True)
class Preview:
    id:str
    guild_id:str
    message_id:str
    actor_id:str
    channel_id:str
    revision:str
    changes:tuple[tuple[str,object],...]
    reason:str
    before:tuple[tuple[str,object],...]
    after:tuple[tuple[str,object],...]
    warnings:tuple[str,...]


def setup_demo_schema(conn:sqlite3.Connection):
    # No automatic calls to production. Invoke only on a deliberately chosen sandbox.
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS dashboard_display_overrides(
      guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, display_label TEXT NOT NULL,
      PRIMARY KEY(guild_id,message_id));
    CREATE TABLE IF NOT EXISTS dashboard_correction_requests(
      request_id TEXT PRIMARY KEY,guild_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
      actor_user_id INTEGER NOT NULL,revision TEXT NOT NULL,after_json TEXT NOT NULL,
      created_utc TEXT NOT NULL);
    """)


def _read(conn,guild,mid):
    cols=", ".join(LEDGER_FIELDS)
    row=conn.execute(f"SELECT {cols} FROM bets WHERE guild_id=? AND message_id=?",(int(guild),int(mid))).fetchone()
    if row is None:raise Denied("Bet is not in this server")
    record=dict(zip(LEDGER_FIELDS,row))
    override=conn.execute("SELECT display_label FROM dashboard_display_overrides WHERE guild_id=? AND message_id=?",(int(guild),int(mid))).fetchone()
    record["display_label"]=override[0] if override else ""
    return record


def _revision(row):
    return hashlib.sha256(json.dumps(row,sort_keys=True,allow_nan=False,separators=(',',':')).encode()).hexdigest()


def _text(value,max_length=180):
    if not isinstance(value,str):raise ValueError("Expected text")
    value=value.strip()
    if not value or len(value)>max_length or any(ord(c)<32 for c in value):raise ValueError("Invalid text length or characters")
    return value


def changes_for(before,requested,rules:Rules,actor:str):
    if not requested or not set(requested)<=EDIT_FIELDS:raise ValueError("Unknown or empty correction")
    out={};warnings=[]
    for field,value in requested.items():
        if field=="result":
            if not isinstance(value,str) or value.lower() not in RESULT_EMOJI:raise ValueError("Unknown result")
            out[field]=value.lower()
        elif field=="risk_units":
            if isinstance(value,bool):raise ValueError("Invalid stake")
            try:stake=float(value)
            except (ValueError,TypeError):raise ValueError("Invalid stake")
            if not math.isfinite(stake) or not 0<stake<=10000:raise ValueError("Invalid stake")
            out[field]=stake
            if stake>10:warnings.append("Stake is greater than 10u; review carefully.")
        elif field=="odds_text":
            canonical=rules.canonical_odds(_text(value,50))
            if not canonical:raise ValueError("Invalid odds")
            out[field]=canonical
            if canonical.lower().endswith("x"):
                out["odds_format"]="multiplier";out["multiplier"]=float(canonical[:-1])
            elif canonical[0] in "+-":
                out["odds_format"]="american";out["multiplier"]=None
            else:out["odds_format"]="decimal";out["multiplier"]=None
        elif field=="bet_date":
            out[field]=date.fromisoformat(_text(value,10)).isoformat()
        elif field=="sport":
            val=rules.canonical_sport(_text(value,50))
            if not val:raise ValueError("Invalid sport")
            out[field]=val
        elif field=="wager_category":
            val=_text(value,50).upper()
            if val not in {"STRAIGHT","DFS","SPORTSBOOK_PARLAY"}:raise ValueError("Invalid wager category")
            out[field]=val
        elif field=="platform":
            name,kind=rules.canonical_platform(_text(value,80))
            if not name:raise ValueError("Unknown platform")
            out.update(platform=name,platform_type=kind,sportsbook=name)
        elif field=="display_label":
            # Display only. Do not rewrite the source Discord post/content.
            out[field]=_text(value,220)
        else:out[field]=_text(value,180)
    if "result" in out and out["result"]!=before["result"]:
        out["grade_reaction"]=RESULT_EMOJI[out["result"]];out["grader_user_id"]=int(actor);out["admin_override"]=1
        warnings.append("Ledger result will change; original Discord message/reactions are not silently edited.")
    if set(out)&{"risk_units","result","odds_text"}:
        net=rules.compute_net_units(float(out.get("risk_units",before["risk_units"])),str(out.get("odds_text",before["odds_text"])),str(out.get("result",before["result"])))
        if not math.isfinite(net):raise ValueError("Invalid calculated net")
        out["net_units"]=net
    out={key:value for key,value in out.items() if before.get(key)!=value}
    if not out:raise ValueError("No changed fields")
    return out,tuple(warnings)


def preview(conn,ctx:GuildContext,policy:GuildPolicy,session_user:str,guild_id:str,message_id:str,requested,reason,rules:Rules)->Preview:
    record=_read(conn,guild_id,message_id)
    authorize_correction(ctx,policy,session_user,guild_id,str(record["channel_id"]))
    reason=_text(reason,240)
    after,warnings=changes_for(record,requested,rules,session_user)
    # The server, not the browser, retains this immutable preview. Confirmation
    # accepts only its opaque ID; never accept a browser-supplied after snapshot.
    return Preview(secrets.token_urlsafe(24),guild_id,message_id,session_user,str(record["channel_id"]),_revision(record),tuple(sorted(requested.items())),reason,tuple((k,record[k]) for k in sorted(after)),tuple(sorted(after.items())),warnings)


def commit(conn,ctx:GuildContext,policy:GuildPolicy,session_user:str,plan:Preview,rules:Rules):
    if session_user!=plan.actor_id:raise Denied("Correction actor mismatch")
    authorize_correction(ctx,policy,session_user,plan.guild_id,plan.channel_id)
    conn.execute("BEGIN IMMEDIATE")
    try:
        done=conn.execute("SELECT guild_id,message_id,actor_user_id,revision,after_json FROM dashboard_correction_requests WHERE request_id=?",(plan.id,)).fetchone()
        if done:
            if (str(done[0]),str(done[1]),str(done[2]),done[3])!=(plan.guild_id,plan.message_id,session_user,plan.revision):raise Conflict("Correction ID conflict")
            conn.commit();return {"duplicate":True,"after":json.loads(done[4])}
        row=_read(conn,plan.guild_id,plan.message_id)
        if _revision(row)!=plan.revision or str(row["channel_id"])!=plan.channel_id:raise Conflict("Bet changed since preview; review again")
        after,_=changes_for(row,dict(plan.changes),rules,session_user)
        if tuple(sorted(after.items()))!=plan.after:raise Conflict("Correction preview changed")
        now=datetime.now(timezone.utc).isoformat()
        changes=dict(after)
        if "result" in changes:changes["graded_utc"]=now
        display=changes.pop("display_label",None)
        if changes:
            # Only closed-set normalized field names created above reach SQL.
            if not set(changes)<=set(LEDGER_FIELDS)-{"message_id","guild_id","channel_id","capper_user_id"}:raise Conflict("Unexpected edit fields")
            names=sorted(changes);sql=", ".join(k+"=?" for k in names)
            updated=conn.execute(f"UPDATE bets SET {sql} WHERE guild_id=? AND message_id=?",tuple(changes[k] for k in names)+(int(plan.guild_id),int(plan.message_id)))
            if updated.rowcount!=1:raise Conflict("Expected exactly one wager")
        if display is not None:
            conn.execute("INSERT INTO dashboard_display_overrides VALUES (?,?,?) ON CONFLICT(guild_id,message_id) DO UPDATE SET display_label=excluded.display_label",(int(plan.guild_id),int(plan.message_id),display))
            changes["display_label"]=display
        for field,value in sorted(changes.items()):
            conn.execute("INSERT INTO correction_audit(message_id,table_name,field_name,old_value,new_value,changed_by_user_id,changed_utc,note) VALUES(?,?,?,?,?,?,?,?)",
             (int(plan.message_id),"bets",field,str(row.get(field,"") if row.get(field) is not None else ""),str(value if value is not None else ""),int(session_user),now,"Dashboard correction: "+plan.reason))
        conn.execute("INSERT INTO dashboard_correction_requests VALUES(?,?,?,?,?,?,?)",(plan.id,int(plan.guild_id),int(plan.message_id),int(session_user),plan.revision,json.dumps(changes,sort_keys=True),now))
        conn.commit();return {"duplicate":False,"after":changes}
    except BaseException:
        conn.rollback();raise
