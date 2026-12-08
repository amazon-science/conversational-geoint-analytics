---
name: commit
description: Interactive commit assistant — curates files and creates conventional commit
---

Build a well-structured conventional commit from the current working tree changes. Ensures the branch name aligns with the change, then offers to push.

## Context

Current branch:
!`git branch --show-current`

Uncommitted changes (staged and unstaged):
!`git status --short`

Recent commit history (for style reference):
!`git log --oneline -10`

## Procedure

### Step 0: Validate branch

Check if the current branch name aligns with the changes being committed.

**Protected branches** (never commit directly):
- `mainline`, `main`, `master`

If on a protected branch, ask the user what branch to create before proceeding. Suggest a name based on the changes (e.g., `fix/xylem-query-timeout`).

**Branch naming convention**: `<type>/<scope>-<short-description>`

Examples:
- `feat/entmoot-session-caching`
- `fix/xylem-query-timeout`
- `refactor/heartwood-timeout-defaults`
- `chore/ci-lint-cache`

If the current branch name doesn't match the nature of the changes (e.g., committing a `fix` on a `feat/` branch, or the scope is wrong), flag it:

> "You're on `feat/air-gapped-deployment` but this looks like a `fix(infra)` change. Want to continue here, or create a new branch?"

Only flag genuine mismatches — don't be pedantic about minor wording differences.

### Step 1: Analyze all changes

Get the full picture of what changed:

```bash
git diff --stat HEAD
```

```bash
git diff --name-only HEAD
```

Read every changed file's diff to understand the nature of each change:

```bash
git diff HEAD
```

For any new untracked files, read them in full to understand what they add.

### Step 2: Categorize and group changes

Group the changes by component and purpose. Determine:

1. **Commit type** — Based on the dominant change:
   - `feat` — New functionality
   - `fix` — Bug fix
   - `docs` — Documentation only
   - `refactor` — Code restructuring without behavior change
   - `test` — Adding or updating tests only
   - `chore` — Build, deps, CI, config
   - `ci` — CI/CD pipeline changes

2. **Scope** — The primary component affected:
   - `heartwood` — Core/shared library
   - `xylem` — Data transport/gateway
   - `roots` — MCP server integrations (use `roots:<sub>` for specific servers like `roots:esri`, `roots:ogc`, `roots:analytics`, `roots:geospatial`)
   - `entmoot` — Agent orchestration
   - `warden` — Authorization
   - `infra` — Infrastructure/Helm/CDK/k3s
   - `ui` — Frontend (Fangorn UI)
   - `eval` — Evaluation framework
   - `ci` — CI/CD pipeline
   - Omit scope if changes span many components equally (e.g., `docs: ...`)
   - Use `|` for dual-scope when two components are equally affected (e.g., `feat[xylem|entmoot]: ...`)

3. **Subject line** — Imperative mood, lowercase, no period, describes the "what" concisely. Match the style from recent commits above.

4. **Body** (optional) — If the change is complex (touches >5 files or has architectural implications), write a body explaining the "why" and key decisions. Use bullet points for lists of related changes.

### Step 3: Present the commit plan

Present a summary to the user showing:

**Files to include:**
- List each file with a one-line description of what changed and why
- Flag any files that might NOT belong in this commit (e.g., unrelated formatting changes, scratch files, .env files, credentials)
- Flag any files in `scratch/` — these should almost never be committed

**Files to exclude:**
- List files that should NOT be committed (scratch files, local config, generated artifacts)
- Explain why each is excluded

**Proposed commit message:**
```
type(scope): subject line here

Optional body explaining the why.
- Bullet points for complex changes
- Key architectural decisions
```

Ask: "Does this look right? Should I add/remove any files or adjust the message?"

Wait for the user to confirm or adjust before proceeding.

### Step 4: Stage files and commit

Stage only the files that belong in this commit:

```bash
git add <file1> <file2> ...
```

NEVER use `git add -A` or `git add .` — always add specific files by name.

Verify what's staged:

```bash
git status
```

Present the final staged state to the user. Ask: "Ready to commit?"

After confirmation, create the commit:

```bash
git commit -m "type(scope): subject line

Optional body here.
"
```

### Step 5: Post-commit verification

```bash
git log --oneline -3
```

```bash
git status
```

Report:
- The commit hash and message
- Any remaining uncommitted changes

### Step 6: Offer to push

After the commit succeeds, ask whether to push the branch:

```bash
git push -u origin $(git branch --show-current)
```

Report the pushed branch when done.

## Guardrails

- NEVER commit files containing secrets (.env, credentials.json, *.pem, *.key)
- NEVER commit files in `scratch/` unless the user explicitly confirms
- NEVER use `git add -A` or `git add .`
- NEVER amend a previous commit — always create a new commit
- NEVER skip pre-commit hooks (no `--no-verify`)
- If pre-commit hooks fail, fix the issues and create a NEW commit (do not amend)
- If unsure about including a file, ask the user
- Keep subject lines under 72 characters
- NEVER add a `Co-Authored-By` trailer or any attribution trailer to the commit message
