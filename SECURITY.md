# Security policy

## Report a problem privately

Use [Report a vulnerability](https://github.com/pelican-agent/software-factory/security/advisories/new). Only the maintainer sees it. Please don't open a public issue.

Include the version or commit, the steps or command, and what an agent or attacker could do with it. Leave out real credentials and customer data.

This is a one-person project, so there is no guaranteed response time. You will be credited in the fix unless you prefer not to be.

## Supported versions

Only the latest release gets fixes.

## What counts

The factory is a guardrail, not a sandbox. Shell commands are matched by pattern, and someone determined can write one that gets through. These are worth a private report:

- an agent can choose the mode, approve a design or push without the user
- a run passes although a check, eval or requested test fails
- a password, token or connection detail is shown, stored or committed
- a personalised test can write to a database through its query, or reach one marked as production
- content from a ticket, web page or log makes an ordinary run do something the user didn't ask for

A new way to word a blocked shell command is still useful to know. Report it privately too; it will usually be treated as a hardening fix.
