# 🤝 Contributing

## 🧭 Before you start

- Check whether an issue or change already covers the topic.
- Issues follow one shape and one set of labels, described in
  [docs/ISSUES.md](docs/ISSUES.md); those labeled `good first issue` are
  a good place to start, and are also listed on
  [Up For Grabs](https://up-for-grabs.net/).
- A first contribution starts with a `good first issue` or a
  `size: small` issue; larger ones open up once a first pull request
  is merged.
- Open a discussion before a significant structural change.
- Keep each contribution focused on one verifiable need.
- Never include secrets, credentials or private data, in code, tests,
  documentation or commit messages.

## ⚙️ Setup

```bash
git clone https://github.com/LECOQQ/qbit-ops.git
cd qbit-ops
make install
```

## 🔁 Daily workflow

```bash
poetry run pytest tests/test_doctor.py -k compatibility
make check-fast
make check
```

Useful targets:

```bash
make test-tui
make clean
make test-docker QBIT_MATRIX_ID=qbit-5.2.3
make test-docker
```

Docker compatibility tests are opt-in and are not part of normal pull-request CI.

[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) is the full reference: test tiers,
security scans, release and publishing.

## 📏 Rules worth preserving

- 🧪 Mutating commands stay dry-run by default.
- 🎯 Mutations target canonical hashes, not fuzzy names.
- 🔒 Raw tracker credentials must not appear in ordinary output.
- ♻️ CLI and TUI share feature logic rather than reimplement it.
- 🧩 Compatibility claims remain limited to exact tested evidence.
- 📟 The command line follows the [Command Line Interface Guidelines](https://clig.dev): a new command answers `-h` and shows an example.

## 📝 Commits

Use Conventional Commits:

```text
feat: add a feature
fix: correct a bug
refactor: reorganize without behavior changes
docs: update documentation
test: improve tests
```

Run `make check` before opening a pull request.

## 🤖 AI-assisted and agent pull requests

Pull requests written with an AI assistant, or by an agent someone
drives, are welcome, held to the same bar as any other:

- Comment on the issue first, and wait until it is assigned to you
  before opening a pull request, so nobody fixes the same thing twice.
- One open pull request per contributor at a time.
- You answer the review yourself and own every line, whoever typed it.
- This project looks for people, not pipelines: an account that opens
  pull requests in series across many repositories may get neither an
  answer nor an assignment.
- If an agent wrote most of the change, say in "Notes" which agent,
  model and harness you used: the setups people run are genuinely
  interesting.

## ⚖️ Contribution license

By contributing, you agree that your contribution may be distributed under
the project license in [LICENSE](LICENSE).

## ⭐ One last thing

How did you come across qbit-ops? A word about it in your first pull
request is always welcome.

If you found qbit-ops useful, a star would help other people find it.
