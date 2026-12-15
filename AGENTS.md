# Project Guidelines: nameless-discord-bot

## Start Here & Documentation Map

- Documentation index and workstream rules: `.docs/README.md`
- Cross-workstream backlog index: `.docs/BACKLOGS.md` (current execution tracker: `.docs/music-downloader-migration/backlog.md`)
- Shared subsystem guidance: `.docs/instructions/` (`architecture.md`, `conventions.md`, `database.md`, `error-handling.md`, `music.md`)
- Workstream status: `.docs/<workstream>/plan.md`; findings: `investigations/`; postmortems: `corrections/`
- `.cache/` is not version controlled and must never hold source-of-truth documentation.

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
* **Verification Is Not a Fix Step:** `pyproject.toml` sets `fix = true` under `[tool.ruff]`, so a bare `uv run ruff check .` silently repairs files and prints `All checks passed!` anyway. Verification always runs `uv run ruff check --no-fix .` and is judged by its exit code, reported verbatim.
* **Run Verification Commands Separately:** Do not chain a lint, a type check and a test run with `;` or `&&` and read only the last output. Each command's exit code must be visible on its own, because the summary line of the last command hides the failure of the first.
* **Restore Scratch Edits From a Backup File, Never `git checkout -- <file>`:** To prove a test guards a defect, deliberately reintroduce the defect first. Save the original bytes to `<file>.revert_tmp`, apply the break, run the test, then write the backup back and delete it. `git checkout --` discards all uncommitted work in that file permanently.
* **Never `git stash` to Obtain a Baseline:** It moves the entire working tree, including work in progress, and depends on remembering to pop it. Measure a baseline from tool output or a temporary copy instead.
* **Prove a New Test Actually Guards the Fix:** After a fix, reintroduce the defect and confirm the new test fails. A test that passes identically before and after the fix documents nothing, and should be reported as such rather than counted as coverage.
* **A Module-Level Annotation Needs a Runtime Import:** Decorators, base classes, and any annotation evaluated at class-definition time cannot rely on an import placed under `TYPE_CHECKING`. `from __future__ import annotations` defers only signature annotations, so `class X(Protocol)` with `Protocol` imported under `TYPE_CHECKING` raises `NameError` at import and can break test collection.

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
* **Third-Party Defaults Are Read From the Installed Package:** A claim about a library's default argument, branch or event timing is only evidence when it comes from `inspect.signature` or `inspect.getsource` of the pinned version in the current session. Config comments and upstream docs are not evidence, and a remediation must name the guard that is actually false.
* **Surface Contradictions Instead of Resolving Them Silently:** If a plan, note, or doc conflicts with the code, stop and report the conflict. Do not silently pick one and continue.
* **Never Paste Live Chat Into Artifacts:** Describe a defect by its shape. Tests, docs, and commit messages must not contain real message text, usernames, display names, attachment filenames, CDN asset hashes, or message ids from a live channel; build a synthetic fixture that reproduces the shape instead. If the exact text feels necessary to explain the bug, the explanation is too weak, not the rule exempt.

## 7. Architecture & References

