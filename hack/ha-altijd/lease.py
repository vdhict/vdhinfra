#!/usr/bin/env python3
"""The lock with an expiry: at most one Home Assistant may switch (card tsk-2026-12-21-122).

Pure: the caller hands in its own monotonic time and a store. Python 3.9 stdlib only.

One record on the NAS: owner, fence (goes up at every take), beat (goes up at every
renewal) and its lifetime. Nobody compares clocks between machines. The holder counts
from the moment BEFORE its last successful write and stops itself at stop_after_s. The
other side counts from the moment it first SAW the current record, and takes it only when
nothing changed for ttl_s + margin_s. A clock that is an hour off is harmless; only a
clock that runs faster or slower matters, that is max_drift.

Main has a second route for when the NAS is gone: a promise of the watcher that slim stays
off (Promise here, given out by watcher.py). Slim has no second route. The promise is asked
only when the NAS did not answer; a NAS that answers "taken" is never a reason to ask.

The owner in the record is an instance (role plus pod UID or boot id), never only a role:
a second main instance waits like anyone else (Argus B1, 21-12).

Clocks: `now` must keep running while a machine sleeps. In the Linux VM that is
CLOCK_BOOTTIME, not CLOCK_MONOTONIC, which stands still during a suspend and makes the
window after a thaw larger (step 2 measures it).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

MAIN, SLIM, FREE = "main", "slim", ""


class StoreError(Exception):
    """NAS not reachable, or the outcome of a write is not known. Never counts as success."""


class StoreRefused(StoreError):
    """The lock server itself answered 503: its state is refused to every client, so nobody can take the
    lock. No answer (timeout, lost route, refused connection) is not this: that depends on the path, and
    another pod may still reach the server."""


@dataclass(frozen=True)
class Record:
    owner: str
    fence: int
    beat: int
    ttl_s: float
    prev: str = ""   # set by release(): who held it. A main on a promise leaves no other trace.


class Store:
    """What the NAS adapter must offer. swap() must be atomic: write only if the record is still `old`."""

    def read(self) -> Optional[Record]:
        raise NotImplementedError

    def swap(self, old: Optional[Record], new: Record) -> bool:
        raise NotImplementedError


@dataclass(frozen=True)
class LeaseRules:
    ttl_s: float = 90
    margin_s: float = 30       # the other side waits this much longer
    stop_after_s: float = 45   # holder without a renewal starts to stop here
    kill_s: float = 20         # from the decision to stop until it really cannot switch any more
    tick_s: float = 10         # how often holder and guard look
    takeover_margin_s: float = 40   # on top of the longest promise, see takeover_wait_s
    max_drift: float = 0.02    # how much faster or slower a clock may run than real time

    def __post_init__(self):
        if min(self.ttl_s, self.margin_s, self.stop_after_s, self.tick_s) <= 0 \
                or self.kill_s < 0 or not 0 <= self.max_drift < 1:
            raise ValueError("lease times must be positive")
        if self.latest_off_s() >= self.ttl_s / (1 + self.max_drift):
            raise ValueError("a holder would stop after its lease has run out")

    def latest_off_s(self) -> float:
        """Real seconds after the last renewal at which the slowest holder is off."""
        return (self.stop_after_s + self.tick_s) / (1 - self.max_drift) + self.kill_s

    def wait_s(self) -> float:
        return self.ttl_s + self.margin_s

    def takeover_wait_s(self) -> float:
        """A main that goes active (not an own continuous record) waits this long before it goes active: the
        longest promise (stop_after_s) plus a margin. The watcher stops promising the moment the
        record changes, so the other instance's last promise lapses within that time."""
        return self.stop_after_s + self.takeover_margin_s


