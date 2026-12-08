# Contributing

Thanks for helping. The full contributor guide is [`AGENTS.md`](AGENTS.md); it applies to humans and coding agents alike.

The short version:

- Keep a pull request small and on one topic. Read [`reference/`](reference/) before changing behaviour operators will feel.
- `main` merges through a merge queue. A branch that is behind `main` is fine: the queue tests it on current `main`. Update it only to resolve a real conflict.
- A pull request needs an independent review and green required checks (`source-checks`, `preflight`, `history-root`) on the exact reviewed head before it enters the queue.
- Never commit credentials, private hostnames or personal identities. `python3 scripts/verify-public-tree.py` catches some of it, not all.
- Security issues go through [`SECURITY.md`](SECURITY.md), not a public issue.
