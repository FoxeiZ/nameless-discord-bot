# Project Guidelines: nameless-discord-bot

## 1. Commenting Guidelines
* **No Emojis:** Do not use any emojis anywhere in the generated code, docstrings, or log messages (emojis are only permitted in end-user Discord UI display elements, such as embeds or buttons).
* **Minimal Comments:** Avoid unnecessary or redundant comments. Comments should only be used to explain complex logic or non-obvious design choices.
* **Lowercase One-Line Comments:** One-line comments must start with a lowercase letter (e.g., `# extract video data`, not `# Extract video data`).
    * *Exception:* If the first letter references a class, variable, or specific code element that is capitalized (e.g., `# SomeVar initialization`), you may start the comment with that capital letter.

## 2. Code Structure & Coding Standards
* **Single Responsibility:** Break down large functions into smaller, single-responsibility functions.
* **Strict Typing:** All functions must have fully typed parameters and return types, adhering to Pyright in strict mode (`typeCheckingMode = "strict"`). Use `typing.override` for method overrides, `typing.final` where appropriate, and avoid untyped structures.
* **Asynchronous I/O:** All I/O operations (database, network, file, Discord API) must be asynchronous using `async`/`await`.
* **Imports:** Use absolute imports for all internal modules (`ban-relative-imports = "all"` enforced by Ruff). Order: standard library -> third-party -> project (`nameless.*`).
* **Linting & Formatting:** Follow Ruff configurations (`ruff.toml` / `pyproject.toml`) with max line length 120 and NumPy docstring conventions for public APIs.

## 3. Logging Standards
* **No Emojis in Logs:** Ensure all log messages are clear, informative, and completely free of emojis.
* **Logging Module Only:** Use Python's standard `logging` module; never use `print()`. Console logging and formatting (timestamp, level, message) are initialized in `bootstrapper.py` via `discord.utils.setup_logging`.
* **Log Levels:**
    * `INFO`: Use to track significant lifecycle milestones and operations (e.g., command registration, guild syncing).
    * `DEBUG`: Use for fine-grained debugging details, cache hit/miss indicators, and intermediate payloads.
    * `WARNING`: Implement for non-critical issues or recoverable exceptions.
    * `ERROR`: Log unexpected exceptions with `exc_info=True`.

## 4. Environment & Package Management (`uv`)
* **Always Use `uv`:** ALWAYS execute Python-related tools and scripts with `uv`:
    * Start bot: `uv run python bootstrapper.py`
    * Run tests: `uv run pytest`
    * Lint (verify, never auto-fix): `uv run ruff check --no-fix .`
    * Lint (apply fixes, explicit step only): `uv run ruff check . --fix`
    * Format: `uv run ruff format .`
    * Type check: `uv run pyright`
    * Manage dependencies: `uv add <package>` or `uv sync`
* **Never Use Auto-Fix to Verify Lint:**
    * `pyproject.toml` sets `fix = true` under `[tool.ruff]`, so bare `uv run ruff check .` silently repairs files and prints `All checks passed!` even while real errors exist.
    * Verification MUST use `uv run ruff check --no-fix .` and MUST judge the result by its exit code and the reported error count, never by the word "passed".
    * `--fix` is a separate, deliberate step. Never combine verification and mutation in one command.
    * Report the verbatim final lines of the `--no-fix` output as evidence when claiming lint is green.

## 5. Script and Command Guidelines (Agent Operational Rules)
* **Strict Prohibition on Script-Based File Reading or Editing:**
    * **DO NOT use Python or any script to read, open, inspect, or edit files.**
    * ALWAYS use the built-in `read_file` tool to read files and line ranges.
    * ALWAYS use the built-in `edit_file` or `write_file` tools to modify or create files.
    * DO NOT write Python scripts (e.g., with `open()`, `os.walk`, or `readlines()`) to search or grep text; use standard CLI tools (`Select-String` in PowerShell, `grep`, or `rg`).
* **Permitted Scripting Exceptions:** Python scripts (run via `uv`) are strictly restricted to:
    1. Running commands that require complex shell escaping that would break multiline shell execution.
    2. Tasks that strictly require a language library (e.g., Pillow for image operations, Mutagen for audio tagging).

## 6. Evidence & Verification Standards (Anti-Hallucination)

* **Tool Calls Are the Only Evidence:** A claim about the repository is only valid if a tool call in the current session produced it. Recalled, summarized, or previously-generated text is not evidence.
* **Never Trust Compacted Summaries as Fact:** After context compaction or when resuming from checkpoint/notes files, re-read every file you intend to modify or cite. Summaries preserve intent and lose exact names, paths, and identifiers.
* **Markdown Links Are Not Verification:** Writing `[file](file:///...)` proves nothing and never raises an error. Only `read`, `glob`, `grep`, or a shell existence check counts.
* **Existence Proof Before Planning:** Before writing any plan, task list, or checklist that names a file, verify it exists and record the result, e.g. `Test-Path <path>`. If a file is expected but absent, stop and report the discrepancy instead of inventing a replacement path.
* **Cite Symbol Names From Source:** Class, function, and attribute names MUST be copied from a file read in the current session. Do not reconstruct them from memory or from what a sensible name would be.
* **Do Not Write Against Unverified Attributes:** Never write `self.bot.X` unless `X` was observed in `nameless/nameless.py`. Unconfirmed attributes fail at runtime, not at type-check time.
* **[x] Means Verified, Not Decided:** A checklist item may only be marked complete with an attached command and its verbatim output. "I implemented it" is not completion; "here is the passing command" is.
* **Report Exit Codes:** For every verification command, report the exit code or the summary line. `All checks passed!`, `0 errors`, and `SUCCESS` are only meaningful when the command that printed them was actually capable of failing.
* **Distinguish Absent From Removed:** Before claiming code was deleted or never existed, check history with `git log -- <path>` and `git log -S <symbol> -- <path>`. State which one applies.
* **Surface Contradictions Instead of Resolving Them Silently:** If a plan, note, or doc conflicts with the code, stop and report the conflict. Do not silently pick one and continue.

## 7. Architecture & References

* **Entrypoint:** `bootstrapper.py` -> loads environment and `nameless.toml` -> starts `Nameless` bot instance.
* **Configuration:** `nameless/config.py` defines the Pydantic models and `load_config()`. Note the known dual-instantiation defect: `config.py` builds a module-level `nameless_config` while `bootstrapper.py` builds a second instance, so `bot.config` and `nameless_config` are different objects. Treat `bot.config` as authoritative inside the bot; do not add new reads of the module-level singleton.
* **Database:** `nameless/db/` using async SQLModel (`db.get_session_context()`, `crud`, `repositories`). Models live in `nameless/db/models.py`.
* **Cache:** `nameless.custom.cache.nameless_cache` for file-backed key caching. Note persistence is flushed only on clean shutdown.
* **Command Layout:** Most cogs are single modules (`nameless/command/<name>.py`); `chatbot/`, `music/`, `music_downloader/` are packages. There is no `crossover/` package.
* **Subsystem Instructions:** There is currently no `.github/instructions/` directory. Do not reference or depend on it until it exists.