@dataclass
class Lease:
    me: str
    rules: LeaseRules = field(default_factory=LeaseRules)
    fence: Optional[int] = None
    _renewed: Optional[float] = None
    _looked: bool = False
    _seen: Optional[Record] = None
    _seen_at: float = 0.0
    _active_at: Optional[float] = None   # takeover from another main: not active before this
    _lost: bool = False        # renew saw another owner and dropped: main must stop at once, no questions
    _stopped: bool = False     # release() ran: the record may still be ours, but main may run elsewhere
    nas_down: bool = False     # the last call met a StoreError (no answer), not a refusal

    def valid(self, now: float) -> bool:
        """May I switch and hold the HA address? A clock that went backwards means no."""
        return self.held(now) and (self._active_at is None or now >= self._active_at)

    def held(self, now: float) -> bool:
        """The record is mine and renewed in time, though a takeover wait may still run."""
        return self._renewed is not None and 0 <= now - self._renewed < self.rules.stop_after_s

    def observe(self, now: float, store: Store) -> Optional[Record]:
        """Call every tick, also without wanting the lock: the waiting time runs from here."""
        rec = store.read()
        if not self._looked or rec != self._seen or now < self._seen_at:
            self._looked, self._seen, self._seen_at = True, rec, now
        return rec

    def free(self, now: float, rec: Optional[Record]) -> bool:
        """Released, mine, or unchanged for the whole waiting time. A missing record is not free."""
        if rec is not None and (rec.owner == FREE
                                or (rec.owner == self.me and rec.fence == self.fence)):
            return True
        wait = max(self.rules.ttl_s, rec.ttl_s if rec else 0) + self.rules.margin_s
        return now - self._seen_at >= wait

    def acquire(self, now: float, store: Store) -> bool:
        """now: read the clock before the call, never after it."""
        self.nas_down = False
        try:
            rec = self.observe(now, store)
            if not self.free(now, rec):
                return False
            new = Record(self.me, (rec.fence if rec else 0) + 1, 0, self.rules.ttl_s)
            own = bool(rec and rec.owner == self.me)
            # an own record only counts as continuous while this instance did not stop since: after a stop
            # (also an unconfirmed one) main may have started elsewhere on a promise meanwhile
            # and only if this object knows that record (same fence): a new process with the same name does not
            continuous = own and not self._stopped and self.fence is not None and rec.fence == self.fence
            waits = self.me.startswith(MAIN) and not continuous
            if not store.swap(rec, new):
                return False
        except StoreError:
            self.nas_down = True
            return False
        self.fence, self._renewed, self._stopped, self._lost = new.fence, now, False, False
        if waits:   # every main activation except an own record: a main on a promise leaves no trace
            self._active_at = now + self.rules.takeover_wait_s()
        elif not own:
            self._active_at = None
        return True

    def renew(self, now: float, store: Store) -> bool:
        """False: not renewed. The holder goes on until valid() ends, unless the lock was taken."""
        self.nas_down = False
        if not self.held(now):
            return False
        try:
            rec = self.observe(now, store)
            if rec is None or rec.owner != self.me or rec.fence != self.fence:
                self.drop()  # somebody else has it: stop at once
                return False
            if not store.swap(rec, Record(self.me, rec.fence, rec.beat + 1, self.rules.ttl_s)):
                return False
        except StoreError:
            self.nas_down = True
            return False
        self._renewed = now
        return True

    def defer(self, now: float) -> None:
        """Hold the record but do not go active before a promise to another instance has lapsed."""
        self._active_at = now + self.rules.takeover_wait_s()

    def drop(self) -> None:
        self._lost = True
        self.fence = self._renewed = self._active_at = None

    def release(self, now: float, store: Store) -> bool:
        """Only after this side is measured off. Lets the other side start without waiting."""
        fence, self._renewed, self._stopped = self.fence, None, True   # off now; the fence is kept until the NAS confirms
        try:
            rec = self.observe(now, store)
            done = bool(rec and rec.owner == self.me and rec.fence == fence
                        and store.swap(rec, Record(FREE, rec.fence, rec.beat + 1, self.rules.ttl_s, self.me)))
        except StoreError:
            return False   # no answer: the record may still be ours, so this instance may retake it
        self.fence = self._active_at = None
        return done


