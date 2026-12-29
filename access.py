"""Server-side authorization foundation. Local pilot only; no production connector.
Callers must obtain fresh Discord membership, roles and channels from trusted API.
Never accept principal or permission bits provided by a browser.
"""
from dataclasses import dataclass
from typing import Iterable, Mapping

ADMINISTRATOR = 1 << 3
MANAGE_GUILD = 1 << 5
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
READ_MESSAGE_HISTORY = 1 << 16
ADD_REACTIONS = 1 << 6
REQUIRED_TRACKER = VIEW_CHANNEL | READ_MESSAGE_HISTORY | ADD_REACTIONS
TEXT_CHANNELS = {0,5}  # exclude threads, private threads, voice/forum until separately supported


class Denied(PermissionError):
    pass


@dataclass(frozen=True)
class Role:
    id: str
    permissions: int
    name: str = ""
    mentionable: bool = False


@dataclass(frozen=True)
class Overwrite:
    id: str
    kind: int  # Discord type 0 role, 1 member
    allow: int = 0
    deny: int = 0


@dataclass(frozen=True)
class Channel:
    id: str
    guild_id: str
    name: str
    kind: int
    overwrites: tuple[Overwrite, ...] = ()


@dataclass(frozen=True)
class Member:
    guild_id: str
    user_id: str
    owner_id: str
    roles: frozenset[str]
    present: bool
    # Must be freshly fetched per API request, not inferred from an OAuth guild list.
    # Discord communication timeout doesn't grant read powers.
    timed_out: bool = False


@dataclass(frozen=True)
class GuildContext:
    guild_id: str
    name: str
    member: Member
    roles: tuple[Role, ...]
    channels: tuple[Channel, ...]


@dataclass(frozen=True)
class GuildPolicy:
    guild_id: str
    # None is deliberately not configured. Empty set does NOT grant access.
    viewer_role_ids: frozenset[str]
    mapped_channel_ids: frozenset[str]
    capper_channels: tuple[tuple[str,str], ...] = () # (channel ID, capper Discord user ID)
    notification_roles: tuple[tuple[str,str], ...] = () # (channel ID, allowed role ID)


def _validate(ctx: GuildContext, session_user: str, guild_id: str):
    if not ctx.member.present or ctx.guild_id != guild_id or ctx.member.guild_id != guild_id or ctx.member.user_id != session_user:
        raise Denied("Current guild membership required")
    if not any(r.id == guild_id for r in ctx.roles):
        raise Denied("Role configuration unavailable")


def guild_permissions(ctx: GuildContext) -> int:
    if ctx.member.user_id == ctx.member.owner_id:
        return (1<<64)-1
    bits=0
    active=ctx.member.roles | {ctx.guild_id}
    for role in ctx.roles:
        if role.id in active: bits |= role.permissions
    return bits


def can_manage(ctx: GuildContext, session_user: str, guild_id: str) -> bool:
    _validate(ctx,session_user,guild_id)
    return bool(guild_permissions(ctx) & (ADMINISTRATOR|MANAGE_GUILD))


def channel_permissions(ctx: GuildContext, channel: Channel) -> int:
    if channel.guild_id != ctx.guild_id or channel.kind not in TEXT_CHANNELS:
        return 0
    bits=guild_permissions(ctx)
    if bits & ADMINISTRATOR: return (1<<64)-1
    everyone=next((o for o in channel.overwrites if o.kind==0 and o.id==ctx.guild_id),None)
    if everyone:bits=(bits&~everyone.deny)|everyone.allow
    allow=deny=0
    for entry in channel.overwrites:
        if entry.kind==0 and entry.id in ctx.member.roles:
            allow|=entry.allow;deny|=entry.deny
    bits=(bits&~deny)|allow
    member=next((o for o in channel.overwrites if o.kind==1 and o.id==ctx.member.user_id),None)
    if member:bits=(bits&~member.deny)|member.allow
    # A VIEW_CHANNEL denial removes all access to wagers in that channel.
    if not bits & VIEW_CHANNEL:return 0
    if ctx.member.timed_out:bits&=(VIEW_CHANNEL|READ_MESSAGE_HISTORY)
    return bits


def permitted_channels(ctx: GuildContext, policy: GuildPolicy, session_user: str, guild_id: str) -> frozenset[str]:
    _validate(ctx,session_user,guild_id)
    if policy.guild_id!=guild_id:raise Denied("Mismatched server policy")
    mapped=frozenset(cid for cid,uid in policy.capper_channels if uid==session_user)
    if can_manage(ctx,session_user,guild_id):allowed=policy.mapped_channel_ids
    elif mapped:allowed=mapped  # capper's personal scope wins even if a general viewer role overlaps
    elif ctx.member.roles & policy.viewer_role_ids:allowed=policy.mapped_channel_ids
    else:raise Denied("Viewer role or configured capper required")
    return frozenset(c.id for c in ctx.channels if c.id in allowed and c.id in policy.mapped_channel_ids and channel_permissions(ctx,c)&VIEW_CHANNEL)


def authorize_correction(ctx: GuildContext, policy: GuildPolicy, session_user: str, guild_id: str, channel_id: str):
    if not can_manage(ctx,session_user,guild_id):raise Denied("Server manager required")
    if channel_id not in permitted_channels(ctx,policy,session_user,guild_id):raise Denied("Channel access required")


def visible_rows(rows: Iterable[Mapping], ctx: GuildContext, policy: GuildPolicy, session_user: str, guild_id: str):
    channels=permitted_channels(ctx,policy,session_user,guild_id)
    # Never return other-guild or legacy unscoped rows even if a channel ID appears in policy.
    return [r for r in rows if str(r.get("guild_id"))==guild_id and str(r.get("channel_id")) in channels]


def validate_mapping(ctx: GuildContext, bot_ctx: GuildContext, session_user: str, guild_id: str, channel_ids: Iterable[str]):
    if not can_manage(ctx,session_user,guild_id):raise Denied("Manage Server required")
    if bot_ctx.guild_id!=guild_id or bot_ctx.member.guild_id!=guild_id or not bot_ctx.member.present:raise Denied("BetTracker must be installed")
    allowed={c.id for c in ctx.channels if channel_permissions(ctx,c)&VIEW_CHANNEL}
    bot_channels={c.id for c in bot_ctx.channels if channel_permissions(bot_ctx,c)&REQUIRED_TRACKER==REQUIRED_TRACKER}
    requested=frozenset(channel_ids)
    if not requested or not requested <= allowed&bot_channels:raise Denied("Only accessible mapped channels with required bot permissions are allowed")
    return requested
