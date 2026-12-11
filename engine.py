import asyncio, itertools, json, os, random, re, shutil, threading, time, traceback

import discord
from discord import HTTPException, Forbidden, NotFound, RateLimited

import config
import logs
from menu import IG_MENU, SEP, quote_parts


class State:
    """Persistent settings (delay, attack texts, admins)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"delay": config.DEFAULT_DELAY, "attacks": [], "tg_admins": [], "ig_admins": [],
                     "tg_access": [], "chat_delays": {}}
        if os.path.exists(config.STATE_FILE):
            try:
                self.data.update(json.load(open(config.STATE_FILE)))
            except Exception as ex:
                # never silently start empty (that would wipe every /access grant): keep the broken file
                print(f"WARNING: could not read {config.STATE_FILE}: {ex}")
                try:
                    shutil.copy(config.STATE_FILE, config.STATE_FILE + ".broken")
                except Exception:
                    pass

    def save(self):
        with self.lock:
            tmp = config.STATE_FILE + ".tmp"
            with open(tmp, "w") as f:           # write then rename, so a kill mid-write can't corrupt it
                json.dump(self.data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, config.STATE_FILE)

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v
        self.save()

    def set_delay(self, val):
        try:
            d = float(val)
            if d < config.MIN_DELAY:
                raise ValueError
        except ValueError:
            return "usage: setdelay <seconds> e.g. 0.1"
        self["delay"] = d
        return f"delay set to {d}s"

    def set_admin(self, key, user, add):
        u = norm(user)
        if add and (not u or u == "username"):
            return "give a real username, e.g. !add @someone"
        lst = [a for a in self.data.get(key, []) if norm(a) != u]
        if add:
            lst.append(u)
        self[key] = lst
        return f"@{u} is {'now' if add else 'no longer'} an admin"


def norm(u):
    return (u or "").strip().lstrip("@").lower()


HOSTED_IDS = set()             # Discord ids of every account this bot hosts (any user)


def fmt_ms(ms):
    """Latency with a traffic light: green under 300 ms, yellow under 800, red above, warning if no answer."""
    if ms is None:
        return "⚠️ no response"
    return f"{'🟢' if ms < 300 else '🟡' if ms < 800 else '🔴'} {ms} ms"


IG_COMMANDS = ("menu", "ping", "status", "stopall", "setdelay", "add", "dis", "swipe", "swipe1", "swipe2",
               "sreact", "react", "nclock", "nc", "attack", "kick")
DENIED = "⚠️ Access denied. You can't use this bot or its commands, you're not superior enough to vion."
COOL_STEPS = (300, 600, 1200, 2400, 3600)   # seconds: 5, 10, 20, 40, 60 min; repeats at the cap
COOL_RESET = 6 * 3600                       # a quiet stretch this long resets the steps
DENIED_COOLDOWN = 0           # no limit: deny every time

STOP_KINDS = ("swipe", "swipe1", "swipe2", "attack", "nclock", "nc", "sreact", "react")
NC_HEARTS = ("🤍", "🩷", "🩶", "🖤")


def lib_problem():
    """Why the installed discord library can't be used, or None if it is fine."""
    if not hasattr(discord, "Client"):
        return ("the 'discord' package installed is not a Discord client library. Run: "
                "pip uninstall -y discord discord.py discord.py-self && pip install -U discord.py-self")
    return None


