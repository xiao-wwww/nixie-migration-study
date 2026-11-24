# Independent review of explicit comparison and diagnostic exclusion

This extends the earlier independent aggregation review; it does not revise any raw run, independent validator, runtime configuration, or historical failure.

The v5 assembler retains each summary member and its exact selected validation/source receipt. New mixed 24- and 48-request workloads have distinct comparison sets. The two predeclared 48-request formal phases retain all 24 unexecuted points as BLOCKED_WINDOW_PRECONDITION after the failed pilot. Required actual-service/full-training-state window records are checked by filename, status and SHA-256 in both assembly and aggregation. Any phase or input-integrity failure suppresses all performance from that phase, including its individually successful entries.

Independent review found a diagnostic exclusion gap in v4: the role was `probe`, but the assembler's performance permission depended on the optional design flag. V5 rejects every probe role in both the assembler and the downstream aggregator, including diagnostic designs with an absent or incorrectly true permission. The actual prospective diagnostic also explicitly sets permission false. This correction affects aggregation protection, not original experimental source data.

The new plot reader requires an explicit supported comparison set, checks run configuration membership, preserves monitoring/build/worker identities, and checks request count. It reads per-run p95 values rather than pooling requests. With no eligible 48-request formal points, it renders a blocked-budget statement and denominator, not a fabricated curve. Pilots and diagnostics are excluded from formal plotting. The original plot v1 remains preserved.

No blocking issue remains in these reviewed canonical paths. The owner reports 45 CPU tests passing in `final-aggregate-assembler-cpu-v5.log`; this review independently inspected the changed gates and exact current hashes, and did not repeat GPU work. Synthetic tests do not establish new runtime or performance coverage.

Reviewed SHA-256 values:

| Script | SHA-256 |
|---|---|
| assemble_final_capacity_design.py | 1e83c8069ed3fe4d8ad7bf2dc563798ae70ae0e3cfa8374d4a7db1f1c3cd53e1 |
| aggregate_capacity.py | e3ae69cdf8440cad568b59b704f2c80dea106ae0d2a5a5a6cf9a93de83d56790 |
| plot_capacity_completion_v2.py | 68bea2da82edb6f2f81aecb0bd268beda2008a0b639aace64cbbfaa350135f86 |
