"""Isolated staged API. Factory injection; no default production data/backend.
This deliberately lacks a production bridge and deploy command.
"""
import contextlib
import csv
import io
import json
import secrets
import sqlite3
import time
from typing import Callable
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import RedirectResponse,JSONResponse,Response,FileResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from access import *
from corrections import preview,commit,Conflict
from play_drafts import PublishConflict,authorize,authorize_roles
from starlette.concurrency import run_in_threadpool
from profiles import MAX_PROFILE_BODY, ProfileConflict, ProfileDenied, upload_png

COOKIE="__Host-bettracker_session"
STATE_COOKIE="__Host-bettracker_oauth"
def create_app(*,provider,sessions,policies,ledger_path,rules,origin,corrections_enabled=False,draft_store=None,draft_mappings=None,draft_sender=None,draft_registrar=None,config_store=None,profile_store=None):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    web=Path(__file__).parent/"web"
    app.mount("/pilot-assets",StaticFiles(directory=web),name="pilot-assets")
    @app.get("/")
    async def home_page():return FileResponse(web/"home.html")
    @app.get("/manager")
    async def manager_page():return FileResponse(web/"manager.html")
    @app.get("/server-setup")
    async def setup_page():return FileResponse(web/"server-setup.html")
    @app.get("/create-play")
    async def create_play_page():return FileResponse(web/"create-play.html")
    @app.get("/profile")
    async def profile_page():return FileResponse(web/"profile.html")
    previews={}
    setup_previews={}

    @app.middleware("http")
    async def private_headers(request,call_next):
        response=await call_next(request);response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff";response.headers["Referrer-Policy"]="no-referrer";response.headers["X-Frame-Options"]="DENY"
        response.headers["Content-Security-Policy"]="default-src 'self'; frame-ancestors 'none'; base-uri 'none'";return response

    def unauthorized():raise HTTPException(401,"Sign in with Discord")
    def session(request):
        s=sessions.get(request.cookies.get(COOKIE))
        if not s:unauthorized()
        return s
    async def body(request,s,max_bytes=16384):
        if request.headers.get("origin")!=origin or not secrets.compare_digest(request.headers.get("x-csrf-token",""),s["csrf"]):raise HTTPException(403,"Invalid request origin or session")
        raw=bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>max_bytes:raise HTTPException(413,"Request too large")
            raw.extend(chunk)
        try:
            d=json.loads(raw)
            if not isinstance(d,dict):raise ValueError()
            return d
        except Exception:raise HTTPException(400,"Invalid request")
    async def context(s,guild):
        try:return await provider.context(s["token"],guild,s["user_id"])
        except Denied:raise HTTPException(403,"Current server access unavailable")
    def policy(guild):
        p=(config_store.policy(guild) if config_store else None) or policies.get(guild)
        if p is None:raise HTTPException(403,"Server is not configured")
        return p
    def rows_for(ctx,p,s,guild):
        try:
            channels=permitted_channels(ctx,p,s["user_id"],guild)
            if not channels:return []
            marks=",".join("?" for _ in channels)
            with contextlib.closing(sqlite3.connect(ledger_path)) as c:
                c.row_factory=sqlite3.Row
                rows=c.execute(f"""SELECT CAST(message_id AS TEXT) AS pick_id,CAST(guild_id AS TEXT) AS guild_id,CAST(channel_id AS TEXT) AS channel_id,capper,player,market,line,sport,wager_category,platform,result,risk_units,net_units,bet_date,odds_text
                  FROM bets WHERE guild_id=? AND channel_id IN ({marks})""",(int(guild),*map(int,channels))).fetchall()
            return [dict(r) for r in rows]
        except Denied:raise HTTPException(403,"Server records not permitted")

    @app.get("/auth/start")
    async def auth_start():
        state=sessions.new_state();r=RedirectResponse(provider.authorization_url(state),303)
        r.set_cookie(STATE_COOKIE,state,max_age=600,httponly=True,samesite="lax",secure=True,path="/");return r

    @app.get("/auth/callback")
    async def auth_callback(request:Request,code:str="",state:str=""):
        if not code or not sessions.consume_state(state,request.cookies.get(STATE_COOKIE)):raise HTTPException(400,"Discord sign-in state invalid or expired")
        try:
            exchange=await provider.exchange(code);user=await provider.user(exchange["access_token"])
        except Denied:raise HTTPException(403,"Discord sign-in failed")
        sid,ttl=sessions.create(user,exchange["access_token"],exchange["expires_in"])
        r=RedirectResponse("/",303);r.set_cookie(COOKIE,sid,max_age=ttl,httponly=True,samesite="lax",secure=True,path="/")
        r.delete_cookie(STATE_COOKIE,path="/",secure=True,httponly=True,samesite="lax");return r

    @app.post("/auth/logout")
    async def auth_logout(request:Request):
        s=session(request);await body(request,s);sessions.remove(request.cookies.get(COOKIE))
        r=JSONResponse({"ok":True});r.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="lax");return r

    @app.get("/api/me")
    async def me(request:Request):
        s=session(request);return {"id":s["user_id"],"name":s["name"],"csrf":s["csrf"]}

    @app.get("/api/servers")
    async def servers(request:Request):
        s=session(request);result=[]
        try:gg=await provider.guilds(s["token"])
        except Denied:raise HTTPException(403,"Discord authorization unavailable")
        for g in gg:
            gid=str(g["id"])
            # Only expose basic named guild selection; no records or permissions from this list.
            owner=bool(g.get("owner"));bits=int(g.get("permissions","0"))
            result.append({"id":gid,"name":str(g["name"]),"configured":gid in policies or bool(config_store and config_store.policy(gid)),"may_setup":owner or bool(bits&(MANAGE_GUILD|ADMINISTRATOR))})
        return {"servers":result}

    async def profile_access(request,guild):
        s=session(request)
        ctx=await context(s,guild)
        p=policy(guild)
        try:
            if not permitted_channels(ctx,p,s["user_id"],guild):
                raise Denied("At least one currently accessible channel required")
        except Denied:
            raise HTTPException(403,"Current configured server access required")
        if profile_store is None:raise HTTPException(409,"Profile setup is not enabled")
        return s

    @app.get("/api/servers/{guild}/profile")
    async def creator_profile(guild:str,request:Request):
        s=await profile_access(request,guild)
        return profile_store.get(guild,s["user_id"],s["name"])

    @app.post("/api/servers/{guild}/profile")
    async def creator_profile_save(guild:str,request:Request):
        s=await profile_access(request,guild)
        data=await body(request,s,MAX_PROFILE_BODY)
        required={"revision","display_name","x_handle","logo_source"}
        if not required<=set(data) or set(data)-required-{"image_b64"}:
            raise HTTPException(400,"Invalid profile fields")
        source=data["logo_source"]
        png=None
        try:
            if source=="upload":
                png=await run_in_threadpool(upload_png,data.get("image_b64"))
            elif "image_b64" in data:
                raise ValueError("Unexpected image data")
            if source=="discord_avatar":
                png=await provider.avatar_png(s["token"],s["user_id"])
            # Recheck after network/image work before durable commit.
            s=await profile_access(request,guild)
            return await run_in_threadpool(profile_store.save,guild,s["user_id"],revision=data["revision"],
                display_name=data["display_name"],x_handle=data["x_handle"],logo_source=source,logo_png=png)
        except (Denied,ProfileDenied):
            raise HTTPException(403,"That branding or account is unavailable")
        except ProfileConflict as exc:
            raise HTTPException(409,str(exc))
        except (ValueError,TypeError) as exc:
            raise HTTPException(400,str(exc))

    @app.get("/api/servers/{guild}/profile/logo")
    async def creator_profile_logo(guild:str,request:Request):
        s=await profile_access(request,guild)
        png=profile_store.logo(guild,s["user_id"],s["name"])
        if not png:raise HTTPException(404,"No logo selected")
        return Response(png,media_type="image/png")

    @app.get("/api/servers/{guild}/records")
    async def records(guild:str,request:Request):
        s=session(request);ctx=await context(s,guild);return {"guild":ctx.name,"records":rows_for(ctx,policy(guild),s,guild),"can_manage":can_manage(ctx,s["user_id"],guild)}

    @app.get("/api/servers/{guild}/pending")
    async def pending(guild:str,request:Request):
        s=session(request);ctx=await context(s,guild);p=policy(guild)
        try:channels=permitted_channels(ctx,p,s["user_id"],guild)
        except Denied:raise HTTPException(403,"Server records not permitted")
        if not channels:return {"records":[]}
        with contextlib.closing(sqlite3.connect(ledger_path)) as c:
            c.row_factory=sqlite3.Row
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='pending' AND type='table'").fetchone():return {"records":[]}
            marks=",".join("?" for _ in channels)
            rows=c.execute(f"""SELECT CAST(message_id AS TEXT) AS pick_id,capper,market,player,sport,wager_category,platform,risk_units,bet_date,odds_text FROM pending WHERE guild_id=? AND channel_id IN ({marks})""",(int(guild),*map(int,channels))).fetchall()
            return {"records":[dict(r) for r in rows]}

    @app.get("/api/servers/{guild}/export")
    async def export(guild:str,request:Request):
        s=session(request);ctx=await manager(s,guild);rows=rows_for(ctx,policy(guild),s,guild)
        cols=["pick_id","capper","player","market","line","result","risk_units","net_units","bet_date","wager_category","platform"]
        f=io.StringIO();w=csv.writer(f);w.writerow(cols)
        for row in rows:
            # Avoid spreadsheet formula execution by untrusted Discord text.
            def safe(v):
                return "'"+v if isinstance(v,str) and v.startswith(("=","+","-","@","\t","\r")) else v
            w.writerow([safe(row.get(k,"")) for k in cols])
        return Response(f.getvalue(),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=bettracker-results.csv"})

    async def manager(s,guild):
        ctx=await context(s,guild)
        try:
            if not can_manage(ctx,s["user_id"],guild):raise Denied("Manager required")
        except Denied:raise HTTPException(403,"Manage Server permission required")
        return ctx

    @app.get("/api/servers/{guild}/manager")
    async def manager_records(guild:str,request:Request):
        s=session(request);ctx=await manager(s,guild)
        return {"guild":ctx.name,"records":rows_for(ctx,policy(guild),s,guild),"can_manage":True}

    @app.get("/api/servers/{guild}/invite")
    async def invite(guild:str,request:Request):
        s=session(request)
        try:return {"url":await provider.install_url(s["token"],guild)}
        except Denied:raise HTTPException(403,"Manage Server permission required to connect BetTracker")
    @app.get("/api/servers/{guild}/setup")
    async def setup(guild:str,request:Request):
        s=session(request);ctx=await manager(s,guild)
        try:bc=await provider.bot_context(ctx)
        except Denied:raise HTTPException(409,"Install BetTracker in this server first")
        bot_allowed={c.id for c in bc.channels if channel_permissions(bc,c)&REQUIRED_TRACKER==REQUIRED_TRACKER}
        channels=[{"id":c.id,"name":c.name} for c in ctx.channels if c.id in bot_allowed and channel_permissions(ctx,c)&VIEW_CHANNEL]
        return {"server":ctx.name,"channels":channels,"roles":[{"id":r.id,"name":r.name} for r in ctx.roles if r.id!=guild]}

    @app.get("/api/servers/{guild}/members")
    async def members(guild:str,q:str,request:Request):
        s=session(request);await manager(s,guild)
        if not 2<=len(q.strip())<=80:raise HTTPException(400,"Enter at least two characters")
        try:rows=await provider.search_members(guild,q.strip())
        except Denied:raise HTTPException(409,"Server member search unavailable; bot member access must be enabled")
        return {"members":[{"id":str(r["user"]["id"]),"name":str(r.get("nick") or r["user"].get("global_name") or r["user"].get("username",""))} for r in rows if not r["user"].get("bot")]}

    @app.post("/api/servers/{guild}/setup/preview")
    async def setup_preview(guild:str,request:Request):
        s=session(request);data=await body(request,s);ctx=await manager(s,guild); mappings=data.get("mappings")
        if not isinstance(mappings,list) or not 1<=len(mappings)<=100:raise HTTPException(400,"Select tracking channels and cappers")
        try:
            channels=[str(m["channel_id"]) for m in mappings];bc=await provider.bot_context(ctx);validate_mapping(ctx,bc,s["user_id"],guild,channels)
            confirmed=[]
            for m in mappings:
                member=await provider.member(guild,str(m["capper_id"]))
                if str(member["user"]["id"])!=str(m["capper_id"]) or member["user"].get("bot"):raise Denied("Choose a current human capper")
                notify=m.get("notification_role_ids",[])
                if not isinstance(notify,list) or len(notify)>10 or not set(map(str,notify))<={r.id for r in ctx.roles if r.id!=guild}:raise Denied("Choose current notification roles")
                confirmed.append({"channel_id":str(m["channel_id"]),"capper_id":str(m["capper_id"]),"capper_name":str(member.get("nick") or member["user"].get("global_name") or member["user"].get("username",""))[:80], "notification_role_ids":sorted(set(map(str,notify)))})
            roles=data.get("viewer_roles",[])
            if not isinstance(roles,list) or not set(map(str,roles))<={r.id for r in ctx.roles if r.id!=guild}:raise Denied("Choose current viewer roles")
            roles=sorted(set(map(str,roles)))
        except (Denied,KeyError,TypeError):raise HTTPException(403,"Invalid or inaccessible mapping")
        if len(set(channels))!=len(channels):raise HTTPException(400,"One dedicated mapping per channel")
        revision=(config_store.get(guild) or {}).get("revision",0) if config_store else 0
        pid=secrets.token_urlsafe(24);setup_previews[pid]=(s["user_id"],guild,time.time()+300,confirmed,roles,revision)
        return {"preview_id":pid,"mappings":confirmed,"viewer_roles":roles,"status":"preview_only","notice":"No channels, roles or tracking config have been changed."}

    @app.post("/api/servers/{guild}/setup/confirm")
    async def setup_confirm(guild:str,request:Request):
        s=session(request);data=await body(request,s);ctx=await manager(s,guild)
        if not config_store:raise HTTPException(409,"Server setup storage is not enabled")
        pid=str(data.get("preview_id",""));entry=setup_previews.get(pid)
        if not entry or entry[2]<time.time() or entry[:2]!=(s["user_id"],guild) or data.get("confirmed") is not True:raise HTTPException(409,"A fresh confirmed setup preview is required")
        if guild in policies and not config_store.get(guild):raise HTTPException(409,"Existing configured servers need a verified migration first")
        _,_,_,mappings,roles,rev=entry
        try:
            bc=await provider.bot_context(ctx)
            for m in mappings:
                member=await provider.member(guild,m["capper_id"])
                if str(member["user"]["id"])!=m["capper_id"] or member["user"].get("bot"):raise Denied("Capper membership changed")
            result=config_store.commit(ctx,bc,s["user_id"],guild,rev,mappings,roles,pid)
        except Denied:raise HTTPException(403,"Server permissions or mappings changed")
        except PublishConflict as e:raise HTTPException(409,str(e))
        return {**result,"status":"configured","notice":"Setup saved in this isolated pilot; live bot tracking is not connected."}

    @app.post("/api/servers/{guild}/corrections/preview")
    async def correction_preview(guild:str,request:Request):
        s=session(request);data=await body(request,s);ctx=await manager(s,guild)
        if not corrections_enabled:raise HTTPException(409,"Corrections not enabled on this isolated pilot")
        try:
            with contextlib.closing(sqlite3.connect(ledger_path)) as c:
                p=preview(c,ctx,policy(guild),s["user_id"],guild,str(data["pick_id"]),data["changes"],data["reason"],rules)
        except (ValueError,KeyError,TypeError):raise HTTPException(400,"Invalid correction")
        except Denied:raise HTTPException(403,"Correction denied")
        previews[p.id]=(time.time()+300,p)
        return {"preview_id":p.id,"before":dict(p.before),"after":dict(p.after),"warnings":p.warnings}

    @app.post("/api/servers/{guild}/corrections/confirm")
    async def correction_confirm(guild:str,request:Request):
        s=session(request);data=await body(request,s);ctx=await manager(s,guild)
        if not corrections_enabled:raise HTTPException(409,"Corrections not enabled on this isolated pilot")
        entry=previews.get(str(data.get("preview_id","")))
        if not entry or entry[0]<time.time() or entry[1].guild_id!=guild or entry[1].actor_id!=s["user_id"]:raise HTTPException(409,"Expired or invalid preview")
        try:
            with contextlib.closing(sqlite3.connect(ledger_path)) as c:
                result=commit(c,ctx,policy(guild),s["user_id"],entry[1],rules)
        except Denied:raise HTTPException(403,"Correction permission changed")
        except Conflict:raise HTTPException(409,"Bet changed; preview again")
        return result
    def current_mappings(guild):
        # Once a guild has a durable config, never fall through to stale static
        # mappings when an admin removes a former capper/channel.
        if config_store and config_store.get(guild):
            return config_store.mappings(guild)
        return {(g,c):m for (g,c),m in (draft_mappings or {}).items() if g==guild}

    def draft_mapping(guild,channel,user):
        maps=current_mappings(guild)
        m=maps.get((guild,channel))
        if not m or m.capper_id!=user:raise HTTPException(403,"Select your configured capper channel")
        return m
    async def posting_context(s,guild):
        ctx=await context(s,guild)
        try:bc=await provider.bot_context(ctx)
        except Denied:raise HTTPException(403,"Bot is not available for this server")
        return ctx,bc

    @app.get("/api/servers/{guild}/create-play/channels")
    async def create_channels(guild:str,request:Request):
        s=session(request);ctx,bc=await posting_context(s,guild);p=policy(guild);channels=[]
        maps=current_mappings(guild)
        for (g,c),mapping in maps.items():
            if g!=guild:continue
            try:name=authorize(ctx,bc,p,s["user_id"],mapping)
            except Denied:continue
            notify=[]
            for role_id in [rid for channel,rid in p.notification_roles if channel==c]:
                try:authorize_roles(ctx,bc,p,mapping,[role_id])
                except Denied:continue
                role=next((r for r in ctx.roles if r.id==role_id),None)
                if role:notify.append({"id":role.id,"name":role.name})
            channels.append({"id":c,"name":name,"capper":mapping.capper_name,"notification_roles":notify})
        return {"channels":channels,"publishing_enabled":all((draft_store,draft_sender,draft_registrar))}

    @app.post("/api/servers/{guild}/create-play/preview")
    async def create_preview(guild:str,request:Request):
        s=session(request);data=await body(request,s);ctx,bc=await posting_context(s,guild)
        if draft_store is None:raise HTTPException(409,"Create Play is not enabled")
        mapping=draft_mapping(guild,str(data.get("channel_id","")),s["user_id"])
        try:return draft_store.preview(ctx,bc,policy(guild),s["user_id"],mapping,data["play"],rules)
        except Denied:raise HTTPException(403,"Posting permission denied")
        except (KeyError,ValueError,TypeError):raise HTTPException(400,"Check wager type, selections, odds, units, date and platform")

    @app.post("/api/servers/{guild}/create-play/publish")
    async def create_publish(guild:str,request:Request):
        s=session(request);data=await body(request,s);ctx,bc=await posting_context(s,guild)
        if not all((draft_store,draft_sender,draft_registrar)):raise HTTPException(409,"Discord publishing is not enabled")
        if data.get("confirmed") is not True or set(data)!={"channel_id","preview_id","confirmed"}:raise HTTPException(400,"Explicit Publish confirmation required")
        mapping=draft_mapping(guild,str(data["channel_id"]),s["user_id"])
        try:return await run_in_threadpool(draft_store.publish,ctx,bc,policy(guild),s["user_id"],mapping,str(data["preview_id"]),draft_sender,draft_registrar)
        except Denied:raise HTTPException(403,"Posting permission changed")
        except PublishConflict as e:raise HTTPException(409,str(e))

    return app
