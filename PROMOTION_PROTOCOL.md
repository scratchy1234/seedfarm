# Promotion protocol

Seed Farm treats automatic promotion as a queue-management experiment. Approval and acceptance stay human decisions. Automatic promotion moves eligible queued seeds into planning and drafts a card for review.

| Stage | Configuration | Evidence to retain |
| --- | --- | --- |
| `shadow_readonly` | Leave `auto_promote.enabled` false. Run `tick` to log prospective actions and `stats` to compare against subsequent human decisions. | Sample size, agreement, false promotions, expiry rate, and examples where the shadow decision differed. |
| `feature_flag` | Enable for one queue, with explicit score, quota, in-flight, and plan-review limits. | Record approval rate, review backlog, failed experiments, and time spent per useful seed. Keep a baseline from shadow mode. |
| `default` | Adopt for the queue after a human records an explicit decision supported by the pilot. | Preserve the measurement window, threshold, budget, owners, and conditions for returning to shadow mode. |

`tick --dry-run` previews screening, expiry, and promotion of already queued items without changing state. Configure `percent`, `min`, `max`, `min_score`, `max_inflight`, and `max_plan_review` under `auto_promote`. The quota rounds half up, is bounded by capacity, and selects at most one seed per topic. A seed needs a concrete hypothesis, next experiment, success condition, and disconfirming signal. Create `.seedfarm/PAUSED` to suspend automatic promotions immediately, or disable the feature flag. Inspect existing plans independently of the pause.

## Decision record template

- Queue and flag settings
- Baseline dates and measured sample
- Required agreement, workload, and error thresholds
- Observed results and representative disagreements
- Decision owner and review date
- Time and budget limits
- Pause triggers and rollback action
