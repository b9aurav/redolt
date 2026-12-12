---
name: git-clean-history
description: Enforces a structured Git branch hierarchy and clean, atomic commit history using Conventional Commits. Use whenever creating branches, planning multi-step code changes, staging files, writing commit messages, cleaning up work-in-progress commits, or preparing a branch for merge.
---

# Clean Git History & Branch Structure Workflow

Follow this procedure whenever modifying repository files or managing Git state.

## 1. Branch Structure & Naming

Never commit directly to `main` (or `master`). Always isolate work on a short-lived branch created from an up-to-date `main`.

### Branch Naming Convention
Format: `<type>/<short-kebab-description>`

* `feat/<scope-or-feature>` — New capability or milestone implementation (e.g., `feat/m1-blender-executor`, `feat/ir-schema`)
* `fix/<bug-summary>` — Bug fix or regression patch (e.g., `fix/camera-framing-math`)
* `refactor/<target>` — Internal restructuring with zero behavior change (e.g., `refactor/stage1-layout`)
* `test/<area>` — Adding or expanding test suites without changing production logic (e.g., `test/negative-error-codes`)
* `docs/<topic>` — Documentation, architecture specs, or template updates (e.g., `docs/open-questions`)
* `chore/<task>` — Tooling, CI, build scripts, or dependency updates (e.g., `chore/ci-boundary-check`)

### Starting a Task
1. Check current branch and working tree status:
   ```bash
   git status -sb
   ```
2. If currently on `main` (or on a branch belonging to an unrelated task), switch to `main`, pull latest changes, and create a new branch:
   ```bash
   git checkout main
   git pull --ff-only
   git checkout -b <type>/<short-kebab-description>
   ```
3. Keep one branch focused on **one cohesive task or milestone**. If an unrelated bug or refactor is discovered mid-task, either finish and commit the current work first or spin up a separate branch from `main`.

---

## 2. Atomic Commit Discipline

Every commit must represent **one logical, self-contained, passing unit of work**.

### Rules for Splitting Commits
* **Never mix refactoring with behavior changes.** Commit structural code moves first (`refactor(...)`), then commit the new feature or bug fix (`feat(...)` / `fix(...)`).
* **Separate core logic, tests, and generated artifacts when large:**
  1. Commit schema/IR or core module implementation (`feat(ir): ...`).
  2. Commit corresponding unit/integration tests (`test(ir): ...`)—or keep tightly coupled unit tests in the same commit only when the feature is small (< ~150 lines).
  3. Commit regenerated golden files or branding outputs separately (`chore(golden): ...`) so reviewers can inspect hand-written logic without noise.
* **Stage intentionally, never blindly:**
  * Avoid `git add .` or `git add -A` when unrelated edits exist in the working tree.
  * Stage specific files (`git add path/to/file`) or partial hunks (`git add -p`).
  * Always inspect `git diff --cached` before committing to verify no debug prints, temporary scripts, or unintended edits are staged.

---

## 3. Conventional Commit Message Format

Use the Conventional Commits specification:

```text
<type>(<optional-scope>): <imperative, lowercase summary under 72 chars>

<optional body: explain WHY the change was made, key invariants, or trade-offs>

<optional footer: Refs #123 or BREAKING CHANGE: ...>
```

### Allowed Types
* `feat` — New feature, milestone, or capability
* `fix` — Bug fix
* `refactor` — Code change that neither fixes a bug nor adds a feature
* `test` — Adding or updating tests
* `docs` — Documentation or spec changes
* `chore` — Build scripts, CI, dependencies, golden file regeneration
* `perf` — Performance optimization

### Style Rules
* Use **imperative mood** ("add", "fix", "enforce", "extract"—not "added", "fixes", "updating").
* Do not end the subject line with a period.
* Keep the subject line **<= 72 characters**; wrap body lines at **72 characters**.
* Never write vague messages like `update files`, `fix bug`, `wip`, or `changes`.

**Good Examples:**
* `feat(engine-ir): add pydantic v2 models and 6-decimal float rounding`
* `fix(blender): guard media_type before setting FFMPEG output format`
* `test(boundaries): verify stage 1 never imports bpy`
* `chore(branding): sync pyproject and docs templates via apply_branding`

---

## 4. Pre-Commit Verification Gate

Before running `git commit`, verify all of the following:
1. **Tests & Checks Pass:** Run the project test suite and any repo check scripts (e.g., `pytest`, `python scripts/apply_branding.py --check`). Never commit broken tests unless explicitly creating a reproduction test commit on a private feature branch.
2. **No Junk or Build Artifacts:** Confirm `__pycache__/`, `.pytest_cache/`, `*.egg-info/`, rendered `.mp4`/`.png` outputs, `.env` secrets, and temporary archives (`.zip`) are untracked and ignored in `.gitignore`.
3. **Diff Review:** Run `git diff --cached --stat` and `git diff --cached` to confirm every staged line belongs to the commit's single purpose.

---

## 5. History Cleanup & Merging

Before merging a feature branch into `main`:
1. **Sync with `main` via rebase** (keeps linear history without noisy merge commits):
   ```bash
   git fetch origin
   git rebase origin/main
   ```
2. **Clean up noisy intermediate commits:** If the branch contains `wip` or fixup commits, squash/reorder them into clean atomic commits using non-interactive reset or rebase (`git reset --soft <base-commit>` followed by clean atomic commits, or `git rebase -i`).
3. **Re-run the full test suite** after rebasing or squashing.
4. **Merge cleanly:**
   * Use fast-forward (`git merge --ff-only <branch>`) or squash-merge (`git merge --squash <branch>`) depending on whether the branch has multiple distinct milestone commits or a single logical feature.
   * Delete the merged feature branch locally (`git branch -d <branch>`).

---

## 6. Hard Safety Guardrails

* **Never** run `git push --force` on `main` or any shared branch. On a personal unmerged feature branch after a rebase, use `--force-with-lease` only when explicitly requested.
* **Never** amend or rewrite commits that have already been merged into `main`.
* **Never** commit credentials, API keys, `.env` files, or large binary media outputs.