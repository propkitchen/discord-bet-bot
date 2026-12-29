"""Discord OAuth and current-membership API adapter, server-only.
Do not point a public app at live PK data without tenant/integration review.
"""
import asyncio
import re
from urllib.parse import urlencode, urlsplit
import httpx
from access import GuildContext,Member,Role,Channel,Overwrite,Denied,MANAGE_GUILD,ADMINISTRATOR,VIEW_CHANNEL,SEND_MESSAGES,READ_MESSAGE_HISTORY,ADD_REACTIONS

BASE="https://discord.com/api/v10"
SCOPES="identify guilds guilds.members.read"

def snowflake(value):
    s=str(value)
    if not s.isdigit() or not 1<=len(s)<=20:raise Denied("Invalid resource")
    return s

class DiscordProvider:
    def __init__(self,client_id,client_secret,redirect_uri,bot_token,*,http=None):
        self.client_id=snowflake(client_id);self.client_secret=client_secret;self.redirect_uri=redirect_uri;self._bot_token=bot_token
        if urlsplit(redirect_uri).scheme!="https" or not client_secret or not bot_token:raise ValueError("Missing secure Discord OAuth configuration")
        self.http=http if http is not None else httpx.AsyncClient(timeout=10,follow_redirects=False,headers={"User-Agent":"BetTracker OAuth pilot/1.0"})

    def authorization_url(self,state):
        return "https://discord.com/oauth2/authorize?"+urlencode({"client_id":self.client_id,"redirect_uri":self.redirect_uri,"response_type":"code","scope":SCOPES,"state":state})

    async def exchange(self,code):
        response=await self.http.post(BASE+"/oauth2/token",auth=(self.client_id,self.client_secret),data={"grant_type":"authorization_code","code":code,"redirect_uri":self.redirect_uri})
        if response.status_code!=200:raise Denied("Discord authorization could not be completed")
        payload=response.json()
        if not set(SCOPES.split())<=set(str(payload.get("scope","")).split()) or not payload.get("access_token"):raise Denied("Required Discord access was not authorized")
        return {"access_token":payload["access_token"],"expires_in":min(int(payload.get("expires_in",0)),8*3600)}

    async def _get(self,path,token,*,bot=False,params=None):
        response=await self.http.get(BASE+path,headers={"Authorization":("Bot " if bot else "Bearer ")+token},params=params)
        if response.status_code!=200:raise Denied("Discord permission or membership unavailable")
        return response.json()

    async def user(self,token):return await self._get("/users/@me",token)

    async def avatar_png(self,token,user_id):
        """Read a current, OAuth-verified user's avatar from Discord's fixed CDN only."""
        user=await self.user(token)
        uid=snowflake(user_id)
        if str(user.get("id"))!=uid:raise Denied("Discord identity mismatch")
        avatar=user.get("avatar")
        if not isinstance(avatar,str) or not re.fullmatch(r"(?:a_)?[0-9a-f]{32}",avatar):
            raise ValueError("No custom Discord avatar; upload a logo or skip")
        # Use the first static PNG rendition, no arbitrary URL, redirects or OAuth token.
        async with self.http.stream("GET",f"https://cdn.discordapp.com/avatars/{uid}/{avatar}.png",params={"size":256}) as response:
            if response.status_code!=200:raise Denied("Discord avatar unavailable")
            if response.headers.get("content-type","").split(";")[0] not in {"image/png","image/jpeg","image/webp"}:
                raise Denied("Discord avatar unavailable")
            data=bytearray()
            async for chunk in response.aiter_bytes():
                if len(data)+len(chunk)>512*1024:raise Denied("Discord avatar exceeds size limit")
                data.extend(chunk)
        return bytes(data)

    async def guilds(self,token):
        # Discord returns up to 200 guilds in a single page. Bounded pagination.
        out=[];after=None
        for _ in range(10):
            data=await self._get("/users/@me/guilds",token,params={"limit":200,**({"after":after} if after else {})})
            if not isinstance(data,list):raise Denied("Guild list unavailable")
            out.extend(data)
            if len(data)<200:return out
            after=max((str(g["id"]) for g in data),key=int)
        return out

    async def install_url(self, token, guild_id):
        guild=snowflake(guild_id)
        # Do not depend on bot membership for install eligibility; Discord validates
        # the actual installation itself. Require fresh OAuth membership + guild permissions.
        member=await self._get(f"/users/@me/guilds/{guild}/member",token)
        values=await self.guilds(token)
        candidate=next((g for g in values if str(g.get("id"))==guild),None)
        if not candidate or not (candidate.get("owner") or int(candidate.get("permissions","0"))&(MANAGE_GUILD|ADMINISTRATOR)):
            raise Denied("Manage Server required to invite BetTracker")
        # No Administrator, no Manage Roles, no Manage Channels. Optional cleanup
        # permissions are requested later only for owners who explicitly want them.
        permissions=VIEW_CHANNEL|SEND_MESSAGES|READ_MESSAGE_HISTORY|ADD_REACTIONS|(1<<14)|(1<<15)
        return "https://discord.com/oauth2/authorize?"+urlencode({"client_id":self.client_id,"scope":"bot applications.commands","permissions":str(permissions),"guild_id":guild,"disable_guild_select":"true"})
    @staticmethod
    def _role_list(values):
        return tuple(Role(snowflake(x["id"]),int(x["permissions"]),str(x.get("name","")),bool(x.get("mentionable",False))) for x in values)

    @staticmethod
    def _channel_list(values,guild):
        return tuple(Channel(snowflake(x["id"]),snowflake(x.get("guild_id",guild)),str(x.get("name","")),int(x["type"]),
                tuple(Overwrite(snowflake(o["id"]),int(o["type"]),int(o["allow"]),int(o["deny"])) for o in x.get("permission_overwrites",[]))) for x in values if str(x.get("guild_id",guild))==guild)

    async def context(self,token,guild_id,user_id):
        guild=snowflake(guild_id);user=snowflake(user_id)
        # Verify the current OAuth identity is still in this guild BEFORE reading bot metadata.
        member=await self._get(f"/users/@me/guilds/{guild}/member",token)
        if str(member.get("user",{}).get("id",user))!=user:raise Denied("Discord identity mismatch")
        info,roles,channels=await asyncio.gather(
            self._get(f"/guilds/{guild}",self._bot_token,bot=True),
            self._get(f"/guilds/{guild}/roles",self._bot_token,bot=True),
            self._get(f"/guilds/{guild}/channels",self._bot_token,bot=True))
        if str(info["id"])!=guild:raise Denied("Wrong guild returned")
        return GuildContext(guild,str(info["name"]),Member(guild,user,str(info["owner_id"]),frozenset(map(str,member.get("roles",[]))),True,bool(member.get("communication_disabled_until"))),self._role_list(roles),self._channel_list(channels,guild))

    async def bot_context(self,ctx):
        # Fetch bot user/member only after the caller has authorized server admin.
        user=await self._get("/users/@me",self._bot_token,bot=True)
        member=await self._get(f"/guilds/{ctx.guild_id}/members/{snowflake(user['id'])}",self._bot_token,bot=True)
        return GuildContext(ctx.guild_id,ctx.name,Member(ctx.guild_id,str(user["id"]),ctx.member.owner_id,frozenset(map(str,member.get("roles",[]))),True),ctx.roles,ctx.channels)

    async def search_members(self,guild_id,query):
        # Called only after Manage Server re-check; accurate search may require GUILD_MEMBERS intent.
        return await self._get(f"/guilds/{snowflake(guild_id)}/members/search",self._bot_token,bot=True,params={"query":query,"limit":25})

    async def member(self,guild_id,user_id):
        return await self._get(f"/guilds/{snowflake(guild_id)}/members/{snowflake(user_id)}",self._bot_token,bot=True)
