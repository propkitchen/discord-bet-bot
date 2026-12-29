"""Temporary isolated integration runner for BetTracker. Never run against a production DB.
All IDs, destination, and credentials are supplied privately by the test host.
"""
from __future__ import annotations
import asyncio
import ast
import contextlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def require(name):
    value = os.environ.get(name, '').strip()
    if not value:
        raise RuntimeError(f'Missing required sandbox setting: {name}')
    return value


def rewrite(source):
    tree = ast.parse(source)
    overrides = {
        'TOKEN': 'os.environ["BETTRACKER_SANDBOX_TOKEN"]',
        'DB_PATH': 'str(TEST_DATABASE)',
        'AUTOPOST_ENABLED': 'False',
        'SUMMARY_CHANNEL_ID': 'TEST_CHANNEL',
        'ADMIN_USER_ID': 'TEST_USER',
        'SHARED_TRACKING_CHANNEL_IDS': 'set()',
        'TRACKED_CHANNELS': '{TEST_CHANNEL: Capper("Sandbox", TEST_USER)}',
        'INACTIVE_CAPPER_NAMES': 'frozenset()',
    }
    seen=set(); body=[]; removed=0
    for node in tree.body:
        target = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets)==1 else node.target if isinstance(node,ast.AnnAssign) else None
        if isinstance(target, ast.Name) and target.id in overrides:
            node.value=ast.parse(overrides[target.id], mode='eval').body
            seen.add(target.id)
        if isinstance(node,ast.Expr) and isinstance(node.value,ast.Call) and isinstance(node.value.func,ast.Attribute) and isinstance(node.value.func.value,ast.Name) and node.value.func.value.id=='bot' and node.value.func.attr=='run':
            removed+=1; continue
        body.append(node)
    if seen!=set(overrides) or removed!=1:
        raise RuntimeError('Unsupported bot revision; refusing to start.')
    tree.body=body
    return compile(ast.fix_missing_locations(tree), 'bot.py', 'exec')


def export_snapshot(db, scope):
    with contextlib.closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as conn:
        conn.row_factory=sqlite3.Row
        rows=conn.execute('''SELECT CAST(message_id AS TEXT) AS pick_id,capper,sport,bet_date,graded_utc,
          result,risk_units,net_units,player,bet_type,market,line,platform,sportsbook,event
          FROM bets WHERE guild_id=? AND channel_id=? AND capper_user_id=? ORDER BY bet_date,message_id''',scope).fetchall()
    picks=[]
    for row in rows:
        p=dict(row)
        if p['capper']!='Sandbox': raise RuntimeError('Unexpected capper; refused export.')
        p['pick']=' '.join(str(p.get(k) or '').strip() for k in ('player','bet_type','line','market')).strip() or str(p.get('event') or '').strip() or 'Pick '+p['pick_id']
        p['platform']=p['platform'] or p.pop('sportsbook') or 'Unknown'
        for k in ('player','bet_type','line','sportsbook','event'): p.pop(k,None)
        picks.append(p)
    return {'schema_version':1,'scope':'sandbox-v1','picks':picks,'totals':{
        'count':len(picks),'risk_units':sum(p['risk_units'] for p in picks if p['result']!='void'),
        'net_units':sum(p['net_units'] for p in picks),**{s:sum(p['result']==s for p in picks) for s in ('win','loss','push','void')}}}


def verify_identity(token, expected_name, expected_discriminator):
    req=Request('https://discord.com/api/v10/users/@me',headers={'Authorization':'Bot '+token,'User-Agent':'BetTrackerSandboxPilot/1.0'})
    with build_opener(NoRedirect).open(req,timeout=15) as response:
        user=json.load(response)
    if user.get('bot') is not True or user.get('username')!=expected_name or user.get('discriminator')!=expected_discriminator:
        raise RuntimeError('Token does not belong to the Sandbox bot; refusing to connect.')
    return int(user['id'])


