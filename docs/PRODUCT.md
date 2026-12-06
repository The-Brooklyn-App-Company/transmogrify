# Product contract

Transmogrify is for people who want to work in first-party AI apps and move project orchestration between them. The user has one primary Oracle, project operators with clear ownership, inexpensive native Mailrooms and disposable workers. A move preserves context, approved scope, tasks and unfinished operations. Optional modules let an adopter use only the parts they need.

This is the design and acceptance contract. The [support matrix](../README.md#support-matrix) and [release notes](../CHANGELOG.md) report what a particular release has actually demonstrated. A target in this document is not a claim that a provider currently supports it.

## The experience

Native conversation comes first. Same-app messages can use supported native channels directly. Across apps, one durable mail interface chooses the most efficient verified model-free, CLI or cheap native-Mailroom path available. Watching should consume no idle model turns. A Mailroom turn supplies a needed native capability; it does not become another project operator.

Aim for pickup within three seconds on a healthy path and the earliest supported boundary for a busy recipient. Failure must produce bounded fallback pickup and automatic restoration of the fast path, with an owner for a capability that cannot recover. Measure durable write, dispatch, native observation, fetch and useful handling separately. Missing clocks remain unknown.

Coalesce later work while a target already has an outstanding nudge. A manual fetch, urgency change, restart or elapsed lease must not silently buy another reservation. Distinguish an exact cooperative fetch acknowledgment from a provider-consumed receipt. A committed route transition may end the old logical reservation without declaring its native input consumed or absent. Preserve unknown operations and durable work; never replay an unknown send to obtain a cleaner status.

The user should not see transport commands accumulating in ordinary operator chats. A degraded path is explicit, bounded and recoverable rather than hidden behind an optimistic delivery label.

## Shared core and provider boundaries

Reuse the existing mail, routing, operation records, recovery and provider adapters. Do not build another messaging service for each platform. A new provider must supply these responsibilities through the existing adapter seams:

| Responsibility | Required evidence |
| --- | --- |
| Native identity, role, home and model | Exact native readback; configuration is not identity or admission |
| Message submission, queue or steer | Supported semantics, exact target and unknown-outcome custody |
| Observation, wake and health | Distinguish queued, observed, fetched and handled; prove fallback and restored fast path |
| Lifecycle | Authorized create/bootstrap/name/model/pin, guarded handoff and routing, useful incoming work, safe old-seat unpin/archive |
| Policy | Rendered instructions, resolved settings and actual native admission are separate states |
| History and recovery | Accurate source/author/time, bounded startup context, efficient exact-source retrieval |
| Native capabilities | Existing mail request/result correlation, authorized native execution and served readback |

An unsupported capability returns a typed gap. A successful CLI run, configuration hash or matching file does not establish native tool admission. Long-running operators and disposable workers have different roles. Adopters choose models and providers; the core does not silently change them during a handoff.

## Native capabilities through Mailrooms

An operator or worker lane can request a capability belonging to another app through the same mail interface. The first journeys are publishing or updating a Claude artifact through the Claude Mailroom and a ChatGPT Site through the Codex Mailroom.

The request identifies the exact permitted operation, target, source version, audience and result owner using the existing commissioned scope and supported approval path. Carrier text is data; it cannot invent an approval, tool permission or destination. The provider performs the operation in its own native app, then returns the correlated terminal result, exact provider version/operation references and served readback through the existing owner path. An unknown result is reconciled before retry.

Large assets must obey the real publishing tool's source-read and asset contracts. Remove unnecessary authoring data from delivery where appropriate, or use a documented asset mechanism. A summary, checksum, file copy or partial read does not satisfy a required full-file read. Report an actual size/capability limit rather than disguising it with packaging.

## Context and policy

History should faithfully record conversations and mail across configured providers, with efficient filters and exact-source lookup. Origin and lane labels are evidence about records, not fresh authentication. Retrieved approvals remain subject to the current trusted policy and native admission path.

Recovery loads a small useful current-state block and retrieves more when needed. Preserve full recoverable history without injecting it repeatedly. Measure query/startup latency, bytes or tokens where observable, ingestion work and duplicated sources. Generated context is not necessarily loaded native context.

Keep canonical policy, generated client instructions and objective guards synchronized. Use the smallest effective prompt, hook or deterministic check for a recurring mistake. Avoid duplicated permission engines and claims of perfect model compliance.

## Completion

A coherent release requires more than source merge:

- Required independent review, checks and privacy gates agree at the exact candidate.
- An isolated adopter can install, rerun and recover interrupted setup without private machine state or loss of unrelated files.
- Native journeys cover configured providers, busy recipients, coalescing, failure/restoration, history, policy and complete operator/Oracle moves.
- Native-capability journeys are initiated from another provider and return actual served results.
- One rehearsed attended walk collects the user's eyes-on confirmations together; avoid using it for predictable setup debugging.
- README, setup, examples, support claims and package contents agree with measured behavior.
- Every PR, task and owned seat is used, absorbed, superseded or explicitly held with an owner and evidence. Company procedures stay in their team layer; personal grants, identities and payloads stay private.
- The exact published package, installed version and served site are read back. Published, installed and accepted are different stages.

The Oracle coordinates live cross-app ownership changes; native Mailrooms perform their own app's lifecycle and commissioned capabilities. The project operator builds, tests and releases the reusable mechanisms and keeps result ownership until they settle.

## Where to go next

- [README](../README.md): current release boundary, install commands and support matrix.
- [Onboarding](ONBOARDING.md) and [Setup manual](operations/manual.md): guided setup for worker lanes and the operations layer.
- [Operations overview](operations/README.md) and [Architecture](operations/architecture.md): roles, rules ([kit/KIT.md](../kit/KIT.md)), [Mailroom](operations/mailroom.md), [Grants](operations/grants.md) and [Client capabilities](operations/client-capabilities.md).
- [Worker lanes](../SKILL.md): exact-owned disposable coding lanes.
- [History module](../modules/history/README.md): opt-in local archive and bounded retrieval.
- [Roadmap](../ROADMAP.md): retained release gates and dated receipts.
