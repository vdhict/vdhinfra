#!/usr/bin/env python3
"""Watcher decision logic for the always-on slim Home Assistant (card tsk-2026-12-21-122).

Pure: no network, no files, no clock of its own. The caller hands every tick a
monotonic time, the local wall time and a Probes snapshot; the watcher returns the
actions to carry out. Python 3.9 stdlib only. Adapters for HA, the cluster and the
VM come in later steps.

Words
  main   the full Home Assistant in the cluster
  slim   the reduced Home Assistant in the VM
  proof  evidence that main is off (see proof_main_off)

Every probe has three outcomes. UNKNOWN (the probe itself failed) never counts as
proof, never as healthy, and never as "slim is stopped".

Slim starts only with proof that main is off AND with the lease (lease.py). The caller
owns the Lease object: every tick it renews the lease while slim runs, observes it
otherwise, and reports the outcome in Probes.lease. A separate guard beside slim stops it
when the lease ends, also when this watcher is dead.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Tuple

from lease import FREE, MAIN, LeaseRules, Record


class P(Enum):
    UP = "up"            # measured: answers, healthy, set
    DOWN = "down"        # measured: closed, silent, not set
    UNKNOWN = "unknown"  # the probe failed; proves nothing


class State(Enum):
    STANDBY = "standby"      # slim off, main in charge
    CLAIMING = "claiming"    # collecting proof that main is off
    ACTIVE = "active"        # slim in charge
    RETURNING = "returning"  # slim stopping or stopped, main starting


class Action(Enum):
    SCALE_MAIN_0 = "scale_main_0"
    SCALE_MAIN_1 = "scale_main_1"
    START_SLIM = "start_slim"
    STOP_SLIM = "stop_slim"
    ACQUIRE_LEASE = "acquire_lease"
    RELEASE_LEASE = "release_lease"
    CLAIM_ADDRESS = "claim_address"  # the shared HA address belongs to the lease
    DROP_ADDRESS = "drop_address"
    NOTIFY = "notify"


class Answer(Enum):
    """What main gets when it asks the watcher at its start."""
    GO = "go"
    WAIT = "wait"
    SILENT = "silent"  # no answer at all (filled in by the asking side)


NODES = 6


@dataclass(frozen=True)
class Probes:
    """One snapshot. The default of every field is UNKNOWN on purpose."""
    # Port of main on its OWN address, never the shared HA address: slim can hold that one.
    main_port: P = P.UNKNOWN
    main_heartbeat: P = P.UNKNOWN      # UP fresh, DOWN measured stale
    router: P = P.UNKNOWN
    hue: P = P.UNKNOWN
    nas: P = P.UNKNOWN
    maintenance: P = P.UNKNOWN         # DOWN: measured, flag not set
    cluster_api: P = P.UNKNOWN
    main_scaled_0: P = P.UNKNOWN       # UP: replicas 0 AND no pod object left, also not Terminating
    nodes: Tuple[P, ...] = (P.UNKNOWN,) * NODES
    ceph: P = P.UNKNOWN
    slim: P = P.UNKNOWN                # UP running, DOWN measured stopped
    lease: P = P.UNKNOWN               # UP: slim holds a valid lease now
    # UP: the API shows a main pod Running, not yet Ready, younger than boot + wait_s + takeover_wait_s
    # (MAIN_BOOT_S + 120 + 85 s). Its guard waits out the lock of a lost pod (wait_s) and then the
    # takeover wait before it opens its port (Argus B1, V5); that is a start, not a dead main. The age
    # is that of the pod object (metadata.creationTimestamp), see main_starting_probe(), never the
    # time the watcher first saw the pod: a restarted watcher must not open a fresh window.
    main_starting: P = P.UNKNOWN
    # The watcher's own read of the lock record, with its own NAS view. lease_rec_read UP: lease_rec
    # is what it read (None: no record). DOWN only for lease.StoreRefused (the server answered 503): nobody
    # can write. UNKNOWN for everything else, a refused connection too.
    lease_rec_read: P = P.UNKNOWN
    lease_rec: Optional[Record] = None


@dataclass(frozen=True)
class Rules:
    dead_s: float = 180            # main dead this long before a takeover
    net_loss_s: float = 30         # stop slim after this; plus one tick it stays below 60
    return_hour: int = 4
    return_window_min: int = 30    # cluster must be healthy at 04:00 or shortly after
    return_fail_s: float = 600
    notify_blocked_s: float = 300  # say it when a takeover stays blocked
    lease: LeaseRules = field(default_factory=LeaseRules)


@dataclass
class Memory:
    """What must survive a restart of the watcher. The caller stores it."""
    last_return_night: Optional[str] = None
    owes_scale_up: bool = False    # we put main on 0 and did not put it back yet


MAIN_BOOT_S = 60   # a main process needs about this long from start to an open port


def main_starting_probe(created_at: Optional[float], now: float, running: bool, ready: bool,
                        rules: Rules = Rules(), slack: float = 0) -> P:
    """The probe main_starting from the main pod object. created_at is the pod's creationTimestamp
    as epoch seconds (None: not known, UNKNOWN), now the same clock. The window is boot + wait_s +
    takeover_wait_s: a new pod waits out the old lock, then the promise of the lost main."""
    if created_at is None:
        return P.UNKNOWN
    window = MAIN_BOOT_S + rules.lease.wait_s() + rules.lease.takeover_wait_s() + slack
    return P.UP if running and not ready and now - created_at < window else P.DOWN


def main_healthy(p: Probes) -> bool:
    return p.main_port is P.UP and p.main_heartbeat is P.UP


def main_dead(p: Probes) -> bool:
    """Reason to start looking, not proof. Unknown is not dead."""
    return (p.main_port is P.DOWN or p.main_heartbeat is P.DOWN) and p.main_starting is not P.UP


def vm_sees_home(p: Probes) -> bool:
    return p.router is P.UP and p.hue is P.UP and p.nas is P.UP


def network_lost(p: Probes) -> bool:
    """One silent device is not a lost network. Unknown counts against slim here."""
    return p.router is not P.UP or (p.hue is not P.UP and p.nas is not P.UP)


def proof_main_off(p: Probes) -> bool:
    if p.main_port is not P.DOWN:
        return False
    if p.cluster_api is P.UP:
        return p.main_scaled_0 is P.UP
    if p.cluster_api is not P.DOWN:
        return False
    return len(p.nodes) == NODES and all(n is P.DOWN for n in p.nodes)


def main_may_ask_for_lease(answer: Answer) -> bool:
    """Main's first question at a start. Silence is no permission: main still needs the lease."""
    return answer is not Answer.WAIT


