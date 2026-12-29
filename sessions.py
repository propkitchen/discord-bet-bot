"""Server-side sessions, encrypted OAuth access material, one-use OAuth state.
Separate from the authoritative betting database. No API tokens in browser storage.
"""
import hashlib
import secrets
import sqlite3
import time
from cryptography.fernet import Fernet,InvalidToken

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

class SessionStore:
    def __init__(self,db_path,key):
        self.db_path=db_path;self.box=Fernet(key)
        with sqlite3.connect(db_path) as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS oauth_states (state_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS login_sessions (sid_hash TEXT PRIMARY KEY,discord_id TEXT NOT NULL,display_name TEXT NOT NULL,token_encrypted BLOB NOT NULL,csrf TEXT NOT NULL, expires INTEGER NOT NULL);
            """)
    def new_state(self):
        value=secrets.token_urlsafe(32)
        with sqlite3.connect(self.db_path) as c:
            c.execute("DELETE FROM oauth_states WHERE expires<=?",(int(time.time()),))
            c.execute("INSERT INTO oauth_states VALUES (?,?)",(digest(value),int(time.time())+600))
        return value
    def consume_state(self,state,cookie):
        if not state or not cookie or not secrets.compare_digest(state,cookie):return False
        with sqlite3.connect(self.db_path) as c:
            result=c.execute("DELETE FROM oauth_states WHERE state_hash=? AND expires>?",(digest(state),int(time.time())))
            return result.rowcount==1
    def create(self,user,token,expires_in):
        ttl=min(max(int(expires_in)-60,1),8*3600)
        sid=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
        with sqlite3.connect(self.db_path) as c:
            c.execute("DELETE FROM login_sessions WHERE expires<=?",(int(time.time()),))
            c.execute("INSERT INTO login_sessions VALUES(?,?,?,?,?,?)",(digest(sid),str(user["id"]),str(user.get("global_name") or user.get("username","Discord user"))[:120],self.box.encrypt(token.encode()),csrf,int(time.time())+ttl))
        return sid,ttl
    def get(self,sid):
        if not sid:return None
        with sqlite3.connect(self.db_path) as c:
            row=c.execute("SELECT discord_id,display_name,token_encrypted,csrf,expires FROM login_sessions WHERE sid_hash=? AND expires>?",(digest(sid),int(time.time()))).fetchone()
        if not row:return None
        try:return {"user_id":row[0],"name":row[1],"token":self.box.decrypt(row[2]).decode(),"csrf":row[3],"expires":row[4]}
        except InvalidToken:return None
    def remove(self,sid):
        if sid:
            with sqlite3.connect(self.db_path) as c:c.execute("DELETE FROM login_sessions WHERE sid_hash=?",(digest(sid),))
