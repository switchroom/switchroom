---
title: Evidence
---

# Evidence

> [!SUMMARY]
> **This page answers:** where each claim comes from, and what we still need to check.
> **Read this if you're:** checking a number or a claim.
>
> - 160 component scenarios passed on 14 December 2026; 59 of them tested code since removed ([Key numbers](#key-numbers))
> - The case for the job comes from one person ([Key numbers](#key-numbers))
> - The biggest gap is a passing real run, from request to checked draft ([Assumptions and gaps](#assumptions-and-gaps))

## Key numbers

**The numbers describe tests, not customers.** None is an outcome rate, commercial evidence or a release approval.

| Number | What it means | Source |
|---|---|---|
| 1 person | Principal and operator evidence. Confidence 2 out of 4. | S2 |
| 160 | Scenarios that passed locally at `b8cc583`, with synthetic inputs | S5 |
| 33, 56, 59, 12 | Admission, chat requests, takeover and reporting within the 160 | S5 |
| 0 | Takeover scenarios left on `main` since 22 December 2026 | S6, S8 |
| 33, 59, 16 | Admission, chat and reporting tests on `main` at `23ae0e0` | S6 |
| 5 | Journey tests with a real worker process that passed on 24 December 2026 | S7 |

> [!DETAIL] Detail: what each 14 December suite checked
> | Suite | Passed | What it checks | On `main` now |
> |---|---:|---|---|
> | Admission | 33 | Assignment reaches a ready task, duplicate handling and stop ordering | [Yes](../../../tests/test_linear_guarded_admission_scenarios.py) |
> | Chat requests | 56 | A second conversation finds existing work without a competing start | [Yes, now 59](../../../tests/test_linear_chat_entrust_scenarios.py) |
> | Takeover | 59 | Pause, refusal and missing confirmation during a handover | No, removed |
> | Reporting | 12 | Instructions stay on the task after a restart, without a duplicate comment | [Yes, now 16](../../../tests/test_linear_reporting_contract_scenarios.py) |

## Assumptions and gaps

**The first gap is the one that matters: no passing run of the whole journey is recorded.** Live runs did happen. An acceptance run on 3 November 2026 found failures in delegation, chat-started work and takeover (S9), and re-tests on 4 November found more in chat-started work (S10). Changes followed.

| Assumption or gap | Customer impact if wrong | How we'll check |
|---|---|---|
| No live run of the code at `23ae0e0` is recorded, and no earlier run is recorded as passing the whole journey. | A correction is saved and never acted on. | A1 to A13 on each route |
| A test doesn't show that outside effects end after Stop. | Work appears stopped and something still happens. | A6 |
| Takeover on request has no code (D4). | You coordinate two agents yourself, and may get two copies. | Decide D4, then A5 |
| A guess: a readable issue reduces rescues. | Issues get easier to read while people still rebuild the work. | First trial review, and again after 90 days |
| A guess: other people will leave work unattended once control is reliable. | We build for one person. | No study is scheduled. |
| No baseline, target, scoring window, cohort or threshold (D1). | We can't tell whether it worked. | Agree before a trial |
| No owner, approver, date, size or public tracker (D6). | Nothing can be approved or closed. | Name them |
| Who is told what in a trial isn't recorded. | People rely on something still being tested. | Set with D1 |
| Limits on concurrent work, restart success and trace completeness are unmeasured. | Work stalls or overruns. | A8, A9 |

> [!DETAIL] Detail: where the repository's own pages disagree
> Read on 24 December 2026. This page set changes none of them.
>
> | Page | What it says | What the code does |
> |---|---|---|
> | [Single-file RFC](../durable-work-execution.md#evidence) | Links to the takeover tests and the setup guide's Part 3 | Both were removed |
> | [Implementation notes](../../../docs/linear-native-execution.md#evidence-boundaries) | Takeover is one request between agents. The opening describes takeover as part of the target. | The request was removed |
> | `plugins/linear/README.md` | Still names `take_over` | Not an action |
> | `README.md` | Agents hand work between them | No request does this. The manual steps remain. |
