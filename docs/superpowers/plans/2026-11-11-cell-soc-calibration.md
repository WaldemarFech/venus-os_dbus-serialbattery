# Cell-based SoC calibration implementation plan

Owner request: direct implementation and live rollout, 11 November 2026.
Base: 017e403, deployed 2.0.20250729 with the existing persistence/CPU patch.
The earlier stabilization-first deferral in another chat is superseded by the
current explicit rollout instruction. Preserve the existing reactive aggregator
release, charge voltage/current protections and all unrelated owner settings.

## Design

The published calculated SoC remains a coulomb counter between observed anchors.
Opt in through SOC_TOP_CELL_CALIBRATION with a separate 3.500V top-cell target.
One fresh complete pack sample reaching that target with unequal cells anchors
99%. A top sample with maximum at target and every cell within strictly less
than 0.010V of it satisfies the owner's balanced-top alternative and anchors
100%. A balanced low-voltage pack and a high summed voltage alone cannot anchor
100%. This does not change the existing 3.55V safety/CVL configuration.

Only complete valid cell voltages from the current successful JK serial poll
qualify. Parser-retained old values, missing/zero/nonfinite cells and discharge
are not charging evidence. The feature defaults off. The three opt-in profiles
run JK parsers; an unsupported driver explicitly opted in cannot acquire a new
100% without cell proof. Hockenheim's independent SmartShunt is untouched.

A per-charge-cycle armed/upper/full state suppresses repeated recalibration;
fresh low-voltage discharge of one percentage point rearms the next cycle
(upper99 ->98; full100 ->99), while preserving tiny discharge resolution.
Persist SoC and state as a versioned JSON checkpoint, explicitly including 99->100
one-percentage-point transition. Preserve the hourly persistence throttle rather
than reintroducing per-poll flash writes. Automatic legacy Float paths cannot
bypass the new cell gate when this feature is enabled.

## Tasks

1. Inventory current driver hashes, per-site D-Bus identity, active JK ports,
   effective SoC settings and CPU/poll intervals. Completed by independent reader.
2. Add failing real-method tests for both anchors, strict balance boundary,
   low/invalid/stale cells, discharge/rearm, restart and persistence failure/retry.
3. Implement the bounded driver change and version marker; preserve feature-off
   behavior, raw SocBms values and the existing persistence optimization.
4. Independently review the source and replay recorded high-cell evidence without
   device writes. Compare the patch with the deployed source baseline.
5. Stage a manifest-pinned payload; verify the actual D-Bus system Serial before
   modifying each of the three distinct Cerbos (all have hostname einstein).
6. Back up source/config locally, validate staged Python, replace explicit files,
   enable only the new feature/target, and set Hockenheim's poll interval to 5s
   matching the other sites. Restart only active JK services, one at a time.
7. Verify exact installed hashes, unchanged unrelated settings/aggregator and
   SmartShunt state, fresh pack receipts, SoC source, persistence and bounded CPU.
   Restore source/config on a failed installation check. No forced charging or
   manual SoC reset is part of deployment.

## Acceptance

Tests demonstrate the state machine and reboot persistence. Installed hashes,
live process identities and fresh D-Bus/MQTT receipts demonstrate rollout. A live
99/100 transition is accepted only if its fresh physical cell conditions occur;
an offline replay never substitutes for that physical observation.
