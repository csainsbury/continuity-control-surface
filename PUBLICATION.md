# Clean public repository export

The private development repository contains pre-publication history that must not be published or
rewritten. Export only the sanitized checkpoint tree into a new repository named
`continuity-control-surface`.

## 1. Verify the private checkpoint

Run these commands in the private repository and require a clean result before export:

```bash
git status --short
uv run pytest
uv run ruff check .
uv run ruff format --check .
git diff --exit-code -- src/pccp schemas
```

## 2. Export tracked files without history

From the parent directory of the private repository:

```bash
export PRIVATE_REPO=/path/to/private-checkpoint
mkdir continuity-control-surface
git -C "$PRIVATE_REPO" archive HEAD | tar -x -C continuity-control-surface
cd continuity-control-surface
```

`git archive` exports the committed tree only. It does not copy `.git`, ignored databases, caches,
local demo output, or the private commit graph.

## 3. Scan the exported tree

```bash
rg -n -f /path/to/private-publication-denylist.txt .
rg -n 'sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN (RSA |OPENSSH )?PRIVATE KEY' .
test ! -e NOTICE
```

Create the denylist outside both repositories and include every known private project name, system
name, absolute-path fragment, and scientific identifier. Both `rg` commands must return no matches. The
repository intentionally contains synthetic invalid Bearer values in privacy-rejection tests; they
are test sentinels, not credentials. The length bounds also avoid treating ordinary identifiers
such as `task-event` as API keys.

## 4. Create the clean public history

```bash
git init -b main
git config user.name "PUBLIC_AUTHOR_NAME"
git config user.email "PUBLIC_AUTHOR_EMAIL"
git add .
git commit -m "Initial public Control Surface release"
git log --oneline --decorate
```

Replace both identity placeholders with the intended public author identity before committing. The
log must contain only the new public release commit. Verify the exported checkout again before
creating or pushing a remote:

```bash
uv sync --all-groups
uv run pytest
uv run surface judge-demo
```

Publishing is a separate human action. Do not add a remote or push from the private repository.
