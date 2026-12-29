"""Opt-in, read-only dashboard publisher. Never modifies BetTracker grading data."""
from __future__ import annotations
import contextlib
from functools import lru_cache
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from datetime import date, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

_MAX = 16_000_000
_lock = threading.Lock()
_started = False

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def valid_date(row):
    try: return date.fromisoformat(row['bet_date']).isoformat()
    except (ValueError, TypeError):
        # Follow the ledger's date fallback rather than silently dropping an old row.
        dt=datetime.fromisoformat((row['graded_utc'] or row['created_utc']).replace('Z','+00:00'))
        if dt.tzinfo is None: raise ValueError('Missing grading timezone')
        return dt.astimezone(ZoneInfo('America/New_York')).date().isoformat()

def label(value, limit=300):
    return str(value or '')[:limit]

def export_snapshot(db, guild_id, describe=None, category_sql="wager_category"):
    uri=Path(db).resolve().as_uri()+'?mode=ro'
    with contextlib.closing(sqlite3.connect(uri,uri=True,timeout=3)) as con:
        con.row_factory=sqlite3.Row
        # The production database may hold other guilds. Never export them or legacy unscoped rows.
        # Read both tables in one SQLite snapshot. A grade moves the same message ID
        # from pending to bets atomically; a graded row always wins a duplicate.
        con.execute("BEGIN")
        rows=con.execute(f"""SELECT CAST(message_id AS TEXT) AS pick_id,capper,sport,bet_date,graded_utc,
            result,risk_units,net_units,player,bet_type,market,line,platform,sportsbook,event,content,({category_sql}) AS normalized_category,odds_text,jump_url,created_utc
            FROM bets WHERE guild_id=?
            UNION ALL
            SELECT CAST(message_id AS TEXT),capper,sport,bet_date,'' AS graded_utc,
            'pending',risk_units,0.0,player,bet_type,market,line,platform,sportsbook,event,content,({category_sql}),odds_text,jump_url,created_utc
            FROM pending WHERE guild_id=? AND NOT EXISTS(SELECT 1 FROM bets WHERE bets.guild_id=pending.guild_id AND bets.message_id=pending.message_id)
            ORDER BY bet_date,pick_id""",(guild_id,guild_id)).fetchall()
        unknown=con.execute("SELECT count(*) FROM bets WHERE guild_id=0").fetchone()[0]
    if len(rows)>50000: raise ValueError('Ledger exceeds safe snapshot limit')
    picks=[]
    for row in rows:
        p=dict(row); result=p['result']
        if result not in {'win','loss','push','void','pending'} or not math.isfinite(p['risk_units']) or not math.isfinite(p['net_units']) or p['risk_units']<0:
            raise ValueError('Invalid graded record')
        pick=' '.join(str(p.get(k) or '').strip() for k in ('player','bet_type','line','market')).strip()
        recap_label=""
        if describe:
            try: recap_label=describe(p.get('content') or '',p.get('market') or '',max_len=180)
            except Exception: pass
        category=p.get('normalized_category') if p.get('normalized_category') in {'STRAIGHT','DFS','SPORTSBOOK_PARLAY'} else 'UNSPECIFIED'
        picks.append({'pick_id':p['pick_id'],'capper':label(p['capper'],80),
            'sport':label(p['sport'],80) or 'Unknown','bet_date':valid_date(p),'graded_utc':label(p['graded_utc'],80),
            'result':result,'risk_units':p['risk_units'],'net_units':p['net_units'],
            'pick':label(pick or p.get('event') or ('Pick '+p['pick_id']),500),
            'platform':label(p.get('platform') or p.get('sportsbook') or 'Unknown'),
            'market':label(p.get('market') or 'Unspecified'), 'recap_label':label(recap_label,220), 'wager_category':category, 'odds':label(p.get('odds_text'),50), 'source_url':label(p.get('jump_url'),200)})
    return {'schema_version':1,'scope':'pk-v1','picks':picks,'excluded_legacy_unscoped':unknown}

def publish(site,token,payload):
    req=Request(site+'/api/pk-snapshot',data=payload,method='POST',headers={'Content-Type':'application/json','OAI-Sites-Authorization':'Bearer '+token})
    with build_opener(NoRedirect).open(req,timeout=20) as response:
        value=json.load(response)
    if value.get('ok') is not True or value.get('count')!=len(json.loads(payload)['picks']):
        raise ValueError('Site did not confirm row count')
    return value

def _loop(db,guild,site,token,describe,category_sql):
    if describe is not None: describe=lru_cache(maxsize=10000)(describe)
    digest=None; sent=0.; delay=15
    while True:
        try:
            data=export_snapshot(db,guild,describe,category_sql)
            raw=json.dumps(data,separators=(',',':'),sort_keys=True,allow_nan=False).encode()
            if len(raw)>_MAX: raise ValueError('Snapshot exceeds safe size')
            new=hashlib.sha256(raw).digest()
            if new!=digest or time.monotonic()-sent>=120:
                result=publish(site,token,raw); digest=new;sent=time.monotonic()
                print('PK dashboard read-only sync:',result['count'],'total rows (including pending); legacy unscoped:',data['excluded_legacy_unscoped'],flush=True)
            delay=15
        except Exception as exc:
            # Fail open for the bot; this thread never modifies Discord or the ledger.
            code=getattr(exc,'code',None)
            print('PK dashboard sync error:',type(exc).__name__,code or '',flush=True)
            if code in (401,403): return
            delay=min(delay*2,120)
        time.sleep(delay)

def start_dashboard_publisher(db, describe=None, category_sql="wager_category"):
    global _started
    if os.environ.get('PK_DASHBOARD_ENABLED')!='1': return
    with _lock:
        if _started:return
        try:
            site=os.environ['PK_DASHBOARD_SITE_URL'].rstrip('/')
            token=os.environ['PK_DASHBOARD_SITE_TOKEN']
            guild=int(os.environ['PK_DASHBOARD_GUILD_ID'])
            u=urlsplit(site)
            if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.chatgpt.site') or u.username or u.password or u.path or u.query or u.fragment or not token or guild<=0:
                raise ValueError('Invalid publisher configuration')
            if Path(db).resolve()!=Path('/var/data/bets.db').resolve() or not Path(db).is_file():
                raise ValueError('Expected existing production database at the configured mount')
            threading.Thread(target=_loop,args=(db,guild,site,token,describe,category_sql),name='pk-dashboard-readonly',daemon=True).start()
            _started=True
        except Exception as exc:
            print('PK dashboard not started:',type(exc).__name__,flush=True)
