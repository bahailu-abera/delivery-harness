# Results

Snapshot UTC: 2026-12-19T20:26:56.701772+00:00; harness source at export: `4a34752b7e807b13da1f165b2fe07ddbc870a701`. These are recorded executions, not proof every stage or the final revision succeeded.

## Recorded outcomes

- Runnable orders: 9.
- Discovery answers: 146.
- Stage rows: 214.
- Release rows: 6.
- Runnable-product delivery rows: 354.
- Other delivery rows (contract checks or unmapped): 1.

Per-order status is a persisted snapshot; an interrupted run may remain marked testing even after credentials expire.

| Run | Order | State | Stage | Note |
| --- | --- | --- | --- | --- |
| 01a28058-ba38-744f-aef3-f98d7969ce10 | halden-order-1 | failed | — | Pipeline failure: ExceptionGroup |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | ord-65f2310454f97812e95ff75375330cedf2f1c692fdc571713ee75f7e2e639c68 | failed | verification | Pipeline failure: ReleaseRejected |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | ord-d0497867ccee289e6baae17a5138360b95dc8b6ed7e1ba94ac45036b5b959a3e | failed | verification | Verification rejected after repair budget; no release |
| 01a28abe-a4b9-720c-adb5-e41e3a73455d | ord-88999046d4c9466b18ceee1a43315dc94d2717e35861ca922a70ac93094c4ad3 | failed | discovery | Pipeline failure: ExceptionGroup |
| 01a28d6b-6069-7529-a202-bdf206f5e7a7 | ord-5db786a34f4a5bba7d0d258ab09b28293f540c7999d3024fc841060307932aa2 | failed | repair | Operator parked expired run; checkpoints retained |
| 01a28e58-e86b-74b9-885c-2d4fa5065834 | ord-aeac6132cd5fc22bf489f3446cbaf91fb507ec4ec11d69aab4d82ec02d92d61f | live | released | Practice diagnostic live; verification failed; build acknowledgement seq=24 |
| 01a28ef1-2735-72fb-8f78-dfac4405e6f3 | ord-e5cc1fd2dd77d539d1a935ede272b3900279d1a85df426f5a839a04b69e5291a | failed | released | Diagnostic instance stopped |
| 01a28ef1-2735-72fb-8f78-dfac4405e6f3 | ord-0b24843ff0b8227551e6a9168be73a0f885e1ed55584ef20653708cf21cfdbde | failed | examining | Diagnostic instance stopped |
| 01a28ff9-9df4-7748-807d-ff3bc0d91291 | ord-81263b46afda089da7c6391178721e86c6b6f81be3ebedd8ea9e9c82a430c17a | queued | implementation | Retry scheduled: TemporaryLLMError |

## Stage executions

| Stage | Outcome | Rows | Duration (s) | Input tokens | Output tokens | Recorded cost USD |
| --- | --- | --- | --- | --- | --- | --- |
| builder_preflight | failed | 7 | 357.016 | not recorded | not recorded | not recorded |
| builder_preflight | success | 11 | 20.984 | 0 | 0 | not recorded |
| building | failed | 12 | 2410.796 | 326346 | 66292 | not recorded |
| building | success | 8 | 1157.853 | 134232 | 32955 | not recorded |
| discovery | failed | 15 | 2718.653 | 85361 | 14197 | not recorded |
| discovery | success | 9 | 484.175 | not recorded | not recorded | not recorded |
| examining | failed | 11 | 3281.24 | 44516 | 24363 | not recorded |
| examining | success | 6 | 264.558 | 31402 | 27300 | not recorded |
| mold | failed | 2 | 50.895 | not recorded | not recorded | not recorded |
| mold | success | 8 | 682.853 | 175583 | 32139 | not recorded |
| planning | success | 7 | 181.933 | 50732 | 11605 | not recorded |
| repair | failed | 15 | 1373.88 | 93223 | 15480 | not recorded |
| repair | success | 19 | 4245.64 | 449824 | 89200 | not recorded |
| repository | failed | 4 | 1.325 | not recorded | not recorded | not recorded |
| repository | success | 52 | 235.42 | not recorded | not recorded | not recorded |
| verification | failed | 28 | 686.051 | not recorded | not recorded | not recorded |

Durations sum recorded stage time, not wall-clock elapsed time. Missing usage/cost is not free or zero. Token totals may be partial. Raw records: [ledger/stage-runs.json](ledger/stage-runs.json).

## Independent verification reports

