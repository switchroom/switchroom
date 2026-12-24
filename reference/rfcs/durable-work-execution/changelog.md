---
title: Changelog
nav: Changelog
---

# Changelog

> [!SUMMARY]
> **This page answers:** what's changed since I last read this, and do I need to read it again?
> **Read this if you're:** anyone who has read the single-file RFC.
>
> - This draft changes no recorded decision. It adds three open questions ([Versions](#versions))
> - The one to read is D4: takeover between agents was removed on 22 December ([Versions](#versions))
> - The single-file RFC stays, and holds the full original text ([Where the detail lives](#where-the-detail-lives))

## Versions

**The page set is a draft. Earlier versions are the single-file RFC's own history.** The version numbers are added here; the record never had any.

| Version | Date | What changed | Why | Pages | Changes a decision, date or scope? |
|---|---|---|---|---|---|
| Draft | 24 December 2026 | The RFC becomes a set of pages, checked against `main`. | The original mixes the current state with historical review. | All | Re-read: adds D4, D5 and D6. No recorded decision changes. |
| v4 | 14 December 2026 | Rewritten around the user, with 160 component scenarios and a surface matrix ([#605](https://github.com/switchroom/switchroom/pull/605)). | To check the customer outcome, not only the code. | Single file | Adds the three phases, with no dates. |
| v3 | 15 November 2026 | Linear is off in the bare image and on in the starter ([#337](https://github.com/switchroom/switchroom/pull/337)). | The reviewed set of defaults. | Single file | Changes where Linear is on. |
| v2 | 26 October 2026 | Takeover clarified, and nine outcomes reviewed ([#220](https://github.com/switchroom/switchroom/pull/220)). | The plan didn't yet satisfy the job. | Single file | Adds D10. Restates D11. |
| v1 | 20 September 2026 | The original decision ([#95](https://github.com/switchroom/switchroom/pull/95)). | An alignment interview ratified the job. | Single file | Adds D7, D8, D9 and D11. |

## Where the detail lives

**These pages are the summary. The single-file RFC and the code are the reference.**

- **Working example:** `plugins/linear/` on `main`, mapped on [Working example](example.md).
- **This RFC's markdown:** `reference/rfcs/durable-work-execution/`.

> [!DETAIL] Detail: where each part of the single-file RFC went
> | In the single file | Here |
> |---|---|
> | Status table (Status, Owner and approver, Advances, Tracking), TL;DR, The Job | [Overview](index.md), as the status fields and the opening. Its status line, "Direction agreed. Components exercised. Customer outcome and production readiness open.", is now Draft with six open decisions. |
> | How Users Fail Today | [Customers](customers.md#what-customers-need) |
> | Competing Solutions, Solution Space, Guardrails, Bets & Risks, User Failure Modes | [Design](design.md) |
> | User Success Modes, Open Questions, Decision record | [Decisions](decisions.md) |
> | Evidence and its suite table | [Evidence](evidence.md); the rerun command is on [Working example](example.md#behind-the-screens) |
> | Surface matrix, Rollout, Rollback, Capability and proof gaps, Revised delivery sequence | [Plan](plan.md) |
> | Operating contract, Keep the implementation small | Summarised on [Design](design.md#spec) |
> | UX outcome review | Verdicts on [Design](design.md#spec) |
> | Product contract checks | [Design](design.md#lines-we-hold) and [References](references.md#earlier-plans-and-artifacts) |
>
> **Shortened on purpose:** the operating contract's exact wording and the October review's reasoning per row. They stay in the [single file](../durable-work-execution.md), because they are the record.
>
> **Dates and column names:** the original's 2026-09-20, 2026-10-26 and 2026-12-14 are written in words here. The table columns "Field", "Current record", "Detection and response", "Passing", "Required setup", "What remains open", "Exposure", "Exit or rollback", "User outcome", "Current plan/implementation", "UX verdict and smallest next step" and "Required evidence" took the page format's names. The October review's "Current plan/implementation" cells stay in the single file.
>
> **Not carried forward as current:** the links to the takeover tests and to the setup guide's Part 3. Both targets were removed.