def send_snapshot(site, token, data):
    raw=json.dumps(data,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    if len(raw)>2_000_000: raise RuntimeError('Snapshot is too large.')
    req=Request(site+'/api/sandbox-snapshot',data=raw,method='POST',headers={'Content-Type':'application/json','OAI-Sites-Authorization':'Bearer '+token})
    with build_opener(NoRedirect).open(req,timeout=15) as response:
        result=json.load(response)
    if result.get('ok') is not True or result.get('count')!=data['totals']['count']:
        raise RuntimeError('Receiver did not confirm correct row count.')


async def run():
    token=require('BETTRACKER_SANDBOX_TOKEN'); site=require('BETTRACKER_SITE_URL').rstrip('/')
    site_token=require('BETTRACKER_SITE_TOKEN'); expected_name=require('BETTRACKER_SANDBOX_NAME'); expected_tag=require('BETTRACKER_SANDBOX_DISCRIMINATOR')
    u=urlsplit(site)
    if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.chatgpt.site') or u.path or u.username or u.password or u.query or u.fragment:
        raise RuntimeError('Expected private ChatGPT Site origin.')
    guild,channel,actor=(int(require(k)) for k in ('BETTRACKER_TEST_GUILD','BETTRACKER_TEST_CHANNEL','BETTRACKER_TEST_USER'))
    ident=await asyncio.to_thread(verify_identity, token, expected_name, expected_tag)
    db=Path(__file__).resolve().parent/'sandbox-data'/'bets.db'; scope=(guild,channel,actor)
    ns={'__name__':'sandbox_bot_runtime','__file__':str(Path(__file__).resolve().parent/'bot.py'), 'TEST_DATABASE':db, 'TEST_CHANNEL':channel,'TEST_USER':actor}
    # Dataclass annotations need an importable module.
    import types
    module=types.ModuleType(ns['__name__']); module.__dict__.update(ns); sys.modules[ns['__name__']]=module
    exec(rewrite((Path(__file__).resolve().parent/'bot.py').read_text()),module.__dict__)
    bot=module.bot; ready=asyncio.Event()
    def allowed(gid,cid): return gid==guild and cid==channel and ready.is_set()
    def message_scope(m): return allowed(getattr(getattr(m,'guild',None),'id',None),getattr(m.channel,'id',None))
    old_message=bot.on_message; old_edit=bot.on_message_edit
    old_raw_edit=bot.on_raw_message_edit; old_add=bot.on_raw_reaction_add; old_remove=bot.on_raw_reaction_remove
    @bot.event
    async def on_ready():
        if not bot.user or bot.user.id!=ident or {g.id for g in bot.guilds}!={guild} or bot.get_channel(channel) is None:
            print('Sandbox identity/channel verification failed; disconnecting.',flush=True); await bot.close(); return
        ready.set(); print('Sandbox gateway connected and scoped.',flush=True)
    @bot.event
    async def on_disconnect(): ready.clear()
    @bot.event
    async def on_resumed():
        if bot.user and bot.user.id==ident and {g.id for g in bot.guilds}=={guild} and bot.get_channel(channel): ready.set()
    @bot.event
    async def on_message(message):
        if message_scope(message): await old_message(message)
    @bot.event
    async def on_message_edit(before, after):
        if message_scope(after): await old_edit(before,after)
    @bot.event
    async def on_raw_message_edit(payload):
        if allowed(payload.guild_id,payload.channel_id): await old_raw_edit(payload)
    @bot.event
    async def on_raw_reaction_add(payload):
        if allowed(payload.guild_id,payload.channel_id) and payload.user_id==actor: await old_add(payload)
    @bot.event
    async def on_raw_reaction_remove(payload):
        if allowed(payload.guild_id,payload.channel_id) and payload.user_id==actor: await old_remove(payload)
    @bot.check
    async def allow_test_commands(ctx):
        return bool(ctx.guild and allowed(ctx.guild.id,ctx.channel.id) and ctx.author.id==actor and ctx.command and ctx.command.name in {'capper','health','status','help','export'})
    async def publisher():
        last=None; last_at=0
        while not bot.is_closed():
            await ready.wait()
            try:
                data=await asyncio.to_thread(export_snapshot,db,scope)
                payload=json.dumps(data,sort_keys=True,allow_nan=False)
                now=asyncio.get_running_loop().time()
                if payload!=last or now-last_at>=60:
                    await asyncio.to_thread(send_snapshot,site,site_token,data)
                    print('Sandbox dashboard synced:',data['totals']['count'],'rows',flush=True);last=payload; last_at=now
            except Exception as exc:
                print('Sandbox sync error:',type(exc).__name__,flush=True)
            await asyncio.sleep(5)
    async with bot:
        await bot.login(token)
        if not bot.user or bot.user.id!=ident: raise RuntimeError('Sandbox identity changed.')
        task=asyncio.create_task(publisher())
        try: await bot.connect(reconnect=True)
        finally:
            ready.clear();task.cancel()
            with contextlib.suppress(asyncio.CancelledError): await task

if __name__=='__main__':
    try: asyncio.run(run())
    except Exception as exc:
        # Do not print tracebacks which could accidentally include secrets.
        print('Sandbox startup stopped:',type(exc).__name__,flush=True);sys.exit(1)
