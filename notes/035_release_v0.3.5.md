# linux-idmap 0.3.5

A Docker create can finish after its client times out. Identity-probe cleanup
now observes the original operation token until a candidate appears or the
existing cleanup deadline expires. It never sends another create request.
A unique candidate still has to pass the existing complete specification and
engine checks before removal; absent, ambiguous or mismatched evidence cannot
authorize retirement. The original operation failure remains the primary error.

The contained suite passes 258 tests with two skips. Three new regressions
first fail against the preceding owner, then pass with the correction: late
creation after an empty lookup, ambiguous late candidates and a candidate with
the wrong image. Existing unresolved-creation, cancellation, process-retirement
and engine-replacement contracts remain covered. The deterministic engine
fixture exercises actual client timeout and reaping; it does not qualify real
daemon timing. Exact wheel and source-archive qualification belongs to the
normal release preparation lane.
