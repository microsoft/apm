# APM project governance

APM is maintainer-led. Anyone may propose improvements and participate in
discussion; maintainers decide which work the project can support. This
document covers project responsibilities, not APM's enterprise policy engine.
The contribution process lives in [CONTRIBUTING.md](CONTRIBUTING.md).

## Maintainers and scope

See [MAINTAINERS.md](MAINTAINERS.md) for public names, GitHub IDs, and
affiliations.

<!-- apm-scope-roster:start -->
| Maintainer | Role | Responsibility | Approval remit |
| --- | --- | --- | --- |
| [Daniel Meppiel](https://github.com/danielmeppiel) | Lead and core maintainer | Project-wide scope approval, roadmap coordination, and resolution of unresolved direction disagreements. | `project` |
| [Sergio](https://github.com/sergio-sisternes-epam) | Core maintainer | Project-wide scope approval and technical maintenance, without requiring the lead to approve routine work again. | `project` |
| [Nadav](https://github.com/nadav-y) | Registry public API maintainer | Primary scope and technical owner for the APM registry public API. Core maintainers provide backup. | `registry-public-api` |
<!-- apm-scope-roster:end -->

Core maintainers have overlapping project-wide responsibility; the project
does not require an artificial split of every file into exclusive domains.
For registry public API work, involve Nadav first. His area does not
automatically include unrelated registry internals, broader CLI behavior,
or project-wide authentication policy.

For cross-area work, name one coordinating maintainer and consult affected
owners. When an owner is unavailable, a core maintainer may arrange qualified
backup and record the handoff on the issue. Ownership routes decisions; it
does not create a veto through absence or waive relevant expertise and review.

These are individual project responsibilities, not employer seats. Affiliation
or sponsorship does not buy roadmap priority or approval rights.
[CODEOWNERS](.github/CODEOWNERS) routes code review; it is not the scope-approval
roster. GitHub access is managed separately under repository and organization
controls. This document does not itself grant access.

## Decisions and accountability

Routine work within the project's direction may be approved by the
responsible maintainer, with bounded scope, acceptance criteria, and a
review contact recorded on the issue. The lead is not an extra approval
gate for every contribution.

New product directions, significant compatibility changes, and governance
changes need discussion among the affected maintainers. Seek agreement;
if a direction disagreement remains unresolved, the lead records a decision
and rationale. Contributors may request reconsideration with new evidence.
A disagreement with an area decision can be raised with a core maintainer.

Keep proposals and decisions public on issues or PRs. Summarize decisions
made in private meetings on the relevant issue, except confidential security,
conduct, or organizational matters. Follow [SECURITY.md](SECURITY.md) and the
[Code of Conduct](CODE_OF_CONDUCT.md) for those reports.

Human scope approval, code-review approval, and release targeting are
separate decisions. Automated recommendations, labels alone, and silence
do not authorize implementation or commit a release. An accepted issue
does not need a release milestone. The same contribution rules apply to
maintainers and automated submissions.

### Machine-readable scope evidence

The table above is the only approval roster. The advisory reader uses its
`Approval remit` column from the trusted default branch; neither CODEOWNERS
nor a contributor's branch supplies authority. `registry-public-api` means
exactly the public API, not all registry, MCP, OCI, or authentication work.
Humans still judge whether a proposal fits that remit.
GitHub Triage access can change labels; no protected per-label approval ACL
is implied, and this policy does not change GitHub access grants.

New approval comments use the [contribution record](CONTRIBUTING.md#scope-record-format).
The September 12 acceptance reset is not undone by labels, silence, edits,
or removal of an old comment. Earlier approvals require fresh evidence.

<!-- apm-scope-reset-before:2026-09-12T00:00:00Z -->

The deterministic PR eligibility report is **always neutral and advisory**.
It distinguishes a present record, withdrawal, missing evidence, and read
errors, but never grants implementation permission. GitHub's current comment
snapshot cannot prove that a withdrawal was not deleted. The issue delivery
worker may still treat a current unedited roster-authored issue record as
its grant (see [CONTRIBUTING](CONTRIBUTING.md#scope-record-format)). The
eligibility tool stays neutral; that grant is delivery-worker policy.
No persistent authorization ledger, required check, or automatic
closing/acceptance policy is introduced.

## Roadmap and release planning

The public [APM Roadmap](https://github.com/orgs/microsoft/projects/2304/views/5)
is the active planning surface, with actual issues as its records.
Keep scope, evidence, and human approval on the issue; Horizon and priority
order on the Project; release targeting in the issue's milestone. Link PRs
to their issues rather than adding duplicate PR rows or draft cards. Larger
outcomes use `[EPIC]` parent issues with bounded implementation sub-issues; a
parent's priority does not approve every child.

The roadmap tells one story: APM is the open package manager for agent
configuration: consume anywhere, produce once, govern at scale, on an open
standard. Every roadmap item belongs to one pillar, recorded in the Project's
`Pillar` field and its label:

| Pillar | Label | Promise |
| --- | --- | --- |
| Consume | `pillar/consume` | Install any agent package into any harness, reproducibly. |
| Produce | `pillar/produce` | Author, package, publish and patch with confidence. |
| Govern | `pillar/govern` | Policy, trust, audit and supply-chain integrity for enterprises. |
| Open ecosystem | `pillar/ecosystem` | OpenAPM spec, upstream standards, CNCF. |
| Foundations | `pillar/foundations` | Reliability, platforms, CI, code health. |

Each pillar has one or more `[EPIC]` parent issues; see the
[Epics](https://github.com/orgs/microsoft/projects/2304/views/9) view.

Anyone may propose an outcome in an issue with the problem, evidence, and
alternatives. Area maintainers assess scope, risk, and maintenance cost;
core maintainers shape the shortlist, and the lead coordinates final
priority order. Use the [existing responsibilities](#maintainers-and-scope),
not a separate planning committee.

| Horizon | Meaning |
| --- | --- |
| Now | The current release. Active, reviewer-backed priorities; a focus guideline, not an automated cap. |
| Next | The next one or two releases. A ranked shortlist, not permission to implement. |
| Later | Deferred consideration, not a delivery promise. |
| Exploring | Problem framing or research, with no delivery commitment. |

`Phase` records maturity: Exploring, In design (including `status/needs-design`),
Preview (experimental or behind a flag), or GA.

When `status/accepted` is applied, `.github/workflows/roadmap-accepted.yml`
adds the issue to the Project and sets an empty Horizon to `Next`; it never
overwrites an existing Horizon and skips with a notice when the
`APM_ROADMAP_PROJECT_TOKEN` secret is not configured. Maintainers move the
issue from there. Leave Horizon empty for untriaged intake. Roadmap
placement, ordering, and reactions neither authorize implementation nor
guarantee delivery. Moving or removing an issue from a Horizon does not
revoke its human approval.
Record any change to approved scope or review support explicitly on the
issue. Accepted, unclaimed work still needs no second permission request:
follow [the contribution process](CONTRIBUTING.md#before-you-start-implementation),
regardless of Horizon.

Aim for a weekly asynchronous triage pass to review incoming evidence,
decisions, and contributor availability, and a monthly roadmap refresh to
reconsider the shortlist and order against capacity. These are operating
cadences, not response SLAs or mandatory meetings. Handle urgent changes
between reviews with an explicit issue decision and update the Project;
do not wait for the calendar.

### Release cohorts

Milestones hold plausible release cohorts, not every accepted proposal.
Acceptance alone implies neither a milestone nor a release date. At each
release, explicitly reconsider unfinished issues: retain the target, move
to another plausible cohort, or remove the target with a reason on the issue.
Never silently roll all unfinished work forward. Retain completed issues
and their milestone history, including completed work in the active release.

### Native Project settings

Configure Project 2304 with public visibility, the saved views below
(Horizon columns, Pillar swimlanes, Milestone grouping), and native
issue-only auto-add. Maintainers keep the existing-issue intake current and
preserve completed issue history.

In Project settings, use public visibility and these single-select fields:
`Horizon` (Now, Next, Later, Exploring), `Pillar` (Consume, Produce, Govern,
Open ecosystem, Foundations), `Phase` (Exploring, In design, Preview, GA),
`Priority`, `Area`, `Kind`, and `Status`. Display the native Assignees,
Labels, Milestone, and Parent issue fields. `Start date` and `Target date`
only feed timeline layouts; the milestone remains the release target. Do not
add a duplicate target-release or scope-approval field. The epic is the
native parent issue.

Save these views with `repo:microsoft/apm is:issue` plus the filters below:

| View | Layout and additional filter |
| --- | --- |
| [Roadmap](https://github.com/orgs/microsoft/projects/2304/views/5) | Board: `is:open horizon:Now,Next,Later,Exploring`. Columns by Horizon, swimlanes by Pillar; rank issues within each column, highest first. Untriaged intake stays out. |
| [Intake](https://github.com/orgs/microsoft/projects/2304/views/6) | Table: `is:open`. All open issues are visible, not implicitly approved. |
| [Ready to contribute](https://github.com/orgs/microsoft/projects/2304/views/7) | Table: `is:open label:"status/accepted" label:"help wanted" no:assignee`. A discovery shortlist, not an approval check. |
| [Release](https://github.com/orgs/microsoft/projects/2304/views/8) | Table: `has:milestone`, grouped by Milestone. Narrow to an existing milestone when needed; do not filter out closed issues. |
| [Epics](https://github.com/orgs/microsoft/projects/2304/views/9) | Table: `is:open has:parent-issue`, grouped by Parent issue. Lists open sub-issues under their parent; an epic with no open sub-issues does not appear. |
| [Enterprise](https://github.com/orgs/microsoft/projects/2304/views/10) | Table: `is:open pillar:Govern`, with the sub-issue hierarchy shown so each Govern epic lists its sub-issues. Filter by Pillar; saved views reject a comma list of `parent-issue` values. |
| [Release 0.36](https://github.com/orgs/microsoft/projects/2304/views/11) | Table: `milestone:"0.36.0"`, grouped by Status. Retarget the milestone each release. |
| [Shipped](https://github.com/orgs/microsoft/projects/2304/views/12) | Table: `is:closed status:Done`, sorted by Closed, newest first. |

For Ready to contribute, maintainers keep labels and assignments current;
contributors check the human approval, review contact, comments, and linked
PRs for an existing claim. An unassigned issue can still be claimed. Neither
a label nor this view substitutes for the issue record.

Under **Workflows > Auto-add to project**, select `microsoft/apm` and use
`is:issue is:open`. This adds visibility through Intake, without setting
Horizon, approval, invitations, or milestones. Native auto-add handles
matching issues as they are created or updated; enabling it does not backfill
existing issues. Keep automatic archival off; during the monthly refresh,
archive Done items closed more than 60 days ago so active views stay
readable. Archived items remain in the Project archive, and milestone
history stays on the issues. See GitHub's
[auto-add](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/adding-items-automatically)
and [view-filter](https://docs.github.com/en/issues/planning-and-tracking-with-projects/customizing-views-in-your-project/filtering-projects)
instructions.

The initial rollout and its operator decisions are recorded in
[#2960](https://github.com/microsoft/apm/issues/2960). Keep other native
workflows off; apart from the accepted-issue Horizon default above, planning
and release decisions remain human-owned.

## Contributor progression

| Role | How to contribute | Additional responsibility |
| --- | --- | --- |
| Contributor | Report or reproduce problems; improve docs or code; review and help others. | No appointment is needed to participate. |
| Triager / reviewer | Consistently reproduce, classify and sharpen issues, and help contributors navigate the process; steering an agent to a merged change counts as contributing code. | A trusted triager may manage issue metadata under the agreed policy, without merge access or automatic scope-approval authority. |
| Maintainer | Demonstrate sound judgment, collaboration, follow-through, and stewardship of an area or the whole project. | Approve scope within the recorded remit, support review, and maintain accepted changes. Merge authority depends on separately granted access. |

Triagers do not apply `status/accepted` or post scope records.

These are paths to responsibility, not a compulsory sequence or a contest
for the most commits. Documentation, review, triage, and contributor support
count alongside code. A contributor can remain in any role without pressure
to take on more work.

To seek a role, open an issue or ask a maintainer to sponsor a nomination.
Describe the proposed scope, relevant contributions, and realistic
availability. An existing maintainer sponsors and mentors the transition;
the core maintainers discuss it and the lead records the appointment and
rationale. Obtain the nominee's agreement and update this roster for
maintainer appointments. Access changes follow organization policy separately.

## Capacity, continuity, and stepping down

Maintainers should only invite implementation when a reviewing maintainer
can support it. Defer openly when capacity is missing rather than leaving
contributors with an indefinite promise. Review assistance and onboarding
new maintainers are part of maintenance, not work reserved for the lead.

Maintainers may reduce their scope or step down by notifying the others.
Arrange a handoff for active issues and update the roster. Review inactive
access with the individual where possible and remove permissions no longer
needed through the organization's process; stepping down is not a punishment.

Before a planned lead absence, agree who will coordinate roadmap and release
decisions and record that delegation. Routine decisions remain with the
responsible maintainers. If the lead cannot arrange a handoff, the remaining
core maintainer or maintainers choose an interim coordinator; a permanent
successor is discussed with the maintainer group and recorded publicly.

Release and infrastructure continuity also require verified backup access
under Microsoft organization controls. Naming a coordinator does not prove
that access exists; verify it before relying on the handoff.

## Changing this policy

Propose governance changes in an issue before a PR. Describe the problem,
the affected responsibilities, and the transition for existing contributors.
Record the human decision publicly and update this file and the contribution
guide together where necessary. Agent personas may advise; they do not hold
project offices or ratify governance decisions.