* **Entrypoint:** `bootstrapper.py` -> loads environment and `nameless.toml` -> starts `Nameless` bot instance.
* **Configuration:** `nameless/config.py` defines the Pydantic models and builds the single module-level `nameless_config` instance. `bootstrapper.py` imports that instance rather than calling `load_config()` again, so `bot.config is nameless_config` holds and is asserted by a regression test in `tests/test_lifecycle.py`. `load_config()` must run exactly once; do not add a second call site.
* **Database:** `nameless/db/` using async SQLModel. Access through the module-level `db` singleton (`db.get_session_context()`), with `crud` and `repositories` for queries. Tables live in `nameless/db/models/` (one module per domain, re-exported from `models/__init__.py` so they register on the shared metadata), and queries in `nameless/db/repositories/`. `db` is a module-level singleton by design, and tests substitute it by calling `db.init(url)` against a temporary file. Cogs receive `bot: Nameless` for configuration only; there is no per-instance engine attribute. Schema changes require an Alembic revision in `alembic/versions/` — `create_all` is gone, and models must not use `from __future__ import annotations` because it breaks SQLModel relationship resolution. Table, column and index parity between the migrations and the models is asserted by `tests/test_migrations.py`, all three derived from `metadata.tables` so adding a model needs no test edit.
* **Cache:** `nameless.custom.track_cache.track_info_cache` memoizes yt-dlp track metadata in a bounded in-memory `TTLCache`, one cache per decorated function. There is no disk-backed cache. A cache is only safe when its contents are re-derivable from an authority; anything else is a second database. Keys are built by binding the call to the signature, so positional and keyword forms agree, `self` and `ctx` are excluded, and a call with an unhashable argument runs uncached rather than colliding. Results are shared by reference, so a caller must not mutate a returned value. `tests/test_track_cache.py` covers the key behaviour.
* **Command Layout:** Most cogs are single modules (`nameless/command/<name>.py`); `chatbot/`, `music/`, `music_downloader/` are packages.
* **Cog Registration Contract:** A cog is gated by the config section named after its module (`nameless/command/honeypot.py` → `[honeypot]`); there is no separate list or declared key. That coupling is enforced by `tests/test_cog_contract.py`, which fails if a cog module has no matching section — so renaming a file without renaming its section breaks the build rather than silently re-enabling the cog. A cog whose only setting is `enabled` uses the shared `NamelessToggleConfig`; one that needs real fields gets its own `NamelessCogConfig` subclass. A cog also declares `REQUIRES_FULL_RESTART` at module scope, stating whether `reload_extension` is unsafe for it; `music`, `music_downloader` and `chatbot` set it `True` and `/reload_commands` skips them.
* **Development Supervisor:** `dev.py` watches `nameless/` and the two config files, restarting the bot as a child process on change. Run `uv run python dev.py`. Config is read once at import, so a restart is what makes a `nameless.toml` edit take effect. The watcher is deliberately outside the bot process — an in-loop watcher cannot replace the process image without dying itself, and would have to bridge `watchdog`'s worker thread into the event loop.
* **Chatbot Tools:** `nameless/command/chatbot/tools.py` holds a frozen `ToolSpec` (name, description, JSON schema, handler, `announce`) and `build_tool_registry`, which is called once from `ChatbotService.__init__`. `ToolHandler` currently receives only the model's JSON arguments, so a handler that needs Discord context requires threading a context object through `generate_response` → `_run_tool_loop` → `_execute_tool_call`; the only production call site holding a live `discord.Message` is `cog._respond` (`cog.py:1254`), and tests call `generate_response` directly, so any new parameter needs a default. `announce=False` on a spec means the loop will not send an interim line for that tool. Tool definitions are sent on every request, so they cost tokens whether called or not; tool *results* are the real budget risk. Results are never persisted — only the bot's final reply reaches the database. `[chatbot.tools] max_rounds` bounds how many times the accumulated conversation is resent.
* **Discord Intents:** `nameless/nameless.py:31-33` starts from `discord.Intents.default()` and enables `message_content` and `members`, both privileged. The bot boots today, so both are already granted in the developer portal; a privileged intent that is declared but not granted fails the handshake with close code 4014, which `discord` raises as `PrivilegedIntentsRequired`. `presences` is deliberately off, so online status and activity text are unavailable. Intents govern what the bot receives; they do not grant permission inside a channel, so a lookup can still fail with `discord.Forbidden` and that case must be distinguished from "no results".
* **Subsystem Instructions:** Shared tool-neutral guidance lives in `.docs/instructions/` (`architecture.md`, `conventions.md`, `database.md`, `error-handling.md`, `music.md`). Do not restore a vendor-specific instruction directory.
* **Music Downloader:** `yt-dlp` is the only audio acquisition engine. Spotify, Deezer, Apple Music, Tidal, and Qobuz are metadata-only conversion inputs; never add them as audio providers. Runtime guide: `.docs/music-downloader-migration/runtime.md`.
* **SponsorBlock & YouTube Chapters (`music/`):** `nameless/command/music/bin/Lavalink.jar` loads `sponsorblock-plugin 3.0.1` alongside `youtube-plugin 1.18.2`. `CustomPlayer.set_sponsorblock_categories()` calls `node._session.request(...)` directly because `pomice.Node.send()` converts `[]` to `{}`. Disabling SponsorBlock (`mode == "off"` / 0 categories) **must** send `DELETE .../sponsorblock/categories` rather than `PUT` with `[]`: `SponsorBlockPlugin$PlayerListener.onTrackStart` treats an empty `Set` as active and requests `?categories=%5B%5D`, causing SponsorBlock API HTTP 400 on every YouTube track start. Two upstream `sponsorblock-plugin 3.0.1` limits apply: (1) deleting categories causes `onTrackStart` to return before chapter extraction (chapters only load when SponsorBlock mode is non-`off`), and (2) `ChaptersLoaded` can arrive either before `TrackStartEvent` or while `send_to_trigger_channel()` awaits Discord HTTP (`disable_last_control_view()` clears `_last_control_message` mid-send), so `on_pomice_track_start()` checks `player.current_chapter` after sending and refreshes `sent_message` if needed.