class Engine:
    def __init__(self, notify, state):
        self._notify = notify         # notify(text) -> sends a Telegram message to the owner
        self.state = state            # shared settings (delay, attack texts, admins)
        self.dir = None               # this account's folder (token + creds)
        self.cl = None                # discord client
        self.loop = None              # the client's own event loop (runs in its own thread)
        self.user = None
        self.username = None
        self.owner_id = None          # Discord user id of the hosted account
        self.tg_owner = config.OWNER_ID   # Telegram user id that hosts/controls this account
        self.on_dead = None           # callback(engine) when Discord logs the session out
        self.tasks = {}               # key -> Event
        self.nclocks = {}             # channel_id -> title
        self.swipe1 = {}              # (channel_id, user_id) -> text
        self.denied_at = {}           # (channel_id, user_id) -> last time we told them no
        self.swipe2 = {}              # channel_id -> text (reply to every new message from anyone)
        self.sreact = {}              # channel_id -> emoji (react to every new message sent by this account)
        self.react = {}               # (channel_id, user_id) -> emoji (react to every new message from that person)
        self.latest = {}              # (channel_id, user_id) -> newest Message
        self.sent = set()             # ids of messages we sent ourselves
        self.ready = threading.Event()
        self.login_error = None
        self.logged_in = False
        self.started = time.time()
        self.start_ts = time.time()
        self.poll_gen = 0
        self._rr = itertools.count()
        self.send_sem = None
        self._cool_lock = threading.Lock()
        self.cool_until = 0           # epoch seconds; while in the future the account is cooling down
        self.cool_level = 0
        self.cool_last = 0
        self.token = None

    def notify(self, text):
        self._notify(f"@{self.username}: {text}" if self.username else text)
        self.log(text, "⚠️")

    def log(self, text, icon="ℹ️"):
        """Send to the log bot: the owner always, plus the Telegram user who hosts this account."""
        logs.log(f"📡 @{self.username or '?'}\n{text}", self.tg_owner, icon)

    # ------------------------------------------------------------ login
    def _make_client(self):
        bad = lib_problem()
        if bad:
            raise RuntimeError(bad)
        intents = getattr(discord, "Intents", None)
        try:                     # new build with intents
            cl = discord.Client(intents=intents.all(), self_bot=True) if intents else discord.Client(self_bot=True)
        except TypeError:        # build without the self_bot flag
            cl = discord.Client(intents=intents.all()) if intents else discord.Client()
        self.send_sem = asyncio.Semaphore(config.SEND_WORKERS)

        @cl.event
        async def on_ready():
            if self.ready.is_set() and self.logged_in:
                return
            self.user = cl.user
            self.username = cl.user.name
            self.owner_id = str(cl.user.id)
            self.logged_in = True
            self.ready.set()

        @cl.event
        async def on_message(m):
            try:
                await self._on_message(m)
            except Exception as e:
                traceback.print_exc()
                self.log(f"message handler error: {type(e).__name__}: {e}", "❌")

        @cl.event
        async def on_disconnect():
            self.log("gateway disconnected, reconnecting ...", "⚠️")

        return cl

    def _run(self, token):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.cl.start(token))
        except discord.LoginFailure:
            self.login_error = RuntimeError("Discord rejected that token. Copy the user token again "
                                            "(not the bot token) and make sure it was not reset by a password change.")
            self.ready.set()
        except Exception as e:
            self.login_error = e
            self.ready.set()
            self.log(f"connection ended: {type(e).__name__}: {e}", "❌")

    def login_token(self, token):
        token = token.strip().strip('"\'')
        if token.lower().startswith("bot "):
            token = token[4:].strip()
        if len(token) < 40 or "." not in token:
            raise RuntimeError("That doesn't look like a user token (three parts separated by dots).")
        self.token = token
        self.login_error = None
        self.cl = self._make_client()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run, args=(token,), daemon=True).start()
        if not self.ready.wait(config.READY_TIMEOUT):
            raise RuntimeError("Discord did not answer in time. Check the token and the host's network.")
        if self.login_error or not self.logged_in:
            raise RuntimeError(str(self.login_error or "login failed"))
        self._save()
        self._attach()

    def _save(self):
        self.dir = os.path.join(config.ACCOUNTS_DIR, self.owner_id)
        os.makedirs(self.dir, exist_ok=True)
        creds = os.path.join(self.dir, "creds.json")
        json.dump({"username": self.username, "token": self.token, "tg_owner": self.tg_owner}, open(creds, "w"))
        os.chmod(creds, 0o600)

    def restore(self, path):
        """Re-login on restart from an account folder (creds.json)."""
        creds = json.load(open(os.path.join(path, "creds.json")))
        self.tg_owner = creds.get("tg_owner", config.OWNER_ID)
        self.login_token(creds["token"])

    def _attach(self):
        self.stopall()
        HOSTED_IDS.add(self.owner_id)
        self.sent.clear()
        self.start_ts = time.time()
        self.started = time.time()
        self.poll_gen += 1

    def logout(self):
        self.stopall()
        self.poll_gen += 1
        if self.dir and os.path.isdir(self.dir):
            shutil.rmtree(self.dir, ignore_errors=True)
        HOSTED_IDS.discard(self.owner_id)
        if self.cl and self.loop:
            try:
                fut = asyncio.run_coroutine_threadsafe(self.cl.close(), self.loop)
                fut.result(timeout=15)
            except Exception:
                pass
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except Exception:
                pass
        self.logged_in = False
        self.cl = self.loop = self.owner_id = None

    # ------------------------------------------------------------ helpers
    def submit(self, coro):
        if not self.loop:
            raise RuntimeError("not connected")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def delay(self, cid=None):
        """Reply delay: this channel's own setting (from !setdelay) if any, else the global default."""
        per = self.state.data.get("chat_delays", {}).get(f"{self.owner_id}:{cid}")
        return float(per if per is not None else self.state["delay"])

    def set_chat_delay(self, cid, val):
        key = f"{self.owner_id}:{cid}"
        cd = dict(self.state.data.get("chat_delays", {}))
        if str(val).lower() in ("reset", "default"):
            cd.pop(key, None)
            self.state["chat_delays"] = cd
            return f"this channel now uses the default delay ({self.state['delay']}s)"
        try:
            d = float(val)
            if d < config.MIN_DELAY:
                raise ValueError
        except ValueError:
            return "usage: !setdelay <seconds> (this channel only) or !setdelay reset"
        cd[key] = d
        self.state["chat_delays"] = cd
        return f"delay for this channel set to {d}s"

    @staticmethod
    def clean_name(text):
        n = re.sub(r"[^a-z0-9\-_ ]", "", text.lower())
        n = re.sub(r"\s+", "-", n.strip()).strip("-")
        return (n or "channel")[:config.NAME_LIMIT]

    def ping(self):
        if not self.logged_in:
            return None
        ms = self.cl.latency * 1000
        return None if ms <= 0 else round(ms)

    @staticmethod
    def _chunks(text, limit=config.MSG_LIMIT):
        """Split on line breaks, never mid-line, so nothing gets cut in the middle of a sentence."""
        if len(text) <= limit:
            return [text]
        out, cur = [], ""
        for line in text.split("\n"):
            while len(line) > limit:
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(line[:limit])
                line = line[limit:]
            if cur and len(cur) + len(line) + 1 > limit:
                out.append(cur)
                cur = line
            else:
                cur = f"{cur}\n{line}" if cur else line
        if cur:
            out.append(cur)
        return out

    # ------------------------------------------------------------ cooldown
    @property
    def cooling(self):
        return time.time() < self.cool_until

    def cool_left(self):
        return max(0, int(self.cool_until - time.time()))

    def _cool(self, err):
        """Discord limited this account: stop everything and stay quiet until the wait is over, so the
        limit can clear instead of being extended by more requests."""
        with self._cool_lock:
            if self.cooling:
                return
            now = time.time()
            if now - self.cool_last > COOL_RESET:
                self.cool_level = 0
            wait = COOL_STEPS[min(self.cool_level, len(COOL_STEPS) - 1)]
            self.cool_level += 1
            self.cool_last = now
            self.cool_until = now + wait
            gen = self.poll_gen
        self.stopall()
        self.notify(f"🧊 Discord limited this account ({type(err).__name__}). It is now cooling down for "
                    f"{wait // 60} min: everything is stopped and nothing is sent until then. "
                    f"It resumes by itself.")

        def wake():
            while gen == self.poll_gen and self.cooling:
                time.sleep(2)
            if gen == self.poll_gen:
                self.notify("✅ Cooldown over, the account is active again. Start your tasks again.")
        threading.Thread(target=wake, daemon=True).start()

    # ------------------------------------------------------------ sending
    def send(self, cid, text, reply_to=None, cancelled=None):
        """cancelled() is checked again right before every part goes out, so a stop command drops
        everything still queued instead of letting it send. A failing part does not abort the rest."""
        for i, part in enumerate(self._chunks(text)):
            if cancelled and cancelled() or self.cooling:
                return
            ref = reply_to if i == 0 else None
            self._do_send(cid, part, ref, cancelled)
            if len(self._chunks(text)) > 1:
                time.sleep(0.15)          # tiny gap so long output is not fired all at once

    def send_box(self, cid, text, reply_to=None):
        """Send a notice as a Discord blockquote box (the >>> look). Used for command answers and
        confirmations, so the actual replies to a target stay plain text."""
        parts = quote_parts(text)
        for i, part in enumerate(parts):
            ref = reply_to if i == 0 else None
            if not self._do_send(cid, part, ref):
                # the boxed form was rejected: retry this part as plain text so it still arrives
                plain = "\n".join(l[2:] if l.startswith("> ") else "" for l in part.split("\n"))
                self._do_send(cid, plain.strip("\n"), ref)
            if len(parts) > 1:
                time.sleep(0.15)

    def _do_send(self, cid, text, ref, cancelled=None):
        if not text:
            return True
        try:
            fut = self.submit(self._send_async(cid, text, ref, cancelled))
            return fut.result(timeout=90)
        except RateLimited as e:
            self._cool(e)
            return False
        except HTTPException as e:
            self.log(f"send failed in {cid}: HTTP {e.status} {e.text} (len {len(text)})", "❌")
            return False
        except Forbidden:
            self.log(f"send failed in {cid}: no permission to talk there", "❌")
            return False
        except Exception as e:
            self.log(f"send failed in {cid}: {type(e).__name__}: {e}", "❌")
            return False

    async def _send_async(self, cid, text, ref, cancelled=None):
        if cancelled and cancelled():
            return False
        async with self.send_sem:
            if cancelled and cancelled():
                return False
            ch = self.cl.get_channel(int(cid))
            if ch is None:
                ch = await self.cl.fetch_channel(int(cid))
            kw = {}
            if ref is not None:
                kw["reference"] = ref
                kw["mention_author"] = False
            try:
                m = await ch.send(text, **kw)
            except RateLimited as e:
                await asyncio.sleep(e.retry_after + 0.3)
                m = await ch.send(text, **kw)
            self.sent.add(m.id)
            if len(self.sent) > 4000:
                self.sent = set(list(self.sent)[-2000:])
            return True

    async def _react(self, cid, m, emoji, still_on):
        try:
            if not still_on():
                return
            await m.add_reaction(emoji)
        except Exception as e:
            self.notify(f"react failed: {e}")

    def ping_text(self):
        return f"『 🏓 𝗣𝗢𝗡𝗚 』\n━━━━━━━━━━━━\n➤ 🎮 @{self.username}: {fmt_ms(self.ping())}"

    def task_counts(self, cid=None):
        """What is running, as (label, count) pairs. cid=None counts every channel, otherwise just that channel."""
        def here(k):
            return cid is None or k == cid
        c = {
            "swipe": sum(1 for k in self.tasks if k[0] == "swipe" and here(k[1])),
            "attack": sum(1 for k in self.tasks if k[0] == "attack" and here(k[1])),
            "swipe1": sum(1 for k in self.swipe1 if here(k[0])),
            "swipe2": sum(1 for k in self.swipe2 if here(k)),
            "sreact": sum(1 for k in self.sreact if here(k)),
            "react": sum(1 for k in self.react if here(k[0])),
            "nclock": sum(1 for k in self.nclocks if here(k)),
            "nc": sum(1 for k in self.tasks if k[0] == "nc" and here(k[1])),
        }
        return [(n, v) for n, v in c.items() if v]

    def tasks_line(self, cid=None):
        t = self.task_counts(cid)
        return ", ".join(f"{n} ×{v}" for n, v in t) if t else "none running"

    def uptime_text(self):
        h, r = divmod(int(time.time() - self.started), 3600)
        return f"{h}h {r // 60}m"

    def status_text(self, cid=None):
        """Block for one hosted account: ping, uptime, delay and what is running (this channel and overall)."""
        if not self.logged_in:
            return f"➤ 🎮 @{self.username}: not logged in"
        ms = None if self.cooling else self.ping()
        out = (f"➤ 🎮 @{self.username}: " + (f"🧊 cooling down, {self.cool_left() // 60 + 1} min left"
                                              if self.cooling else fmt_ms(ms)) + "\n"
               f"    ⏱ Uptime {self.uptime_text()} · Delay {self.delay(cid)}s")
        if cid is not None:
            out += f"\n    ▸ This channel: {self.tasks_line(cid)}"
        out += f"\n    ▸ All channels: {self.tasks_line()}"
        return out

    def stopall(self):
        n = (len(self.tasks) + len(self.nclocks) + len(self.swipe1) + len(self.swipe2)
             + len(self.sreact) + len(self.react))
        for ev in list(self.tasks.values()):
            ev.set()
        self.tasks.clear()
        self.nclocks.clear()
        self.swipe1.clear()
        self.swipe2.clear()
        self.sreact.clear()
        self.react.clear()
        return n

    def stopchat(self, cid, kind=None, uid=None):
        """Stop running commands in ONE channel only. kind: swipe/swipe1/attack/nclock (None = all of them)."""
        n = 0
        for key in list(self.tasks):
            k, kcid = key[0], key[1]
            if kcid != cid or kind not in (None, k):
                continue
            if uid is not None and not (k == "attack" and key[2] == uid):
                continue
            self.tasks.pop(key).set()
            n += 1
        if kind in (None, "swipe1"):
            for key in list(self.swipe1):
                if key[0] == cid and uid in (None, key[1]):
                    del self.swipe1[key]
                    n += 1
        if kind in (None, "react"):
            for key in list(self.react):
                if key[0] == cid and uid in (None, key[1]):
                    del self.react[key]
                    n += 1
        if kind in (None, "sreact") and uid is None and self.sreact.pop(cid, None) is not None:
            n += 1
        if kind in (None, "swipe2") and uid is None and self.swipe2.pop(cid, None) is not None:
            n += 1
        if kind in (None, "nclock") and uid is None and self.nclocks.pop(cid, None) is not None:
            n += 1
        return n

    def _start(self, key, fn, workers=None):
        if key in self.tasks:
            self.tasks[key].set()
        ev = threading.Event()
        self.tasks[key] = ev
        n = workers or max(1, config.SEND_WORKERS)
        alive = [n]

        def run():
            try:
                fn(ev)
            except Exception as e:
                if not ev.is_set():
                    self.notify(f"Task {key} stopped on error: {e}")
                ev.set()
            finally:
                alive[0] -= 1
                if alive[0] == 0 and self.tasks.get(key) is ev:
                    self.tasks.pop(key, None)
        for _ in range(n):
            threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------ gateway events
    async def _on_message(self, m):
        me = self.cl.user.id
        cid, uid = str(m.channel.id), str(m.author.id)
        own = m.author.id == me or m.id in self.sent

        # name lock: react to changes only
        want = self.nclocks.get(cid)
        if want is not None:
            try:
                if m.channel.name != want:
                    await m.channel.edit(name=want)
            except Exception as e:
                self.notify(f"Name lock failed: {e}")

        if own:
            if cid in self.sreact:
                await self._react(cid, m, self.sreact[cid], lambda: cid in self.sreact)
            return

        self.latest[(cid, uid)] = m
        if (cid, uid) in self.react:
            await self._react(cid, m, self.react[(cid, uid)], lambda: (cid, uid) in self.react)

        text = (m.content or "").strip()
        is_admin = self._is_admin(m.author)

        if text.startswith("!"):
            if is_admin:
                self.log(f"{text[:200]}\nby @{m.author.name} in {m.channel}", "▶️")
                threading.Thread(target=self._command, args=(m, text), daemon=True).start()
            else:
                self._deny(cid, uid, m, text[1:].split(" ")[0].lower())
            return

        if text.startswith("-") and text[1:].split(" ")[0].lower() in STOP_KINDS:
            if is_admin:
                self.log(f"{text[:100]}\nby @{m.author.name} in {m.channel}", "⏹")
                threading.Thread(target=self._stop_command, args=(m, text), daemon=True).start()
            else:
                self._deny(cid, uid, m, "stop")
            return

        if cid in self.swipe2 and uid not in HOSTED_IDS:   # never answer our own other accounts: no reply loops
            threading.Thread(target=self._safe_send, daemon=True,
                             args=(cid, self.swipe2[cid], m, lambda: cid not in self.swipe2)).start()
        key = (cid, uid)
        if key in self.swipe1:
            threading.Thread(target=self._safe_send, daemon=True,
                             args=(cid, self.swipe1[key], m, lambda: key not in self.swipe1)).start()

    def _deny(self, cid, uid, m, word):
        """Tell a non-admin who tried a real command that they can't (not for random '!text')."""
        if word != "stop" and word not in IG_COMMANDS:
            return
        now = time.time()
        if now - self.denied_at.get((cid, uid), 0) < DENIED_COOLDOWN:
            return
        self.denied_at[(cid, uid)] = now
        self.log(f"blocked !{word} from non-admin {uid} in channel {cid}", "🚫")
        threading.Thread(target=self._safe_send, daemon=True, args=(cid, DENIED, m, None)).start()

    def _safe_send(self, cid, text, reply_to, cancelled):
        try:
            self.send(cid, text, reply_to=reply_to, cancelled=cancelled)
        except Exception as e:
            self.notify(f"could not send: {e}")

    def _is_admin(self, author):
        if str(author.id) == self.owner_id:
            return True
        return norm(author.name) in [norm(a) for a in self.state.data.get(f"ig_admins:{self.owner_id}", [])]

    async def _fetch(self, cid, mid):
        ch = self.cl.get_channel(int(cid)) or await self.cl.fetch_channel(int(cid))
        return await ch.fetch_message(int(mid))

    def _ref_message(self, m):
        """The message a command replies to, as a real Message object (None if it was deleted)."""
        if not m.reference or not m.reference.message_id:
            return None
        target = m.reference.cached_message or m.reference.resolved
        if isinstance(target, discord.Message):
            return target
        try:                     # resolved can be a DeletedReferencedMessage stub, so fetch the real one
            return self.submit(self._fetch(m.channel.id, m.reference.message_id)).result(timeout=30)
        except Exception:
            return None

    @staticmethod
    def _uid_of(members, name):
        n = norm(name)
        for member in members:
            if norm(member.name) == n or norm(getattr(member, "display_name", "")) == n:
                return str(member.id)
        return None

    # ------------------------------------------------------------ commands
    def _command(self, m, text):
        cid = str(m.channel.id)
        parts = text.split()
        cmd = parts[0][1:].lower()
        args = parts[1:]
        rest = text[len(parts[0]):].strip()
        is_owner = str(m.author.id) == self.owner_id

        def say(t, reply=m):
            self.send(cid, t, reply_to=reply)

        def box(t, reply=m):
            self.send_box(cid, t, reply_to=reply)

        try:
            if cmd == "menu":
                box(IG_MENU)
            elif cmd == "ping":
                box(self.ping_text())
            elif cmd == "status":
                box("『 📊 𝗦𝗧𝗔𝗧𝗨𝗦 』\n━━━━━━━━━━━━\n" + self.status_text(cid))
            elif cmd == "stopall":
                n = self.stopchat(cid)          # only this channel; Telegram /stopall stops everything
                box(f"stopped everything in this channel ({n})")
            elif cmd == "setdelay":
                box(self.set_chat_delay(cid, args[0] if args else ""))
            elif cmd in ("add", "dis"):
                if not is_owner:
                    return box("owner only")
                if not args:
                    return box(f"usage: !{cmd} @username")
                box(self.state.set_admin(f"ig_admins:{self.owner_id}", args[0], cmd == "add"))
            elif cmd == "kick":
                if not args:
                    return box("usage: !kick @username")
                if not m.guild:
                    return box("kick works in a server")
                target = m.guild.get_member(int(self._uid_of(m.guild.members, args[0]) or 0))
                if not target:
                    return box("user not found in this server")
                if str(target.id) in HOSTED_IDS:
                    return box("can't kick a hosted account")
                self.submit(target.kick(reason="vion's bot")).result(timeout=30)
                box(f"kicked {args[0]}")
            elif cmd == "swipe":
                if not rest:
                    return box("usage: !swipe <text> (as a reply to a message)")
                target = self._ref_message(m)
                if not target:
                    return box("reply to a message with !swipe <text>")
                box(f"swipe started on @{target.author.name}'s message\n"
                    f"text: {rest}\n"
                    f"delay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -swipe")

                def loop(ev):
                    while not ev.is_set():
                        self.send(cid, rest, reply_to=target, cancelled=ev.is_set)
                        ev.wait(self.delay(cid))
                self._start(("swipe", cid), loop)
            elif cmd == "swipe1":
                if len(args) < 2 or not m.guild:
                    return box("usage: !swipe1 @username <text>")
                uid = self._uid_of(m.guild.members, args[0])
                if not uid:
                    return box("user not found in this server")
                self.swipe1[(cid, uid)] = text.split(None, 2)[2]
                box(f"swipe1 started on {args[0]}\n"
                    f"text: {self.swipe1[(cid, uid)]}\n"
                    f"delay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -swipe1 {args[0]}")
            elif cmd == "swipe2":
                if not rest:
                    return box("usage: !swipe2 <text>")
                self.swipe2[cid] = rest
                box(f"swipe2 started in this channel\n"
                    f"text: {rest}\n"
                    f"delay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -swipe2")
            elif cmd == "sreact":
                if not args:
                    return box("usage: !sreact <emoji>")
                self.sreact[cid] = args[0]
                box(f"sreact started in this channel\n"
                    f"emoji: {args[0]}\nauthor: @{self.username}\n\nstop with -sreact")
            elif cmd == "react":
                if not args:
                    return box("usage: !react <emoji> (as a reply to the person's message)")
                target = self._ref_message(m)
                if not target:
                    return box("reply to that person's message with !react <emoji>")
                uid = str(target.author.id)
                self.react[(cid, uid)] = args[0]
                box(f"react started on {target.author.name}\n"
                    f"emoji: {args[0]}\nauthor: @{self.username}\n\nstop with -react")
            elif cmd == "nclock":
                if not rest:
                    return box("usage: !nclock <text>")
                if not m.guild:
                    return box("name lock works in servers")
                name = self.clean_name(rest)
                if ("nc", cid) in self.tasks:            # a rename loop would fight the lock
                    self.tasks.pop(("nc", cid)).set()
                self.nclocks[cid] = name
                if m.channel.name != name:
                    self.submit(m.channel.edit(name=name)).result(timeout=30)
                box(f"name locked\n"
                    f"name: {name}\nauthor: @{self.username}\n\nstop with -nclock")
            elif cmd == "nc":
                if not rest:
                    return box("usage: !nc <text>")
                if not m.guild:
                    return box("name changer works in servers")
                self.nclocks.pop(cid, None)               # the lock would fight the loop
                base = self.clean_name(rest)
                hearts = itertools.cycle(NC_HEARTS)
                box(f"nc started in this channel\n"
                    f"base: {base}\ndelay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -nc")

                def loop(ev):
                    while not ev.is_set():
                        name = self.clean_name(f"{base} {next(hearts)}")
                        try:
                            if ev.is_set():
                                return
                            self.submit(m.channel.edit(name=name)).result(timeout=30)
                        except RateLimited as e:
                            self._cool(e)
                            return
                        except Exception as e:
                            self.log(f"rename failed: {e}", "❌")
                        ev.wait(self.delay(cid))
                self._start(("nc", cid), loop)
            elif cmd == "attack":
                if not args or not m.guild:
                    return box("usage: !attack @username")
                uid = self._uid_of(m.guild.members, args[0])
                if not uid:
                    return box("user not found in this server")
                if not self.state["attacks"]:
                    return box("no attack texts saved. Use /add attack <text> in Telegram")
                box(f"attack started on {args[0]}\n"
                    f"texts: {len(self.state['attacks'])}\ndelay: {self.delay(cid)}s\n"
                    f"author: @{self.username}\n\nstop with -attack {args[0]}")

                counter = itertools.count()

                def loop(ev):
                    while not ev.is_set():
                        texts = self.state["attacks"]
                        if not texts:
                            return
                        tgt = self.latest.get((cid, uid))
                        if tgt:
                            self.send(cid, texts[next(counter) % len(texts)], reply_to=tgt, cancelled=ev.is_set)
                        ev.wait(self.delay(cid))
                self._start(("attack", cid, uid), loop)
            else:
                box("unknown command. Try !menu")
        except Exception as e:
            self.log(f"command failed: {text[:100]}\n{type(e).__name__}: {e}", "❌")
            box(f"error: {e}")

    def _stop_command(self, m, text):
        """-swipe / -swipe1 [@user] / -attack [@user] / -nclock: stop one kind of command in this channel."""
        cid = str(m.channel.id)
        parts = text.split()
        kind = parts[0][1:].lower()
        uid = None
        if kind == "react" and len(parts) == 1:
            target = self._ref_message(m)
            uid = str(target.author.id) if target else None
        elif len(parts) > 1 and kind in ("swipe1", "attack", "react"):
            if not m.guild:
                return self.send_box(cid, "user not found in this server", m)
            uid = self._uid_of(m.guild.members, parts[1])
            if not uid:
                return self.send_box(cid, "user not found in this server", m)
        n = self.stopchat(cid, kind, uid)
        self.send_box(cid, (f"stopped {kind}" + (" for that person" if uid else "")) if n
                      else f"no {kind} running in this channel", m)