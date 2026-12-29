"""Authoritative-worker pending registrar, tested against original Bot schema.

Must run on the worker that owns the ledger, after verifying the real bot's
returned message and the current mapping. This does not connect to a live bot.
Do not call this with browser supplied user IDs or content.
"""
from datetime import datetime,timezone
import sqlite3
from play_drafts import PublishConflict

def register_pending(conn,*,message_id,guild_id,channel_id,capper_id,capper_name,bot_user_id,payload,content,request_id,duplicate_key):
    ids=tuple(int(v) for v in (message_id,guild_id,channel_id,capper_id,bot_user_id))
    if min(ids)<=0 or max(ids)>2**63-1:raise ValueError("Invalid Discord identifiers")
    mid,gid,cid,uid,bid=ids
    # Discord snowflake itself fixes original send time (not retry time).
    created=datetime.fromtimestamp(((mid>>22)+1420070400000)/1000,timezone.utc).isoformat()
    cat=payload.get("wager_category","STRAIGHT")
    if cat not in {"STRAIGHT","DFS","SPORTSBOOK_PARLAY"}:raise ValueError("Invalid category")
    legs=payload.get("legs",[])
    market=" · ".join(l["text"] for l in legs) if legs else f"{payload['player']} {payload['direction']} {payload['line']} {payload['market']}"
    odds=payload["odds"];multiplier=float(odds[:-1]) if odds.endswith("x") else None
    bt="DFS Slip" if cat=="DFS" else "Parlay" if cat=="SPORTSBOOK_PARLAY" else "Player Prop" if payload.get("player") else "Game Bet"
    keys=("message_id","guild_id","channel_id","capper","capper_user_id","author_user_id","content","created_utc","bet_date","sport","risk_units","odds_text","jump_url","league","event","player","team","opponent","bet_type","market","line","sportsbook","odds_format","multiplier","wager_category","platform","platform_type","duplicate_key")
    vals=(mid,gid,cid,capper_name,uid,bid,content,created,payload["date"],payload["sport"],payload["units"],payload["odds"],f"https://discord.com/channels/{gid}/{cid}/{mid}",payload["sport"],"",payload["player"],"","",bt,market,payload["line"],payload["platform"],"multiplier" if multiplier else "american",multiplier,cat,payload["platform"],payload.get("platform_type","SPORTSBOOK"),duplicate_key)
    if not duplicate_key:raise ValueError("Authoritative duplicate key required")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS dashboard_post_receipts(
            request_id TEXT PRIMARY KEY,message_id INTEGER NOT NULL UNIQUE,
            guild_id INTEGER NOT NULL,channel_id INTEGER NOT NULL,capper_user_id INTEGER NOT NULL,created_utc TEXT NOT NULL)""")
        known=conn.execute("SELECT message_id,guild_id,channel_id,capper_user_id FROM dashboard_post_receipts WHERE request_id=?",(request_id,)).fetchone()
        if known:
            if tuple(known)!=(mid,gid,cid,uid):raise PublishConflict("Existing publication receipt mismatch")
            conn.commit();return {"duplicate":True}
        # Never replace a graded row or a pending row that belongs to anything else.
        for table in ("pending","bets"):
            found=conn.execute(f"SELECT guild_id,channel_id,capper_user_id,content FROM {table} WHERE message_id=?",(mid,)).fetchone()
            if found:
                if tuple(found)!=(gid,cid,uid,content):raise PublishConflict("Message ID already used")
                conn.execute("INSERT INTO dashboard_post_receipts VALUES(?,?,?,?,?,?)",(request_id,mid,gid,cid,uid,created))
                conn.commit();return {"duplicate":True}
        conn.execute("INSERT INTO pending ("+",".join(keys)+") VALUES ("+",".join("?" for _ in keys)+")",vals)
        conn.execute("INSERT INTO dashboard_post_receipts VALUES(?,?,?,?,?,?)",(request_id,mid,gid,cid,uid,created))
        conn.commit();return {"duplicate":False}
    except BaseException:
        conn.rollback();raise
