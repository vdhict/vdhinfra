# 0010: HA plans appliance starts inside a fixed safety envelope; the dishwasher keeps its own timer

Status: proposed
Date: 2026-10-06
Decision-makers: user (via myPKA orchestrator), infra-ops, ha-engineer, design-engineer
Design: `docs/design/witgoed-slim-starten.md` (chg-2026-10-06-003); implementation chg-2026-10-06-001

## Context

The owner wants the dishwasher (Siemens, Home Connect), washing machine and dryer (Samsung, SmartThings) to start at the cheapest or sunniest moment after a person arms them. Each appliance has a deadline and a maximum wait, and there is a party or backlog override. Notices go to Sonos.

The two platforms are not symmetric. The dishwasher accepts a machine-held `start_in_relative`. The Samsung machines expose only `run`, with no delay, programme or door entity. None of the three exposes the programme duration before start. Home Connect's own smartStart has no deadline and no hygiene cap, and HA cannot see it.

Two absolutes bind the design:

- no sound between 23:00 and 07:00, which includes the machines' end beep, and HA cannot mute it;
- the plugs must not be switched while a programme runs (memory `shelly-reboot-permission` precedent).

There is also no leak sensor near the washer or dryer.

## Decision

HA is the only planner, and Home Connect smartStart is switched off. Every start HA chooses must fit a **fixed safety envelope**, and no mode (Slim, Direct, Spoed, Goedkoopste) can relax it:

- the washer and dryer run only 07:00 to 22:00;
- no dishwasher programme that HA schedules may end between 23:00 and 07:00;
- HA never references the plug switches, the stop or pause controls, or the child lock;
- one script with a night guard as its first step sends every announcement.

Inside the envelope, a shared planner script picks the cheapest start on a 15-minute grid from hourly Zonneplan prices, weighted by Forecast.Solar coverage. How the start is executed depends on the appliance:

- the **dishwasher** gets a machine-held `start_in_relative`;
- the **washer and dryer** get an HA-held timer persisted in restored helpers. They run in advisory mode until the measured remote-start flag lifetime and one supervised start each prove the path.

## Consequences

- Enables: one planner for three appliances. The dishwasher plan survives an outage of HA, the cluster or the cloud. Night silence is guaranteed by design rather than by luck. There is no dependency on the EV package.
- Constrains: the owner's "done by 06:30" and "run at 01:00 with a backlog" are not possible until the machines' end beep is switched off by hand. Duration is a helper estimate, so price optimisation is approximate. The margin is applied in the safe direction, which costs some price precision. Washer and dryer auto-start are not live before the Friday 2026-10-09 review.
- Owes: the owner's answers to the six questions; separate changes for the FGWP-102 Always-On lock and a leak sensor (Argus), and for cleaning up the dead `*_programma` template sensors; the SOMRIG button and Goedkoopste mode later.
- Revisit: if the HA integrations expose duration before start or a native Samsung delay-end; if the end beep is disabled on the machines; when salderen ends (2027) and the value of solar changes.

## Amendment 2026-12 (LocalThings)

Since chg-2026-12-14-004 the washing machine and dryer are controlled locally through the LocalThings custom integration (start button, Smart Control, machine status). The cloud SmartThings integration froze on 2026-12-15 and is being removed from HA (chg-2026-12-16-024, chg-2026-12-17-003). Read "SmartThings" in the context above as the historical platform; the planner, kiosk cards and notices now read LocalThings only.

## Related

- Changes: chg-2026-10-06-001 (build), chg-2026-10-06-003 (this design), chg-2026-10-05-029 (EV package: price parsing, `recorder.get_statistics`), chg-2026-10-05-020 (hass on envoy-internal), chg-2026-08-30-005 (old notify automations disabled)
- Evidence: `ops/evidence/chg-2026-10-06-001/signals.txt`
- Memory: `ha-condition-fallthrough`, `ha-context-unreliable-both-ways`, `ha-logbook-24h-truncation`, `energy-dashboard`, `shelly-reboot-permission`, `test-evidence-required`
- Spelregels absolute (no sound 23:00 to 07:00), AGR-074
