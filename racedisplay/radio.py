import collections
import logging
import queue
import threading
import time

import pygame
import requests

from .data import CACHE
from .race import as_list, colour

log = logging.getLogger("radio")

STATIC = "https://livetiming.formula1.com/static/"
HEADERS = {"User-Agent": "pi-race-display/1.1"}
DIR = CACHE / "radio"
MAX_LATE = 120


class Radio:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.ok = self._mixer()
        self.seen = set()
        self.primed = False
        self.ready = collections.deque()
        self.current = None
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.gen = 0
        if self.ok:
            DIR.mkdir(parents=True, exist_ok=True)
            self._clean()
            threading.Thread(target=self._fetch, daemon=True).start()

    @staticmethod
    def _mixer():
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            return True
        except pygame.error as e:
            log.warning("no audio output, team radio disabled: %s", e)
            return False

    def _clean(self):
        for f in DIR.glob("*.mp3"):
            try:
                f.unlink()
            except OSError:
                pass

    def reset(self):
        self.stop()
        with self.lock:
            self.gen += 1
            self.ready.clear()
        self.seen.clear()
        self.primed = False
        if self.ok:
            self._clean()

    def set_enabled(self, on):
        self.enabled = on
        if not on:
            self.stop()
            with self.lock:
                self.gen += 1
                self.ready.clear()

    def stop(self):
        if self.current:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
            except pygame.error:
                pass
            self._remove(self.current["file"])
            self.current = None

    @staticmethod
    def _remove(path):
        try:
            path.unlink()
        except OSError:
            pass

    def update(self, state):
        base = (state.get("SessionInfo") or {}).get("Path")
        caps = [c for c in as_list((state.get("TeamRadio") or {}).get("Captures"))
                if isinstance(c, dict) and c.get("Path")]
        new = [c for c in caps if c["Path"] not in self.seen]
        self.seen.update(c["Path"] for c in new)
        if not self.primed:
            self.primed = True
            return
        if not (self.ok and self.enabled and base):
            return
        dl = state.get("DriverList") or {}
        for c in new:
            num = str(c.get("RacingNumber", ""))
            d = dl.get(num) if isinstance(dl.get(num), dict) else {}
            self.jobs.put((self.gen, {"url": STATIC + base + c["Path"], "tla": d.get("Tla") or num,
                                      "colour": colour(d.get("TeamColour")), "at": time.monotonic()}))

    def _fetch(self):
        while True:
            gen, clip = self.jobs.get()
            if gen != self.gen or time.monotonic() - clip["at"] > MAX_LATE:
                continue
            path = DIR / clip["url"].rsplit("/", 1)[-1]
            try:
                r = requests.get(clip["url"], headers=HEADERS, timeout=15)
                r.raise_for_status()
                path.write_bytes(r.content)
            except (requests.RequestException, OSError) as e:
                log.warning("radio clip not fetched: %s", e)
                continue
            clip["file"] = path
            with self.lock:
                if gen == self.gen:
                    self.ready.append(clip)
                    continue
            self._remove(path)

    def tick(self):
        if not self.ok:
            return
        if self.current and not pygame.mixer.music.get_busy():
            self.stop()
        if self.current or not self.enabled:
            return
        with self.lock:
            clip = self.ready.popleft() if self.ready else None
        if clip is None:
            return
        if time.monotonic() - clip["at"] > MAX_LATE:
            self._remove(clip["file"])
            return
        try:
            pygame.mixer.music.load(str(clip["file"]))
            pygame.mixer.music.play()
        except pygame.error as e:
            log.warning("radio clip not played: %s", e)
            self._remove(clip["file"])
            return
        clip["start"] = time.monotonic()
        self.current = clip
        log.info("team radio: %s", clip["tla"])

    def elapsed(self):
        return int(time.monotonic() - self.current["start"]) if self.current else 0
