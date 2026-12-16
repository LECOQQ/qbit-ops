---
title: "Issues"
description: "How an issue is written and labeled, so a person or an agent can pick it up"
status: stable
---

# 📝 Issues

Every issue follows one shape and carries the same kinds of labels, so
anyone, a person or an agent, can tell at a glance what it is about, how
big it is and whether it suits a first contribution.

## ✍️ Shape

```markdown
## Problem

What happens, with the command and its output when there is one.
Seen on <version or commit>.

## Expected

What should happen instead. A fix in mind goes here, as a proposal.

## Contributor notes

- Where to look: the files and functions involved.
- Suggested approach: the change, in a sentence or two.
- How to test: the test to add, and any trap in the test setup.

## Notes

Optional: related issues, limits, what is deliberately left out.
```

One issue, one problem: independent fixes go in separate issues, so each
can be picked up on its own.

Contributor notes go on every `size: small` and `size: medium` issue. A
`size: large` issue starts with a discussion of the approach instead.

The issue forms ask a reporter for the problem only: the contributor notes
are added at triage.

## 🏷️ Labels

Every issue carries one type and one size, and at most one discovery label.

| Kind | Label | When |
|---|---|---|
| Type | `bug` | Something does not work as documented. |
| | `enhancement` | A new capability, or a better one. |
| | `documentation` | The docs or the help texts. |
| | `testing` | The deliverable is mostly tests. |
| Size | `size: small` | One or two files: a fix and its test. |
| | `size: medium` | Several files, or a design choice to make. |
| | `size: large` | Crosses modules, or changes a behavior users rely on. |
| Discovery | `good first issue` | `size: small`, with the approach in the contributor notes. |
| | `help wanted` | Open to an outside contribution, larger than a first issue. |

Issues about credentials and authentication, tracker URL cleanup,
destructive operations, CI or publishing never carry a discovery label:
reviewing them takes the whole context of the project.

`priority: low`, `resource: disk` and `resource: network` add detail where
they help.
