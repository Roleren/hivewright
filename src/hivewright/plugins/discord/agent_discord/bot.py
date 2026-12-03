"""The bot: the owner's Discord messages -> agent_sync inbox of coordinator (wakes it); outbox files -> Discord.

Only messages from allowed user IDs are accepted (DMs, or the configured channel); everything else is ignored and logged.
Outgoing messages are JSON files in state/discord/outbox (written by `python -m agent_discord say`), posted in order and
moved to state/discord/sent. Long texts are split at 1,900 characters."""
import asyncio, datetime as dt, hashlib, json, os, subprocess, sys
import discord
from . import config


def log(msg):
    config.ensure_dirs()
    with open(config.LOG, "a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ} {msg}\n")


def ledger_add(entry):
    fd = os.open(config.LEDGER, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(entry) + "\n")


def to_inbox(settings, text, author, attachments, author_id, discord_id):
    body = text + ("\n\nattachments:\n" + "\n".join(attachments) if attachments else "")
    subject = "Discord: " + " ".join(text.split())[:100]
    cmd = ["python3", str(config.AGENT_SYNC), "send", "--from", settings["sender"],
           "--to", settings["agent"], "--kind", "request", "--subject", subject, "--body", body]
    r = subprocess.run(cmd, capture_output=True, text=True)
    log(f"in from {author}: {subject!r} -> {r.stdout.strip() or r.stderr.strip()[:200]}")
    if r.returncode == 0:
        ledger_add({"inbox_id": r.stdout.strip().split()[-1], "discord_message_id": discord_id, "author_id": author_id,
                    "sha256": hashlib.sha256(body.encode()).hexdigest(), "time": f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}"})
    return r.returncode == 0


def chunks(text, n=1900):
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > n:
            out.append(cur + line[: n - len(cur)]); line = line[n - len(cur):]; cur = ""
        if len(cur) + len(line) > n:
            out.append(cur); cur = ""
        cur += line
    if cur:
        out.append(cur)
    return out or [""]


class Bridge(discord.Client):
    def __init__(self, settings):
        intents = discord.Intents.default(); intents.message_content = True; intents.dm_messages = True
        super().__init__(intents=intents)
        self.settings = settings

    async def setup_hook(self):
        self.loop.create_task(self.outbox_loop())

    async def on_ready(self):
        log(f"ready as {self.user} (id {self.user.id})")

    async def on_message(self, message):
        if message.author.bot:
            return
        s = self.settings
        in_dm = isinstance(message.channel, discord.DMChannel)
        in_channel = s["channel_id"] and message.channel.id == int(s["channel_id"])
        if not (in_dm or in_channel):
            return
        if message.author.id not in s["allowed_user_ids"]:
            log(f"ignored message from {message.author} ({message.author.id})")
            return
        ok = to_inbox(s, message.content, f"{message.author} ({message.author.id})", [a.url for a in message.attachments],
                      message.author.id, message.id)
        await message.add_reaction("\N{EYES}" if ok else "\N{WARNING SIGN}")

    async def target(self, channel=None):
        s = self.settings
        if channel:   # a channel name ("general") or id in a server the bot is in
            for g in self.guilds:
                for c in g.text_channels:
                    if str(c.id) == str(channel) or c.name == str(channel).lstrip("#"):
                        return c
            raise RuntimeError(f"channel {channel!r} not found in {[g.name for g in self.guilds]}")
        if s["channel_id"]:
            return self.get_channel(int(s["channel_id"])) or await self.fetch_channel(int(s["channel_id"]))
        user = await self.fetch_user(int(s["dm_user_id"] or s["allowed_user_ids"][0]))
        return user.dm_channel or await user.create_dm()

    async def outbox_loop(self):
        await self.wait_until_ready()
        config.ensure_dirs()
        while not self.is_closed():
            for f in sorted(config.OUTBOX.glob("*.json")):
                try:
                    m = json.loads(f.read_text())
                    ch = await self.target(m.get("channel"))
                    files = [discord.File(p) for p in m.get("files", [])]
                    parts = chunks(m["text"])
                    for i, part in enumerate(parts):
                        await ch.send(part, files=files if i == len(parts) - 1 else None, tts=bool(m.get("tts")))
                    f.rename(config.SENT / f.name); log(f"out {f.name} ({len(m['text'])} chars)")
                except Exception as e:  # keep the file for the next try, but do not spin
                    log(f"send failed {f.name}: {e}"); await asyncio.sleep(30)
            await asyncio.sleep(3)


def run():
    s = config.load_settings()
    if not s["allowed_user_ids"]:
        raise SystemExit("no allowed user: run `python -m agent_discord setup --user-id <your Discord user id>`")
    Bridge(s).run(config.read_token(), log_handler=None)
