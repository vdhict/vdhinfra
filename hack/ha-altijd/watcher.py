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

Rules marked PROPOSAL are not in the approved design and are off by default; they
close the gaps that the simulator found (README, "Design gaps").
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Tuple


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
    nas_main_mark: P = P.UNKNOWN       # PROPOSAL 3: mark of main on the NAS, UP fresh, DOWN stale


@dataclass(frozen=True)
class Rules:
    dead_s: float = 180            # main dead this long before a takeover
    net_loss_s: float = 30         # stop slim after this; plus one tick it stays below 60
    return_hour: int = 4
    return_window_min: int = 30    # cluster must be healthy at 04:00 or shortly after
    return_fail_s: float = 600
    notify_blocked_s: float = 300  # say it when a takeover stays blocked
    # PROPOSAL 3, off by default: with a silent cluster also require a stale mark on the NAS.
    nas_mark: bool = False


@dataclass
class Memory:
    """What must survive a restart of the watcher. The caller stores it."""
    last_return_night: Optional[str] = None
    owes_scale_up: bool = False    # we put main on 0 and did not put it back yet


def main_healthy(p: Probes) -> bool:
    return p.main_port is P.UP and p.main_heartbeat is P.UP


def main_dead(p: Probes) -> bool:
    """Reason to start looking, not proof. Unknown is not dead."""
    return p.main_port is P.DOWN or p.main_heartbeat is P.DOWN


def vm_sees_home(p: Probes) -> bool:
    return p.router is P.UP and p.hue is P.UP and p.nas is P.UP


def network_lost(p: Probes) -> bool:
    """One silent device is not a lost network. Unknown counts against slim here."""
    return p.router is not P.UP or (p.hue is not P.UP and p.nas is not P.UP)


def proof_main_off(p: Probes, rules: Rules = Rules()) -> bool:
    if p.main_port is not P.DOWN:
        return False
    if p.cluster_api is P.UP:
        return p.main_scaled_0 is P.UP
    if p.cluster_api is not P.DOWN:
        return False
    silent = len(p.nodes) == NODES and all(n is P.DOWN for n in p.nodes)
    if rules.nas_mark:
        return silent and p.nas_main_mark is P.DOWN
    return silent


def main_start_decision(answer: Answer, silent_for: float = 0.0, slim_mark: P = P.UNKNOWN,
                        silence_s: float = 0.0, sees_router: P = P.UP) -> bool:
    """Main's side of the lock: True means start now.

    As designed: GO starts, WAIT waits, SILENT starts at once.
    PROPOSAL 1: silence_s > 0 starts only after that much unbroken silence, and
    silence counts only while main's own node sees the router (sees_router).
    PROPOSAL 3: a fresh mark of slim on the NAS (slim_mark UP) means wait. The caller
    writes main's own mark from the first silent question on, before it starts: else
    both sides can decide in the same tick.
    """
    if answer is Answer.GO:
        return True
    if answer is Answer.WAIT:
        return False
    if silence_s > 0 and sees_router is not P.UP:
        return False
    return slim_mark is not P.UP and silent_for >= silence_s


