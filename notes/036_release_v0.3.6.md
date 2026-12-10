# linux-idmap 0.3.6

Identity-probe Docker failures now identify the operation and its numeric exit
status or terminating signal. Initial engine identity, continuity checks, image
inspection and container lifecycle commands use fixed authored labels; command
arguments and captured output stay private. Existing mutation uncertainty,
cancellation and retirement semantics remain intact.

The GitHub publisher now finds existing drafts and uses stable release and asset
IDs. It verifies the exact uploaded roster and every qualified byte before
publication, then verifies the publication response. A failed publication
response stops the command without a success claim or automatic retry.
Publication contracts have a focused contained lane: `make tests/repository/publish`.

The contained library suite passes 260 tests with two existing skips. Publication
contracts pass 21 tests, and repository quality checks pass 211. Exact installed
wheel and source-archive qualification remains part of release preparation.
