"""
The station's own work, done by the server whether or not a client is open:

  - station settings (callsign, grid, messages, offset, speed, switches), kept in the server's config
  - automatic replies: ACK to a MSG sent to me, answers to INFO? and STATUS?, heartbeat ACKs
  - heartbeats at the set interval
  - auto offset: moves my transmit offset off a station that is on it
  - the mailbox: one connection to the relay server (va3oso.ca) as my callsign; delivers mail over the
    radio when the relay server hands it over, reports stations heard that have mail waiting, and passes
    chats and mail between the relay server and the clients

The rules follow Easy JS8 (Rob's Android port of JS8Call), JS8EngineService.kt.

The station is given its radio as functions, so the stand-in test server (tools/fake_station.py in
JS8Net-clients) can run the same code:
  transmit(text, offset_hz, submode) -> bool    start sending text now
  is_transmitting() -> bool                     a send is waiting for its slot or on the air
  broadcast(event)                              coroutine: send an event to every client
  save()                                        write the config to disk
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Awaitable, Callable

log = logging.getLogger("js8station")

# Station settings and their defaults. Everything else in the config is the radio (rig and audio),
# which needs the engine restarted when it changes.
STATION_DEFAULTS = {
    "groups": "",                                         # Callsign Groups, comma separated
    "cq_message": "CQ CQ CQ <MYGRID4>",
    "reply_message": "HW CPY?",
    "station_info": "",                                   # sent back for INFO?
    "station_status": "IDLE <MYIDLE> VERSION <MYVERSION>",  # sent back for STATUS?
    "offset": 1500,                                       # transmit offset, Hz
    "speed": 0,                                           # JS8 submode: 0 Normal, 1 Fast, 2 Turbo, 4 Slow
    "auto_reply": True,                                   # AUTO (JS8Call: autoreply on at startup)
    "heartbeat": False,                                   # HB: send heartbeats
    "heartbeat_ack": False,                               # ACK: answer heartbeats (needs AUTO and HB)
    "heartbeat_interval": 30,                             # minutes, 0 = none
    "auto_offset": True,
    "relay_url": "wss://va3oso.ca/js8relay/ws",
    "options": {},                                        # other station options kept for the clients
}
RADIO_KEYS = ("submodes", "enable_audio", "audio_in", "audio_out", "enable_rig", "rig_model", "rig_port", "rig_baud")
VERSION = "JS8NET"

PERIOD_S = {0: 15, 1: 10, 2: 6, 4: 30, 8: 4}           # slot length per speed
BANDWIDTH_HZ = {0: 50, 1: 80, 2: 160, 4: 25, 8: 250}    # signal width per speed
RX_MATCH_HZ = 10                                        # frames within 10 Hz belong to one message
PRIORITY_REPLY, PRIORITY_HB = 100, 11
HB_LOW, HB_HIGH, HB_SLOT = 500, 1000, 50                # heartbeat sub-band
OFFSET_LOW, OFFSET_HIGH, OFFSET_GUARD = 500, 2500, 20   # auto offset range

COMMANDS = sorted(["HEARTBEAT", "HB", "CQ", "SNR?", "DIT DIT", "NACK", "HEARING?", "GRID?",
                   "STATUS?", "STATUS", "HEARING", "MSG", "MSG TO:", "QUERY", "QUERY MSGS", "QUERY MSGS?",
                   "QUERY CALL", "ACK", "GRID", "INFO?", "INFO", "FB", "HW CPY?", "SK", "RR", "QSL?", "QSL",
                   "CMD", "SNR", "NO", "YES", "73", "HEARTBEAT SNR", "AGN?"], key=len, reverse=True)
CALL_RE = re.compile(r"^(?:[A-Z0-9]{1,4}/)?[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,4}(?:/[A-Z0-9]{1,4})?$")
HB_RE = re.compile(r"^\s*([^:\s]+):?\s+@HB\s+HEARTBEAT\b", re.I)


def base_call(call: str) -> str:
    best, n = call.upper(), -1
    for p in call.upper().split("/"):
        if re.search(r"\d", p) and re.search(r"[A-Z]", p) and len(p) > n:
            best, n = p, len(p)
    return best


def is_callsign(t: str) -> bool:
    t = t.upper()
    return bool(CALL_RE.match(t)) and bool(re.search(r"\d", t)) and bool(re.search(r"[A-Z]", t))


def format_snr(snr: int) -> str:
    if snr < -60 or snr > 60:
        return ""
    return f"{'+' if snr >= 0 else '-'}{abs(snr):02d}"


def parse_directed(text: str) -> dict | None:
    """'FROM: TO CMD rest' (JS8Call's form) or 'FROM TO  CMD rest' (the engine's directed frame)."""
    tokens = text.strip().split()
    if len(tokens) < 2:
        return None
    if tokens[0].endswith(":"):
        frm, tokens = tokens[0].rstrip(":"), tokens[1:]
    elif is_callsign(tokens[0]) and len(tokens) >= 2:
        frm, tokens = tokens[0], tokens[1:]
    else:
        return None
    if not frm or not tokens:
        return None
    to = tokens[0].upper()
    if to.endswith(">"):
        return {"from": frm.upper(), "to": to.rstrip(">"), "cmd": ">", "extra": " ".join(tokens[1:])}
    rest = " ".join(tokens[1:])
    up = rest.upper()
    for name in COMMANDS:
        if up.startswith(name) and (name.endswith(":") or len(rest) == len(name) or rest[len(name)].isspace()):
            return {"from": frm.upper(), "to": to, "cmd": name, "extra": rest[len(name):].strip()}
    if is_callsign(to) or to.startswith("@"):
        return {"from": frm.upper(), "to": to, "cmd": "", "extra": rest}
    return None


def call_list(text) -> set[str]:
    return {w.strip().upper() for w in str(text or "").split(",") if w.strip()}


class Station:
    def __init__(self, cfg: dict, save: Callable[[], None], transmit: Callable[[str, float, int], bool],
                 is_transmitting: Callable[[], bool], broadcast: Callable[[dict], Awaitable[None]]):
        self.cfg = cfg
        for k, v in STATION_DEFAULTS.items():
            cfg.setdefault(k, json.loads(json.dumps(v)))
        self.save = save
        self.transmit = transmit
        self.is_transmitting = is_transmitting
        self.broadcast = broadcast
        self.tasks: list[asyncio.Task] = []
        self.queue: list[dict] = []          # automatic sends waiting: {text, label, priority, offset, done, made}
        self.current: dict | None = None     # the automatic send on the air
        self.buffers: dict[int, dict] = {}   # offset -> message still arriving {from, to, cmd, parts, snr, ms}
        self.heard_offsets: dict[int, float] = {}   # offset heard -> time
        self.hb_replied: dict[str, float] = {}      # call -> time of my heartbeat ACK
        self.qso: dict[str, dict] = {}              # call -> {with, t, ended}: the last contact it was in
        self.last_active = time.time()              # someone used a client (for <MYIDLE> and the relay's away)
        self.last_tx_text = ""
        self.hb_next = 0.0
        self.hb_key = None
        # relay server
        self.relay_ws = None
        self.relay_call = ""
        self.relay = {"connected": False, "online": [], "away": [], "waiting": []}
        self.relay_history: list[dict] = []         # chats and mail for clients that connect later
        self.grant: dict | None = None              # mail I delivered, waiting for its ACK

    # ---------------------------------------------------------------- settings
    @property
    def call(self) -> str:
        return str(self.cfg.get("callsign") or "").upper().strip()

    @property
    def grid(self) -> str:
        return str(self.cfg.get("grid") or "").upper().strip()

    def opt(self, key, default=""):
        return (self.cfg.get("options") or {}).get(key, default)

    def flag(self, key) -> bool:
        return bool(self.cfg.get(key))

    def call_ok(self) -> bool:
        return is_callsign(self.call) and base_call(self.call) not in ("N0CALL", "NOCALL")

    def speed(self) -> int:
        try:
            return int(self.cfg.get("speed") or 0)
        except (TypeError, ValueError):
            return 0

    def offset(self) -> float:
        try:
            return float(self.cfg.get("offset") or 1500)
        except (TypeError, ValueError):
            return 1500.0

    def is_me(self, call: str) -> bool:
        return bool(self.call) and (call.upper() == self.call or base_call(call) == base_call(self.call))

    def for_me(self, to: str) -> bool:
        return self.is_me(to) or to.upper() in call_list(self.cfg.get("groups"))

    def blocked(self, frm: str) -> bool:
        """Only autoreply to / Never autoreply to these callsigns."""
        b = base_call(frm)
        white = call_list(self.opt("js8cfg_auto_whitelist"))
        black = call_list(self.opt("js8cfg_auto_blacklist"))
        return (bool(white) and frm.upper() not in white and b not in white) or frm.upper() in black or b in black

    def macros(self, text: str) -> str:
        idle_m = int((time.time() - self.last_active) // 60)
        idle = f"{idle_m}M" if idle_m < 60 else f"{idle_m // 60}H" if idle_m < 1440 else f"{idle_m // 1440}D"
        base = {"<MYCALL>": self.call, "<MYGRID4>": self.grid[:4], "<MYGRID12>": self.grid[:12],
                "<MYVERSION>": VERSION, "<MYIDLE>": idle}

        def sub(s):
            for k, v in base.items():
                s = s.replace(k, v)
            return s
        values = dict(base)
        values.update({"<MYINFO>": sub(str(self.cfg.get("station_info") or "")),
                       "<MYSTATUS>": sub(str(self.cfg.get("station_status") or "")),
                       "<MYHB>": sub("HB <MYGRID4>"),
                       "<MYCQ>": sub(str(self.cfg.get("cq_message") or "")),
                       "<MYREPLY>": sub(str(self.cfg.get("reply_message") or ""))})
        for k, v in values.items():
            text = text.replace(k, v.upper())
        return re.sub(r"<[^>]+>", "", text)

    def config_changed(self, keys: set[str]):
        if keys & {"heartbeat", "heartbeat_interval", "speed"}:
            self.hb_key = None   # heartbeat timer starts again from now
        if keys & {"callsign", "grid", "relay_url"} and self.relay_ws is not None:
            asyncio.create_task(self.relay_ws.close())   # reconnects with the new call

    def client_active(self):
        old = self.last_active
        self.last_active = time.time()
        if self.last_active - old > 60:
            self.relay_send({"t": "active"})

    def client_sent(self, text: str):
        """A client's own send replaces whatever the engine was sending."""
        self.last_tx_text = text
        if self.current is not None:
            self.current["cut"] = True
        self.client_active()

    # ---------------------------------------------------------------- start / stop
    def start(self):
        self.tasks = [asyncio.create_task(f()) for f in (self.tx_loop, self.heartbeat_loop, self.offset_loop, self.relay_loop)]

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        if self.relay_ws is not None:
            await self.relay_ws.close()

    def hello(self) -> dict:
        """Extra parts of the hello a client gets when it connects."""
        cur = self.current
        return {"config": self.cfg,
                "relay": dict(self.relay, history=self.relay_history),
                "auto_tx": {"state": "start", "text": cur["text"], "label": cur["label"]} if cur else None}

    # ---------------------------------------------------------------- automatic sends
    def enqueue(self, text: str, label: str, priority: int, offset: float | None = None, done=None, start=None):
        """done(sent) is told how it went; start() is asked just before sending (False = drop it)."""
        if any(q["text"] == text for q in self.queue) or (self.current and self.current["text"] == text):
            return
        self.queue.append({"text": text, "label": label, "priority": priority, "offset": offset,
                           "done": done, "start": start, "made": time.time()})
        self.queue.sort(key=lambda q: (-q["priority"], q["made"]))
        log.info("queued %s: %s", label, text)

    def message_to_me_arriving(self) -> bool:
        return any(self.for_me(b["to"]) for b in self.buffers.values())

    async def tx_loop(self):
        while True:
            await asyncio.sleep(0.25)
            on = self.is_transmitting()
            if self.current is not None:
                if on:
                    continue
                cur, self.current = self.current, None
                sent = not cur.get("cut")
                await self.broadcast({"type": "auto_tx", "state": "end", "text": cur["text"], "label": cur["label"], "sent": sent})
                if cur["done"]:
                    cur["done"](sent)
                continue
            if on or not self.queue or not self.call_ok() or self.message_to_me_arriving():
                continue
            item = self.queue.pop(0)
            if item["start"] and not item["start"]():
                continue
            offset = item["offset"] if item["offset"] is not None else self.offset()
            ok = self.transmit(item["text"], offset, self.speed())
            log.info("%s %s: %s", "sending" if ok else "could not send", item["label"], item["text"])
            if not ok:
                await self.broadcast({"type": "auto_tx", "state": "end", "text": item["text"], "label": item["label"], "sent": False})
                if item["done"]:
                    item["done"](False)
                continue
            self.current = item
            self.last_tx_text = item["text"]
            await self.broadcast({"type": "auto_tx", "state": "start", "text": item["text"], "label": item["label"]})

    # ---------------------------------------------------------------- what is heard
    def on_decoded(self, ev: dict):
        """Every live decode. Frames at one offset are joined until the last frame (bits: 1 first, 2 last)."""
        text = str(ev.get("data") or "")
        if not text.strip():
            return
        now = time.time()
        freq = float(ev.get("frequency") or 0)
        ft = int(ev.get("frame_type") or 0)
        snr = int(ev.get("snr") if ev.get("snr") is not None else -30)
        self.heard_offsets[int(round(freq))] = now
        for k in [k for k, b in self.buffers.items() if now - b["t"] > 120]:
            del self.buffers[k]
        key = next((k for k in self.buffers if abs(k - freq) <= RX_MATCH_HZ), None)
        if key is not None and not ft & 1:          # the next frame of a message already started here
            buf = self.buffers[key]
            buf["parts"].append(text)
            buf["t"] = now
            if ft & 2:
                del self.buffers[key]
                self.complete(buf, text)
            return
        if key is not None:                         # a first frame ends the old one at this offset
            del self.buffers[key]
        m = HB_RE.match(text)
        d = parse_directed(text)
        if m:
            self.heard_heartbeat(m.group(1).upper(), snr, now)
            self.relay_heard(text, d, snr, now)
            return
        if d is None:
            return
        buf = {"from": d["from"], "to": d["to"], "cmd": d["cmd"], "parts": [d["extra"]] if d["extra"] else [],
               "snr": snr, "t": now}
        if ft & 2 or ft == 0:                       # last frame, or a decode with the whole message (test server)
            self.complete(buf, text)
        else:
            self.buffers[int(round(freq))] = buf

    def complete(self, b: dict, text: str):
        payload = re.sub(r"\s*[▪■♢]+\s*$", "", "".join(b["parts"])).strip()
        d = {"from": b["from"], "to": b["to"], "cmd": b["cmd"], "extra": payload}
        self.relay_heard(text, d, b["snr"], time.time())
        frm, cmd = d["from"], d["cmd"].upper()
        if self.is_me(frm) or frm.startswith("@") or not self.for_me(d["to"]) or self.blocked(frm):
            return
        if not self.flag("auto_reply"):
            return
        if cmd == "MSG" and payload:
            self.enqueue(f"{frm} ACK", f"Auto reply: {frm} ACK", PRIORITY_REPLY)
        elif cmd == "INFO?":
            info = str(self.cfg.get("station_info") or "").strip()
            if info:
                self.enqueue(f"{frm} INFO {self.macros(info)}", f"Auto reply: {frm} INFO", PRIORITY_REPLY)
        elif cmd == "STATUS?":
            status = str(self.cfg.get("station_status") or "").strip()
            if status:
                self.enqueue(f"{frm} STATUS {self.macros(status)}", f"Auto reply: {frm} STATUS", PRIORITY_REPLY)

    def heard_heartbeat(self, frm: str, snr: int, now: float):
        """ACK a heartbeat (JS8Call: AUTO, HB and ACK all on)."""
        if not (self.flag("auto_reply") and self.flag("heartbeat") and self.flag("heartbeat_ack")):
            return
        if self.is_me(frm) or self.speed() not in (0, 1, 4) or self.buffers:
            return
        if self.blocked(frm) or frm in call_list(self.opt("js8cfg_hb_blacklist")) or base_call(frm) in call_list(self.opt("js8cfg_hb_blacklist")):
            return
        if now - self.hb_replied.get(frm, 0) < 15 * 60:
            return
        s = format_snr(snr)
        if not s:
            return
        self.hb_replied[frm] = now
        self.enqueue(f"{frm} HEARTBEAT SNR {s}", f"Heartbeat ACK: {frm}", PRIORITY_HB, offset=self.hb_offset())

    # ---------------------------------------------------------------- heartbeats
    def hb_offset(self) -> float:
        """My offset when it is in the heartbeat sub-band (or heartbeats are allowed anywhere), else a free 50 Hz spot."""
        mine = self.offset()
        if str(self.opt("js8cfg_heartbeat_anywhere", "false")) == "true" or mine <= HB_HIGH:
            return mine
        now = time.time()
        free = lambda f: all(abs(o - f) >= HB_SLOT for o, t in self.heard_offsets.items() if now - t < 30)
        slots = list(range(HB_LOW, HB_HIGH, HB_SLOT))
        random.shuffle(slots)
        return float(next((f for f in slots if free(f)), HB_LOW))

    async def heartbeat_loop(self):
        while True:
            await asyncio.sleep(1)
            minutes = int(self.cfg.get("heartbeat_interval") or 0) if self.flag("heartbeat") else 0
            key = (minutes, self.speed())
            if minutes <= 0:
                self.hb_key, self.hb_next = None, 0
                continue
            now = time.time()
            if key != self.hb_key:
                # the full interval from now, on a slot boundary, 2 s before it (Easy JS8 scheduleHeartbeat)
                p = PERIOD_S.get(self.speed(), 15)
                t = now + minutes * 60
                t += p - t % p - 2
                if t <= now:
                    t += p
                self.hb_key, self.hb_next = key, t
                log.info("next heartbeat %s UTC", time.strftime("%H:%M:%S", time.gmtime(t)))
                continue
            if now >= self.hb_next:
                self.hb_key = None
                if self.call_ok():
                    self.enqueue(f"@HB HEARTBEAT {self.grid[:4]}".strip(), "Heartbeat", PRIORITY_HB, offset=self.hb_offset())

    # ---------------------------------------------------------------- auto offset
    async def offset_loop(self):
        """Every 15 s: another station on my spot moves me to the middle of the widest clear gap between the
        stations heard in the last 3 minutes (the HUD's rule)."""
        while True:
            await asyncio.sleep(15)
            if not self.flag("auto_offset") or self.is_transmitting() or self.queue:
                continue
            now, bw, g, mine = time.time(), BANDWIDTH_HZ.get(self.speed(), 50), OFFSET_GUARD, self.offset()
            used = [o for o, t in self.heard_offsets.items() if now - t < 180]
            if not any(o < mine + bw + g and mine < o + bw + g for o in used):
                continue
            edges = [OFFSET_LOW - bw - g] + sorted(o for o in used if OFFSET_LOW - bw < o < OFFSET_HIGH) + [OFFSET_HIGH + g]
            best = None
            for a, b in zip(edges, edges[1:]):
                lo, hi = a + bw + g, b - g - bw
                if hi >= lo and (best is None or hi - lo > best[1] - best[0]):
                    best = (lo, hi)
            if best:
                new = int(round((best[0] + best[1]) / 2))
                if new != int(mine):
                    log.info("auto offset %d -> %d Hz", mine, new)
                    self.cfg["offset"] = new
                    self.save()
                    await self.broadcast({"type": "config", "config": self.cfg})

    # ---------------------------------------------------------------- relay server (mailbox and chat)
    def relay_send(self, obj: dict) -> bool:
        ws = self.relay_ws
        if ws is None or ws.closed:
            return False
        asyncio.create_task(ws.send_str(json.dumps(obj)))
        return True

    async def set_relay(self, **kw):
        self.relay.update(kw)
        await self.broadcast(dict(self.relay, type="relay_state"))

    async def relay_loop(self):
        import aiohttp
        async with aiohttp.ClientSession() as session:
            while True:
                url = str(self.cfg.get("relay_url") or "")
                if not url or not self.call_ok():
                    await asyncio.sleep(2)
                    continue
                try:
                    async with session.ws_connect(url, heartbeat=30, compress=0) as ws:
                        self.relay_ws, self.relay_call = ws, self.call
                        await ws.send_str(json.dumps({"t": "hello", "call": self.call, "grid": self.grid,
                                                      "active_ms": int(self.last_active * 1000)}))
                        await self.set_relay(connected=True)
                        log.info("relay server connected as %s", self.call)
                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    await self.relay_event(json.loads(msg.data))
                                except Exception:
                                    log.exception("relay message")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.info("relay server: %r", e)
                self.relay_ws = None
                if self.relay["connected"]:
                    log.info("relay server disconnected")
                await self.set_relay(connected=False, online=[], away=[], waiting=[])
                await asyncio.sleep(5)

    async def relay_event(self, ev: dict):
        t = ev.get("t")
        if t in ("online", "away", "waiting"):
            await self.set_relay(**{t: list(ev.get("calls") or [])})
            return
        if t == "grant":
            self.deliver(ev)
            return
        if t in ("chat", "chat_status", "chat_state", "mail_in"):
            self.relay_history.append(ev)
            del self.relay_history[:-500]
        await self.broadcast({"type": "relay", "ev": ev})

    def deliver(self, g: dict):
        """The relay server gave me mail to send: 'TO MSG text' (with 'DE author' when someone else wrote it),
        then wait three slots for the recipient's ACK and report."""
        got = time.time()
        text = f"{g['to']} MSG {g['text']}" + (f" DE {g['from']}" if g.get("from") != self.call else "")

        def done(sent):
            if not sent:
                self.relay_send({"t": "result", "id": g["id"], "ack": False})
                return
            self.grant = {"id": g["id"], "to": g["to"]}
            wait = 3 * PERIOD_S.get(self.speed(), 15)

            def timeout(gid=g["id"]):
                if self.grant and self.grant["id"] == gid:
                    self.relay_send({"t": "result", "id": gid, "ack": False})
                    self.grant = None
            asyncio.get_running_loop().call_later(wait, timeout)

        def start():
            if time.time() - got > 100:   # waited too long: the relay server has moved on
                return False
            self.relay_send({"t": "sending", "id": g["id"]})
            return True
        self.enqueue(text, f"Mailbox delivery to {g['to']}", PRIORITY_REPLY, done=done, start=start)
        asyncio.create_task(self.broadcast({"type": "relay", "ev": {"t": "note", "text": f"Sending message for {g['to']}"}}))

    def relay_heard(self, text: str, d: dict | None, snr: int, now: float):
        """Each message heard: the ACK to mail I delivered; a station with mail waiting that looks ready
        (just sent a CQ or heartbeat, not in a contact with someone else) is reported to the relay server."""
        if not d or d["from"] == "<....>" or d["from"].startswith("@"):
            return
        frm, cmd = d["from"], d["cmd"].upper()
        if self.grant and frm == self.grant["to"] and self.is_me(d["to"]) and cmd == "ACK":
            self.relay_send({"t": "result", "id": self.grant["id"], "ack": True})
            asyncio.create_task(self.broadcast({"type": "relay", "ev": {"t": "note", "text": f"{frm} ACK – message delivered"}}))
            self.grant = None
        before = self.qso.get(frm)
        if frm in self.relay["waiting"] and not self.is_me(frm) and not (self.grant and self.grant["to"] == frm):
            up = text.upper()
            hb = cmd in ("HEARTBEAT", "HB") or "@HB HEARTBEAT" in up or "@ALLCALL HB" in up
            cq = d["to"] == "@ALLCALL" and (d["extra"].upper().startswith("CQ") or cmd == "CQ")
            busy = before and not self.is_me(before["with"]) and not before["ended"] and now - before["t"] < 180
            if (hb or cq) and not busy:
                self.relay_send({"t": "heard", "call": frm, "snr": snr, "ms": int(now * 1000)})
        if not d["to"].startswith("@") and is_callsign(d["to"]):
            ended = bool(re.search(r"\b(73|SK)\b", d["extra"].upper())) or cmd in ("73", "SK")
            self.qso[frm] = {"with": d["to"], "t": now, "ended": ended}
            self.qso[d["to"]] = {"with": frm, "t": now, "ended": ended}

    async def client_relay(self, ev: dict) -> bool:
        """A client's chat, mail or 'someone is here'."""
        t = ev.get("t")
        if t == "active":
            self.client_active()
            return True
        if t in ("chat", "mail"):
            self.client_active()
            return self.relay_send({"t": t, "to": str(ev.get("to", "")), "text": str(ev.get("text", ""))})
        return False