@dataclass
class MainGuard:
    """Runs around main: starts it, stops it, and holds the HA address for it.

    `ask` puts the question to the watcher: True only when the watcher promises that slim
    stays off for wait_s(). No answer is False. It is asked only when the NAS gave no answer.
    `instance`: pod UID or boot id, so two main pods are two owners.
    """
    rules: LeaseRules = field(default_factory=LeaseRules)
    lease: Lease = None
    instance: str = ""
    _promised: Optional[float] = None

    def __post_init__(self):
        me = MAIN + ("/" + self.instance if self.instance else "")
        self.lease = self.lease or Lease(me, self.rules)

    def may_run(self, now: float) -> bool:
        return self._own_promise(now) or self.lease.valid(now)

    def _own_promise(self, now: float) -> bool:
        return self._promised is not None and 0 <= now - self._promised < self.rules.stop_after_s

    def _took(self, now: float, lapsed: bool, report: Callable[[], bool]) -> None:
        """The record was just written. Tell the watcher; after a lapse, wait out a promise to another.
        With a promise of its own this instance is the promised one. A report that fails never stops main."""
        mine = self._own_promise(now)
        try:
            other = bool(report())
        except Exception:
            other = False
        if other and lapsed and not mine:
            self.lease.defer(now)

    def start(self, now: float, store: Store, ask: Callable[[], bool],
              report: Callable[[], bool] = lambda: False) -> bool:
        lapsed = not self.lease.held(now)
        got = self.lease.acquire(now, store)
        if got:   # also during the takeover wait: the watcher must stop promising others now
            self._took(now, lapsed, report)
        if not got and self.lease.nas_down and ask():
            self._promised = now
            self.lease._stopped = self.lease._lost = False   # running again by this instance's own start: its record is continuous
        return self.may_run(now)

    def keep(self, now: float, store: Store, ask: Callable[[], bool],
             report: Callable[[], bool] = lambda: False) -> bool:
        """Every tick while main runs. False: stop main now."""
        if self.lease.valid(now):
            self._promised = None   # a valid lease ends the promise: it must not outlive a lost lock
        if not self.may_run(now):
            return False
        lapsed = not self.lease.held(now)
        ok = self.lease.renew(now, store) if self.lease.valid(now) else self.lease.acquire(now, store)
        if ok:
            self._took(now, lapsed, report)
        if self.lease._lost:   # another main took the lock: stop at once, never ask the watcher
            self._promised = None
            return False
        # on a promise the watcher is asked again at every tick the lease is not valid, also with the NAS
        # back: acquire may still be waiting out a takeover wait, and the promise ends after 45 s. The
        # watcher reads the record itself and refuses when another main renewed it.
        on_promise = self._promised is not None
        if (not ok and self.lease.nas_down) or (on_promise and not self.lease.valid(now)):
            if ask():
                self._promised = now
            elif not self.lease.nas_down:
                self._promised = None   # the NAS answered, the lock is not ours and the watcher refuses
        return self.may_run(now)

    def stopped(self, now: float, store: Store) -> None:
        """Main is measured off."""
        self._promised = None
        self.lease._lost = False
        self.lease.release(now, store)


CAS_FLAG = "HA_ALTIJD_NAS_CAS"


def open_store(env, fallback: Optional[Store] = None) -> Optional[Store]:
    """The store the guard uses. The NAS adapter (nas_cas.py) only when HA_ALTIJD_NAS_CAS=1; then
    HA_ALTIJD_NAS_URL (https), HA_ALTIJD_NAS_CA and HA_ALTIJD_NAS_TOKEN_FILE are all required, otherwise
    `fallback`. Off by default: nothing reaches the NAS until step 4 turns the flag on. The token comes from a
    file, never from the environment, and is read at every call: the kubelet renews a pod token in place."""
    if env.get(CAS_FLAG) != "1":
        return fallback
    import nas_cas   # only when asked, so the guard has no network code in its default path
    path, ca = env["HA_ALTIJD_NAS_TOKEN_FILE"], env["HA_ALTIJD_NAS_CA"]

    def token():
        with open(path) as f:
            return f.read().strip()
    return nas_cas.CasStore(nas_cas.http_transport(env["HA_ALTIJD_NAS_URL"], token, cafile=ca))
