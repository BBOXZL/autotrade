# Production Evidence Record

Use this record before enabling production live automation. Keep the release in **NO-GO** until every gate below has current target-environment evidence, an owner, and a verification timestamp.

Do not paste live secrets into this file. Record where evidence is stored, who verified it, and the redacted output or artifact path.

## Release Identity

- Release candidate:
- Target environment:
- Target host:
- Database path:
- Evidence owner:
- Review date:
- Final decision: NO-GO

## Gate Checklist

| Gate | Required Evidence | Evidence Location | Owner | Verified At | Status |
| --- | --- | --- | --- | --- | --- |
| Secret deployment and redaction | Real Discord, Binance, AI, and Alertmanager receiver secrets are configured outside the repository; `/health`, `/api/ops/status`, `/metrics`, notifications, and dashboard snapshots remain redacted. |  |  |  | NO-GO |
| Discord notification delivery | Open, close, rejection, circuit-breaker, emergency-stop, Binance-error, and reconciliation-failure notifications reached the intended Discord operator channel. |  |  |  | NO-GO |
| Binance testnet soak | Binance testnet soak covered order execution, TP/SL placement, user-data stream attribution, scheduled fill attribution, account-position reconciliation, emergency stop, restart recovery, and no unresolved drift. |  |  |  | NO-GO |
| Alertmanager receiver | Rendered production Alertmanager config passed validation and delivered critical and warning alerts to the expected Discord receiver channels. |  |  |  | NO-GO |
| retry/backoff calibration | Binance signed-request, Discord webhook, and Binance user-data stream retry/backoff values were calibrated from soak evidence and written into the target `.env`. |  |  |  | NO-GO |
| production-host rollback drill | A production-host rollback drill created a fresh backup, verified the manifest, passed the dry-run rollback check, and recorded the exact backup path for emergency restore. |  |  |  | NO-GO |
| operator approval | The operator reviewed this evidence, confirmed no active circuit breakers or emergency stop state, and explicitly approved live automation. |  |  |  | NO-GO |

## Evidence Notes

### Discord notification delivery

- Test window:
- Notification event IDs:
- Redacted Discord channel evidence:
- Missing or delayed events:

### Binance testnet soak

- Soak window:
- Execution mode:
- Symbols exercised:
- Stream attribution evidence:
- Scheduled fill attribution evidence:
- Position reconciliation evidence:
- Emergency stop evidence:
- Restart recovery evidence:
- Unresolved drift:

### Alertmanager receiver

- Rendered config validation command:
- Critical alert delivery evidence:
- Warning alert delivery evidence:
- Receiver secret storage location:

### retry/backoff

- Binance signed-request values:
- Discord webhook values:
- Binance user-data stream values:
- Evidence used for calibration:

### production-host rollback drill

- Backup command:
- Backup path:
- Manifest verification result:
- Dry-run rollback command:
- Dry-run rollback result:

### operator approval

- Operator:
- Approval timestamp:
- Final decision:
- Conditions or follow-up:

## Final Rule

If any status remains **NO-GO**, stale, or ambiguous, do not enable production live automation.
