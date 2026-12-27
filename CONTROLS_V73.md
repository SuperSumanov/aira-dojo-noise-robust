# v73 portable control checks

This review edition adds a standalone module, a test suite and this guide to the v61 baseline. The original workflow and its configuration remain unchanged. The checks require Python 3.12+ and the standard library. Run from the repository root.

```sh
python -B -m unittest -v test_controls_v73
```

| Function or type | What the example checks | What it assumes |
|---|---|---|
| `Receipt.margins` | Independent preparation and final-check clocks, strict expiry, minimum headroom, tighter outer bound | All timestamps belong to one clock pair. A trusted caller already verified identity and durability. |
| `Heartbeat` | Challenge, reply, order, generation and peer freshness. The last acknowledged challenge expires from its original start even with no outstanding request. | An authenticated transport delivers each frame to the right peer. A caller advances time before accepting a message. |
| `check_grant` | A grant cannot cross its original slot, a generation change or a freeze. | The host also tracks single consumption and revocation. |
| `write_ceiling` | Each writer and slot is unique. Total reservations fit the shared limit. | The limit and reservations must be independently enforced outside this module. |
| `audit_targets` | A valid, timely result must strictly improve on the incumbent. Keep earlier ties. Audit the parent and winner once per trial. | Scores are synthetic integers provided in arrival order. |

The timer has 180 seconds in total and must reserve 35 seconds before starting its final check. Starting that check at second 145 is too late. An operation already in its final phase cannot cross the first 35-second boundary. A later start in the preparation-only recovery branch requires entirely new checks. Production-quality integration would also require independent authorization, physical limits on every writer, orderly drain, liveness under stalls, and verifiable receipt storage.

These are standalone examples adapted from our v72 process-boundary work and v73 timing analysis. They demonstrate selected invariants on synthetic CPU inputs. The tests cover a previously missed stale renewal after an acknowledged challenge, and a grant incorrectly extended by a later slot. They do not exercise a live distributed transport, hardware, training, or end-to-end model quality. They exclude deployment scripts, access material, captured records and generated outputs. No other branch is required to use the examples.
