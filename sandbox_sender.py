"""Optional real sandbox sender. Never starts automatically and never writes prod.
Requires one or more explicit sandbox Discord channel IDs in configuration.
"""
import json, hashlib, re, sqlite3
import httpx
from pending_adapter import register_pending
from play_drafts import PublishConflict
BASE="https://discord.com/api/v10"
class SandboxSender:
    def __init__(self,token,allowed_guilds,allowed_channels,*,http=None):
        self.allowed_guilds=frozenset(allowed_guilds);self.channels=frozenset(allowed_channels)
        if not token or not self.channels:raise ValueError("Sandbox send allowlist required")
        self.http=http or httpx.Client(timeout=10,follow_redirects=False,headers={"Authorization":"Bot "+token,"User-Agent":"BetTracker sandbox pilot"})
        self.bot_id=None
    def bot(self):
        if not self.bot_id:
            r=self.http.get(BASE+"/users/@me")
            if r.status_code!=200:raise PublishConflict("Sandbox bot identity unavailable")
            j=r.json()
            if j.get("bot") is not True or not re.fullmatch(r"\d{15,20}",str(j.get("id",""))):raise PublishConflict("Expected sandbox bot account")
            self.bot_id=str(j["id"])
        return self.bot_id
    def send(self,*,channel_id,content,nonce,enforce_nonce,allowed_mentions):
        if channel_id not in self.channels:raise PublishConflict("Channel outside the explicit sandbox publishing allowlist")
        r=self.http.get(BASE+"/channels/"+channel_id)
        if r.status_code!=200 or str(r.json().get("guild_id","")) not in self.allowed_guilds:raise PublishConflict("Discord channel is outside the sandbox server")
        author=self.bot()
        if allowed_mentions.get("roles"):raise PublishConflict("Role pings are disabled in this real sandbox test")
        r=self.http.post(BASE+"/channels/"+channel_id+"/messages",json={"content":content,"nonce":nonce,"enforce_nonce":True,"allowed_mentions":{"parse":[],"replied_user":False}})
        if r.status_code!=200:raise PublishConflict("Discord sandbox send was not confirmed")
        j=r.json()
        if j.get("content")!=content or str(j.get("channel_id"))!=channel_id or str(j.get("author",{}).get("id"))!=author:raise PublishConflict("Unexpected Discord response; do not resend")
        return {"id":str(j["id"]),"channel_id":str(j["channel_id"])}
    def register(self,ledger,**kw):
        if kw["guild_id"] not in self.allowed_guilds or kw["channel_id"] not in self.channels:raise PublishConflict("Sandbox ledger scope invalid")
        # Sandbox only: stable duplicate key for confirmed structured content. Live integration
        # must use the bot's authoritative duplicate key and existing matching rules.
        key=hashlib.sha256((kw["guild_id"]+":"+kw["channel_id"]+":"+json.dumps(kw["payload"],sort_keys=True)).encode()).hexdigest()
        with sqlite3.connect(ledger) as conn:
            return register_pending(conn,**kw,bot_user_id=self.bot(),duplicate_key=key)
