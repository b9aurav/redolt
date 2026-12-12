---
trigger: always_on
---

# Git Hygiene Invariants

* **Branch isolation:** Never make commits directly on `main`. Before editing files for a new task or milestone, ensure you are on a descriptive branch (`feat/...`, `fix/...`, `refactor/...`, `test/...`, `docs/...`, `chore/...`) branched from up-to-date `main`.
* **Atomic commits:** Keep each commit focused on one logical change. Separate refactors, core implementation, tests, and generated golden artifacts into distinct commits.
* **Conventional Commits:** Format all commit messages as `<type>(<scope>): <imperative summary>` (<= 72 chars, no trailing period). Never use vague messages like `wip` or `update`.
* **Verify before committing:** Run tests and repository check scripts before every `git commit`, inspect `git diff --cached`, and never stage caches, virtual environments, secrets, or rendered binary outputs.
* **History safety:** Never force-push `main` or rewrite published history.