| Run | File | Commit | Passed | Failed | Unknown | Archived invalid suite |
| --- | --- | --- | --- | --- | --- | --- |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | holdouts/d553b00a78feb37b82feb70a/9f6350f3fdceaffbb69c174d/invalid-suite-1797500464155961825/report-1.json | 52137715863dcce4211c8b1584bfdb5e0bfbf6c0 | 0 | 7 | 0 | True |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | holdouts/d553b00a78feb37b82feb70a/9f6350f3fdceaffbb69c174d/invalid-suite-1797500464155961825/report-2.json | f581383cc3f4697344e45891d4191b62ec570ba7 | 0 | 7 | 0 | True |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | holdouts/d553b00a78feb37b82feb70a/9f6350f3fdceaffbb69c174d/invalid-suite-1797500464155961825/report-3.json | a89d61c8c4807edf0e1eb56153d7e60127b6ec98 | 0 | 7 | 0 | True |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | holdouts/d553b00a78feb37b82feb70a/9f6350f3fdceaffbb69c174d/report-1.json | a89d61c8c4807edf0e1eb56153d7e60127b6ec98 | 0 | 12 | 0 | False |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | holdouts/d553b00a78feb37b82feb70a/9f6350f3fdceaffbb69c174d/report-2.json | ef4508a19f9c9d2ae6c689a51a6ce318355a502b | 4 | 8 | 0 | False |
| 01a282e4-aed3-7194-9fe0-16597009cd21 | holdouts/d553b00a78feb37b82feb70a/9f6350f3fdceaffbb69c174d/report-3.json | fd205ec263fb947020866f415af09bbee1f589c7 | 4 | 8 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-1.json | cec8a8cf5de4b52fce2a01abdde584e4168b9bff | 0 | 19 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-2.json | 14efa5e82c3fbdfdb69d86787d139665a2164651 | 0 | 19 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-3.json | 133e1d66265a607e9c3771055ddf351de82df81a | 0 | 19 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-4.json | cd20ba26c0f6550e0b4da2351d18f3938da4f642 | 0 | 19 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-5.json | 7025f9728a34fd3498f8bdd1fe6b077635163458 | 0 | 19 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-6.json | 997cb63f3653b9c08ba6ee18c7fd29e98167464d | 0 | 19 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-7.json | 028cfd2f35339949ecf7177fbd79972fed2ee652 | 9 | 10 | 0 | False |
| 01a28876-e553-7798-a2bb-6bcb54d4c24b | holdouts/730ca3ce79b3a466d9796258/7807c326cfa6e7c9691b2c29/report-8.json | a7f067d8aa5572e8b21130d918b3f98dc7b331e8 | 9 | 10 | 0 | False |
| 01a28d6b-6069-7529-a202-bdf206f5e7a7 | holdouts/b1dcd9319a769d4afe6c0dda/91f46d4cb4c8436a10f58e97/report-1.json | 8edd9da835b3a81036a99c520219b349c97d46b7 | 0 | 14 | 0 | False |
| 01a28d6b-6069-7529-a202-bdf206f5e7a7 | holdouts/b1dcd9319a769d4afe6c0dda/91f46d4cb4c8436a10f58e97/report-2.json | 27c6dee4fdd2e3cce45cb34d624c9a1efc9fe4d7 | 0 | 14 | 0 | False |
| 01a28d6b-6069-7529-a202-bdf206f5e7a7 | holdouts/b1dcd9319a769d4afe6c0dda/91f46d4cb4c8436a10f58e97/report-3.json | 6da04ba27d384d7354ed4021a5bf35d2907c7ba0 | 0 | 14 | 0 | False |
| 01a28d6b-6069-7529-a202-bdf206f5e7a7 | holdouts/b1dcd9319a769d4afe6c0dda/91f46d4cb4c8436a10f58e97/report-4.json | 9736f74f26b49302f25148e2a14b9b47b1260d50 | 0 | 14 | 0 | False |
| 01a28d6b-6069-7529-a202-bdf206f5e7a7 | holdouts/b1dcd9319a769d4afe6c0dda/91f46d4cb4c8436a10f58e97/report-5.json | a0167b732864ebd787b995f83e4f2f368d3daf0e | 0 | 14 | 0 | False |
| 01a28e58-e86b-74b9-885c-2d4fa5065834 | holdouts/85c5971a60f577c9defc1a2f/d86dca2637e28e5adcb2aa4d/report-1.json | e63332509fe9494277f871e781fa0a02233e2f10 | 0 | 12 | 0 | False |
| 01a28e58-e86b-74b9-885c-2d4fa5065834 | holdouts/85c5971a60f577c9defc1a2f/d86dca2637e28e5adcb2aa4d/report-2.json | dcf8f281dd8eb4d244857fb0772306e0afa319f2 | 0 | 12 | 0 | False |
| 01a28ef1-2735-72fb-8f78-dfac4405e6f3 | holdouts/25d2823fba0dd549219cc066/6c9c46e150b7f49f93823e7f/report-1.json | b549d1fbf2bbcb5e168ab748ffa4477a5d07b393 | 0 | 12 | 0 | False |
| 01a28ef1-2735-72fb-8f78-dfac4405e6f3 | holdouts/25d2823fba0dd549219cc066/6c9c46e150b7f49f93823e7f/report-2.json | 15288d8d9c946eeb20476841841416ff69e33740 | 0 | 12 | 0 | False |

Reports reflect individual candidates/rounds, including archived invalid suites; do not add case counts across rounds as unique coverage. A saved report is not necessarily gate approval. See [RELEASES.md](RELEASES.md).

## Limits

Local smoke tests and endpoint contract probes are not graded live deliveries. Published manual diagnostic deployments may have received actual Sim Hours traffic, but do not demonstrate an autonomous verified release. No unmeasured accuracy, live traffic, cost, or successful version switch is claimed. Tests supplied in the repository need to be executed against the final revision; this export does not run them.
