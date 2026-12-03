"""CLI: setup | run | say | status.

  python -m agent_discord setup --token-file /path/token.txt --user-id 123 [--channel-id 456]
  python -m agent_discord run                    # the bot (run it under the agent_sync job runner)
  python -m agent_discord say "text" [--file x] [--channel general]  # coordinator -> the owner's DMs or a channel
  python -m agent_discord status
  python -m agent_discord verify <inbox message id or json path>   # exit 0 only if the bot really received it from an allowed user
"""
import argparse, datetime as dt, hashlib, json, os, pathlib, shutil, uuid
from . import config


def main():
    p = argparse.ArgumentParser(prog="agent_discord"); sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup"); s.add_argument("--token-file"); s.add_argument("--user-id", type=int, action="append")
    s.add_argument("--channel-id", type=int)
    sub.add_parser("run")
    s = sub.add_parser("say"); s.add_argument("text"); s.add_argument("--file", action="append", default=[])
    s.add_argument("--channel", help="post in this server channel (name or id) instead of the owner's DMs")
    s.add_argument("--tts", action="store_true", help="Discord text-to-speech: the client reads the message aloud")
    sub.add_parser("status")
    s = sub.add_parser("verify"); s.add_argument("message")
    a = p.parse_args(); config.ensure_dirs()
    if a.cmd == "setup":
        st = config.load_settings()
        if a.token_file:
            shutil.copyfile(os.path.expanduser(a.token_file), config.TOKEN_FILE); os.chmod(config.TOKEN_FILE, 0o600)
            print("token stored in", config.TOKEN_FILE, "(0600); you can delete the source file")
        if a.user_id:
            st["allowed_user_ids"] = sorted(set(st["allowed_user_ids"]) | set(a.user_id)); st["dm_user_id"] = st["dm_user_id"] or a.user_id[0]
        if a.channel_id:
            st["channel_id"] = a.channel_id
        config.save_settings(st); print(json.dumps(st, indent=2))
    elif a.cmd == "run":
        from .bot import run; run()
    elif a.cmd == "say":
        mid = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        files = [str(pathlib.Path(f).expanduser().resolve()) for f in a.file]
        tmp = config.OUTBOX / f".{mid}.tmp"; tmp.write_text(json.dumps({"text": a.text, "files": files, "channel": a.channel, "tts": a.tts}))
        tmp.rename(config.OUTBOX / f"{mid}.json"); print("queued", mid)
    elif a.cmd == "status":
        st = config.load_settings(); print(json.dumps({"token": config.TOKEN_FILE.exists(), **st}, indent=2))
        print("outbox:", len(list(config.OUTBOX.glob("*.json"))), "sent:", len(list(config.SENT.glob("*.json"))))
        if config.LOG.exists():
            print("".join(config.LOG.read_text().splitlines(keepends=True)[-5:]))
    elif a.cmd == "verify":
        raise SystemExit(verify(a.message))


def verify(msg):
    """A discord-* inbox message is genuine only if the bot's private ledger has its id with the same body hash and an
    allowed author. Anything else (forged sender, edited body, unknown id) -> exit 1 and the reason."""
    p = pathlib.Path(msg)
    if not p.exists():
        inbox = config.AGENT_SYNC.parent / "state" / "inbox" / config.load_settings()["agent"]
        p = next((f for d in ("new", "cur", "acked", "done") for f in [inbox / d / f"{msg}.json"] if f.exists()), p)
    if not p.exists():
        print("NOT VERIFIED: inbox message not found:", msg); return 1
    m = json.loads(p.read_text()); h = hashlib.sha256(m.get("body", "").encode()).hexdigest()
    allowed = set(config.load_settings()["allowed_user_ids"])
    entries = [json.loads(l) for l in config.LEDGER.read_text().splitlines()] if config.LEDGER.exists() else []
    e = next((e for e in entries if e["inbox_id"] == m.get("id")), None)
    if e is None:
        print("NOT VERIFIED: not in the bot ledger (forged or sent outside the bot):", m.get("id"), "from", m.get("from")); return 1
    if e["sha256"] != h:
        print("NOT VERIFIED: body differs from what the bot received:", m.get("id")); return 1
    if e["author_id"] not in allowed:
        print("NOT VERIFIED: author", e["author_id"], "is not an allowed user"); return 1
    print("VERIFIED", m.get("id"), "discord author", e["author_id"], "message", e["discord_message_id"]); return 0


if __name__ == "__main__":
    main()