@dataclass
class Watcher:
    rules: Rules = field(default_factory=Rules)
    memory: Memory = field(default_factory=Memory)
    state: State = State.STANDBY
    # The last slim probe; UNKNOWN after a (re)start, so main waits until it is measured.
    _slim: P = P.UNKNOWN
    _leased: P = P.UNKNOWN
    _dead_since: Optional[float] = None
    _net_bad_since: Optional[float] = None
    _claim_since: Optional[float] = None
    _return_since: Optional[float] = None
    _main_up_since: Optional[float] = None  # when main was released during a return
    # Slim stays off until then. None: just restarted, promises of before are unknown.
    _promised_until: Optional[float] = 0.0
    # The main instance that holds the promise. "?" after a restart: whom it promised is unknown.
    _promised_to: Optional[str] = None
    # The watcher's own view of the lock: last record read, when it first saw that version,
    # and whether the last read worked. Same rule as Lease.observe: the clock runs from the change.
    _rec_ok: bool = False
    _refused: bool = False   # the server itself refused this tick (StoreRefused): nobody can take the lock
    _nas: P = P.UNKNOWN
    _rec: Optional[Record] = None
    _rec_at: Optional[float] = None   # None: the record was never read
    # Blind: the last tick could not see its own network (router not UP), so it read nothing. The record
    # it remembers is old and says nothing about the time since. No promise until it read the record
    # on two ticks in a row after that (README, seed 1000880). A NAS that fails while the router is UP
    # is not blindness: main goes on (AGR-142). Known and chosen (Argus V2): that last case also lifts a
    # blindness that began a tick earlier without a read, so after a router blip with the NAS still gone
    # the remembered record counts again. Stricter would stop main in every NAS outage that follows a
    # router blip; README, "Triple fault".
    _blind: bool = False
    _reads: int = 0
    # When each main instance last told the watcher that it renewed the lock (hold_report). This reaches a
    # watcher that cannot read the NAS itself (triple fault).
    _holders: Dict[str, float] = field(default_factory=dict)
    _manual: bool = False
    _told: Dict[str, bool] = field(default_factory=dict)

    # persistence ------------------------------------------------------------
    def snapshot(self) -> dict:
        return asdict(self.memory)

    @classmethod
    def restore(cls, data: dict, rules: Rules = Rules()) -> "Watcher":
        """Always restarts in STANDBY: a slim found running is stopped, then proof starts over."""
        return cls(rules=rules, memory=Memory(**data), _promised_until=None,
                   _promised_to="?")

    # main's question ----------------------------------------------------------
    def answer_main_start(self) -> Answer:
        if self._slim is not P.DOWN or self.state in (State.CLAIMING, State.ACTIVE):
            return Answer.WAIT
        if self.state is State.RETURNING and self._main_up_since is None:
            return Answer.WAIT
        return Answer.GO

    def promise_to_main(self, now: float, instance: str = "") -> bool:
        """Main asks this when it cannot use the NAS. True: slim stays off for wait_s from now.

        One main instance at a time (Argus B1): while a promise to another instance, or to an
        unknown one after a restart, still runs, a second instance gets no.
        """
        if self.answer_main_start() is not Answer.GO:
            return False
        if self._leased is not P.DOWN:
            return False   # slim holds a valid lease, or unknown: no promise
        if self._promised_to == instance and self._nas is P.UP and not self._rec_ok and not self._refused:
            return False   # the NAS answers but the record was not read this tick: a renewal needs a fresh read
        if self._other_main_renewed(now, instance):
            return False   # another main instance holds the lock and renews it: no promise
        if self._promised_to not in (None, instance) and (
                self._promised_until is None or now < self._promised_until):
            return False
        self._promised_until, self._promised_to = now + self.rules.lease.wait_s(), instance
        return True

    def hold_report(self, now: float, instance: str) -> bool:
        """A main guard says: I renewed the lock just now. No promise to another instance for wait_s.
        True: another instance, or after a restart an unknown one, holds a promise that may still run."""
        self._holders[instance] = now
        return (self._promised_to not in (None, instance)
                and self._promised_until is not None and now < self._promised_until)

    def _other_main_renewed(self, now: float, instance: str) -> bool:
        """The watcher read the lock itself and another main instance changed it within wait_s.

        The last record that was read counts, also when the NAS is gone now: the other instance
        then still runs for up to stop_after_s. A watcher that never read the lock (restart) does not
        refuse, so a NAS outage does not stop main (AGR-142). Residual risk: README, triple fault.
        """
        wait = self.rules.lease.wait_s()
        if any(i != instance and 0 <= now - t < wait for i, t in self._holders.items()):
            return True    # another main said itself that it holds the lock
        rec = self._rec
        if self._blind and self._reads < 2:
            return True    # blind a moment ago: the remembered record proves nothing
        if rec is None or not rec.owner.startswith(MAIN) or rec.owner == instance:
            return False
        return self._rec_at is not None and 0 <= now - self._rec_at < self.rules.lease.wait_s()

    # tick -----------------------------------------------------------------------
    def tick(self, now: float, local: datetime, p: Probes, *, takeover: bool = False,
             give_back: bool = False) -> List[Tuple[Action, str]]:
        """takeover / give_back: the team asks for it. Skips timers, never the proof."""
        self._slim, self._leased = p.slim, p.lease
        self._nas = p.nas
        self._rec_ok = p.lease_rec_read is P.UP
        self._refused = p.lease_rec_read is P.DOWN
        if self._rec_ok:
            self._reads += 1
            if self._reads >= 2:
                self._blind = False
        elif p.router is not P.UP:
            self._blind, self._reads = True, 0
        else:
            self._blind, self._reads = False, 0   # the network is fine, the NAS is not: no blindness
        if self._rec_ok and (p.lease_rec != self._rec or self._rec_at is None or now < self._rec_at):
            self._rec, self._rec_at = p.lease_rec, now
        if self._rec_ok and p.lease_rec is not None and p.lease_rec.owner == FREE:
            self._holders.pop(p.lease_rec.prev, None)   # released, so measured off: its report no longer counts
        if self._promised_until is None:
            self._promised_until = now + self.rules.lease.wait_s()
        self._dead_since = (self._dead_since if self._dead_since is not None else now) \
            if main_dead(p) else None
        self._net_bad_since = (self._net_bad_since if self._net_bad_since is not None else now) \
            if network_lost(p) else None
        out: List[Tuple[Action, str]] = []
        {State.STANDBY: self._standby, State.CLAIMING: self._claiming,
         State.ACTIVE: self._active, State.RETURNING: self._returning}[self.state](
            now, local, p, takeover, give_back, out)
        return out

    def _tell(self, out, key: str, text: str) -> None:
        if not self._told.get(key):
            self._told[key] = True
            out.append((Action.NOTIFY, text))

    @staticmethod
    def _stop(out, why: str) -> None:
        out.append((Action.DROP_ADDRESS, why))
        out.append((Action.STOP_SLIM, why))

    @staticmethod
    def _release(out, p: Probes) -> None:
        if p.lease is P.UP:
            out.append((Action.RELEASE_LEASE, "slim is measured off"))

    def _enter(self, state: State) -> None:
        self.state = state
        self._claim_since = self._return_since = self._main_up_since = None
        self._manual = False
        self._told = {}

    def _standby(self, now, local, p, takeover, give_back, out) -> None:
        if p.slim is not P.DOWN:
            self._stop(out, "slim must be off in standby")
            return
        if main_healthy(p) and not takeover:
            self.memory.owes_scale_up = False
            self._told = {}
            self._release(out, p)
            return
        dead_long = self._dead_since is not None and now - self._dead_since >= self.rules.dead_s
        if not (dead_long or takeover):
            self._release(out, p)
            return
        if not vm_sees_home(p) or p.maintenance is not P.DOWN:
            why = ("maintenance flag set or unreadable" if vm_sees_home(p)
                   else "VM does not see router, Hue and NAS")
            self._release(out, p)
            self._tell(out, "blocked:" + why, "main is dead, no takeover: " + why)
            if self.memory.owes_scale_up and p.cluster_api is P.UP:
                out.append((Action.SCALE_MAIN_1, "we put main on 0 and cannot take over"))
                self.memory.owes_scale_up = False
            return
        self._enter(State.CLAIMING)
        self._claim_since, self._manual = now, takeover
        self._claiming(now, local, p, False, False, out)

    def _claiming(self, now, local, p, takeover, give_back, out) -> None:
        cancelled = (p.maintenance is P.UP or give_back
                     or (main_healthy(p) and not self._manual)
                     # main must not stay on 0 behind a claim that cannot succeed
                     or (not vm_sees_home(p) and now - self._claim_since >= self.rules.notify_blocked_s))
        if cancelled:
            if self.memory.owes_scale_up:
                if p.cluster_api is not P.UP:
                    return  # keep the claim until main can be put back
                out.append((Action.SCALE_MAIN_1, "takeover cancelled, main back"))
                self.memory.owes_scale_up = False
            self._release(out, p)
            out.append((Action.NOTIFY, "takeover cancelled"))
            self._enter(State.STANDBY)
            return
        if p.slim is not P.DOWN:
            self._stop(out, "slim must be off before proof")
            return
        if vm_sees_home(p) and p.maintenance is P.DOWN:
            if proof_main_off(p) and now >= self._promised_until:
                if p.lease is P.UP:
                    self._enter(State.ACTIVE)
                    out.append((Action.START_SLIM, "proof that main is off, and the lease"))
                    out.append((Action.CLAIM_ADDRESS, "slim holds the lease"))
                    out.append((Action.NOTIFY, "slim HA took over"))
                    return
                out.append((Action.ACQUIRE_LEASE, "proof that main is off"))
            if p.cluster_api is P.UP and p.main_scaled_0 is not P.UP:
                self.memory.owes_scale_up = True
                out.append((Action.SCALE_MAIN_0, "takeover: main must be off"))
        if now - self._claim_since >= self.rules.notify_blocked_s:
            self._tell(out, "noproof", "main is dead but there is no proof that it is off, no takeover")

    def _active(self, now, local, p, takeover, give_back, out) -> None:
        if p.main_port is P.UP:
            self._stop(out, "main answers, slim yields")
            out.append((Action.NOTIFY, "main HA answered while slim was active, slim stopped"))
            self._enter(State.STANDBY)
            return
        if self._net_bad_since is not None and now - self._net_bad_since >= self.rules.net_loss_s:
            self._stop(out, "VM lost the network")
            self._enter(State.STANDBY)
            return
        if p.lease is not P.UP:
            self._stop(out, "slim has no valid lease")
            out.append((Action.NOTIFY, "slim lost the lease and stopped"))
            self._enter(State.STANDBY)
            return
        healthy = p.cluster_api is P.UP and p.ceph is P.UP and all(n is P.UP for n in p.nodes)
        start = local.replace(hour=self.rules.return_hour, minute=0, second=0, microsecond=0)
        in_window = 0 <= (local - start).total_seconds() < self.rules.return_window_min * 60
        night = local.date().isoformat()
        auto = in_window and healthy and self.memory.last_return_night != night
        if auto or (give_back and p.cluster_api is P.UP):
            if auto:
                self.memory.last_return_night = night
            self._enter(State.RETURNING)
            self._return_since = now
            self._stop(out, "return to main")
            return
        if p.slim is P.DOWN:
            # Crashed, or the VM came back. Never restart on old proof.
            out.append((Action.NOTIFY, "slim HA is not running, proof starts over"))
            self._enter(State.STANDBY)

    def _returning(self, now, local, p, takeover, give_back, out) -> None:
        if self._main_up_since is None:
            if p.slim is not P.DOWN:
                self._stop(out, "return to main")
                if now - self._return_since >= self.rules.notify_blocked_s:
                    self._tell(out, "nostop", "slim HA does not stop, main is not started")
                return
            self._main_up_since = now
            self.memory.owes_scale_up = False
            self._release(out, p)
            out.append((Action.SCALE_MAIN_1, "slim is measured off"))
            return
        if main_healthy(p):
            out.append((Action.NOTIFY, "main HA is back"))
            self._enter(State.STANDBY)
            return
        if now - self._main_up_since >= self.rules.return_fail_s:
            out.append((Action.NOTIFY, "main HA did not start in 10 minutes, slim takes over again"))
            self._enter(State.CLAIMING)
            self._claim_since = now
            self._claiming(now, local, p, False, False, out)
        elif p.cluster_api is P.UP and p.main_scaled_0 is P.UP:
            out.append((Action.SCALE_MAIN_1, "main still on 0"))