## 8. Documentation Workflow (`.docs`)

`.docs/` is a **separate Git repository**, listed in the parent `.gitignore`. It never enters application history, so add, commit, and diff docs with `git -C .docs ...`, never with a parent-repo `git add`.

* **One folder per workstream.** Never scatter planning files into `.docs/` root. The root holds the index `README.md`, the shared backlog index `BACKLOGS.md`, and the shared `instructions/` directory; workstream planning files stay inside their workstream folder.
* **Folder shape is fixed:** `<workstream>/plan.md`, `<workstream>/investigations/`, `<workstream>/corrections/`. A workstream's status lives in its `plan.md` and nowhere else.
* **Current workstreams:** `architecture-rework/`, `chatbot-personality/`, `chatbot-security/`, `codebase/`, `discord-tools/`, `music-downloader-migration/`, `music-player-rework/`, `remote-deployment/` (source of truth: `.docs/README.md`).
* **Add a workstream** by creating the folder with all three entries and listing it in `.docs/README.md`. Create `investigations/` and `corrections/` even if empty, so the shape is predictable.
* **Update the index whenever you add a folder or move a file.** A doc that is not in `.docs/README.md` will not be found.
* **Rename or move with `git -C .docs mv`,** never a plain filesystem move, or history is lost.
* **Investigations are append-only.** A finding once written is not edited. New findings get a new file; corrections get an entry under `corrections/`.
* **Every commit message says what changed and why,** especially when a status flips. See `.docs/README.md`.

### Traceback procedure (when something went wrong)

When a claim turns out false, a fix regresses, or a plan drifts from the code, do all of the following in order:

1. **Establish the timeline before changing anything.** Use file timestamps and `git -C .docs log`, and check whether the error exists in `HEAD`, in the working tree, or only in a summary artifact.
2. **Classify the error.** Distinguish *drifted* (was true, a later summary or rename made it false) from *fabricated* (never true). For "removed versus never existed", use `git log -- <path>` and `git log -S <symbol> -- <path>`. State which applies.
3. **Record the evidence, not the conclusion.** Paste the command and its verbatim output, including exit codes. A path claim needs `Test-Path` output; a symbol claim needs the `grep` result.
4. **Write `corrections/<YYYY-MM-DD>-<slug>.md`** in the owning workstream, covering: symptom, how it was traced, root cause, corrective action taken, and what remains open.
5. **Fix the status row in `plan.md`** in the same commit as the correction entry, so the plan and its postmortem never disagree.
6. **Add a prevention step** to the correction entry if the failure could recur. If it is general, promote it into section 6 of this file.
7. **Commit with a message naming the affected IDs** (for example `docs(plan): correct COG-04 status after false completion claim`).

Never resolve a contradiction by quietly editing one side. If the code and the plan disagree, report it and record which one changed.

### Session notes and the agent brain are not evidence

`checkpoint_NN_*.md` and `compaction_notes.md` are **per-conversation resume state**, not project documentation. Keep them there; do not copy them into `.docs/`.

* They are rewritten every milestone, so they cannot serve as shared history.
* They are the exact artifact class that produced the confirmed drift. `compaction_notes.md` was correct, the plan written from it was not.
* **They are never a citation.** A checkpoint may assert that a subsystem is complete; only a command in the current session may prove it.
* Anything durable from a checkpoint — a verified finding, a decision with rationale, a correction — is promoted into the owning workstream folder with a real commit. The checkpoint itself stays ephemeral.