@dataclass
class Watcher:
    rules: Rules = field(default_factory=Rules)
    memory: Memory = field(default_factory=Memory)
    state: State = State.STANDBY
    # The last slim probe; UNKNOWN after a (re)start, so main waits until it is measured.
    _slim: P = P.UNKNOWN
    _dead_since: Optional[float] = None
    _net_bad_since: Optional[float] = None
    _claim_since: Optional[float] = None
    _return_since: Optional[float] = None
    _main_up_since: Optional[float] = None  # when main was released during a return
    _manual: bool = False
    _told: Dict[str, bool] = field(default_factory=dict)

    # persistence ------------------------------------------------------------
    def snapshot(self) -> dict:
        return asdict(self.memory)

    @classmethod
    def restore(cls, data: dict, rules: Rules = Rules()) -> "Watcher":
        """Always restarts in STANDBY: a slim found running is stopped, then proof starts over."""
        return cls(rules=rules, memory=Memory(**data))

    # main's question ----------------------------------------------------------
    def answer_main_start(self) -> Answer:
        if self._slim is not P.DOWN or self.state in (State.CLAIMING, State.ACTIVE):
            return Answer.WAIT
        if self.state is State.RETURNING and self._main_up_since is None:
            return Answer.WAIT
        return Answer.GO

    # tick -----------------------------------------------------------------------
    def tick(self, now: float, local: datetime, p: Probes, *, takeover: bool = False,
             give_back: bool = False) -> List[Tuple[Action, str]]:
        """takeover / give_back: the team asks for it. Skips timers, never the proof."""
        self._slim = p.slim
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

    def _enter(self, state: State) -> None:
        self.state = state
        self._claim_since = self._return_since = self._main_up_since = None
        self._manual = False
        self._told = {}

    def _standby(self, now, local, p, takeover, give_back, out) -> None:
        if p.slim is not P.DOWN:
            out.append((Action.STOP_SLIM, "slim must be off in standby"))
            return
        if main_healthy(p) and not takeover:
            self.memory.owes_scale_up = False
            self._told = {}
            return
        dead_long = self._dead_since is not None and now - self._dead_since >= self.rules.dead_s
        if not (dead_long or takeover):
            return
        if not vm_sees_home(p) or p.maintenance is not P.DOWN:
            why = ("maintenance flag set or unreadable" if vm_sees_home(p)
                   else "VM does not see router, Hue and NAS")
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
                     or (main_healthy(p) and not self._manual))
        if cancelled:
            if self.memory.owes_scale_up:
                if p.cluster_api is not P.UP:
                    return  # keep the claim until main can be put back
                out.append((Action.SCALE_MAIN_1, "takeover cancelled, main back"))
                self.memory.owes_scale_up = False
            out.append((Action.NOTIFY, "takeover cancelled"))
            self._enter(State.STANDBY)
            return
        if p.slim is not P.DOWN:
            out.append((Action.STOP_SLIM, "slim must be off before proof"))
            return
        if vm_sees_home(p) and p.maintenance is P.DOWN:
            if proof_main_off(p, self.rules):
                self._enter(State.ACTIVE)
                out.append((Action.START_SLIM, "proof that main is off"))
                out.append((Action.NOTIFY, "slim HA took over"))
                return
            if p.cluster_api is P.UP and p.main_scaled_0 is not P.UP:
                self.memory.owes_scale_up = True
                out.append((Action.SCALE_MAIN_0, "takeover: main must be off"))
        if now - self._claim_since >= self.rules.notify_blocked_s:
            self._tell(out, "noproof", "main is dead but there is no proof that it is off, no takeover")

    def _active(self, now, local, p, takeover, give_back, out) -> None:
        if p.main_port is P.UP:
            out.append((Action.STOP_SLIM, "main answers, slim yields"))
            out.append((Action.NOTIFY, "main HA answered while slim was active, slim stopped"))
            self._enter(State.STANDBY)
            return
        if self._net_bad_since is not None and now - self._net_bad_since >= self.rules.net_loss_s:
            out.append((Action.STOP_SLIM, "VM lost the network"))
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
            out.append((Action.STOP_SLIM, "return to main"))
            return
        if p.slim is P.DOWN:
            # Crashed, or the VM came back. Never restart on old proof.
            out.append((Action.NOTIFY, "slim HA is not running, proof starts over"))
            self._enter(State.STANDBY)

    def _returning(self, now, local, p, takeover, give_back, out) -> None:
        if self._main_up_since is None:
            if p.slim is not P.DOWN:
                out.append((Action.STOP_SLIM, "return to main"))
                if now - self._return_since >= self.rules.notify_blocked_s:
                    self._tell(out, "nostop", "slim HA does not stop, main is not started")
                return
            self._main_up_since = now
            self.memory.owes_scale_up = False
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
