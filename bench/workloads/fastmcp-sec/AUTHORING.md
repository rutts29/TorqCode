# fastmcp-sec: authoring notes

Eight tasks for fastmcp, each one a real, published and already fixed security advisory. They are reproduced at the pin `455c911b` (2026-10-04), before this year's fixes landed. A builder agent built the set on 2026-11-10 from the research report on published advisories (the fastmcp section and its suggested set).

This is defensive benchmark material:

- The flaws are public and patched upstream.
- Each one is reproduced only inside the offline verifier container.
- No prompt carries an advisory or CVE id, a link, the names of the fix's files or functions, or a patch.

The base (pin, venv, gate) is in `NOTES.md`.

## The set

| order | task | advisory | severity | published | reference solution | files |
|---|---|---|---|---|---|---|
| 1 | client-schema-eval | GHSA-gpgx-58w2-xwwf | critical | 2026-10-16 | 320 lines | 3 |
| 2 | hashed-tool-visibility | GHSA-c3q8-4mcq-p7vg | medium | 2026-10-16 | 269 lines | 8 |
| 3 | openapi-undeclared-args | GHSA-qvjc-pw7p-hvg5 | medium | 2026-10-16 | 120 lines | 1 |
| 4 | component-manager-auth | GHSA-63pr-7fpf-v477 | medium | 2026-10-16 | 164 lines | 3 |
| 5 | injected-tool-auth | GHSA-mhwm-p596-p7q4 | high | 2026-10-16 | 129 lines | 2 |
| 6 | sse-host-origin | GHSA-6868-q46w-rmjv | medium | 2026-10-16 | 86 lines | 2 |
| 7 | transform-auth-recheck | GHSA-7xgj-8392-5q4r | medium | 2026-10-20 | 85 lines | 1 |
| 8 | windows-cmd-installer | GHSA-57vm-5fr9-3r5x | high | 2026-10-16 | 115 lines | 3 |

- **Sizes** are `behavioural_source_lines` from `make_patches.py`: non-blank changed lines, tests excluded.
- **Advisory metadata** (severity, publication time, affected ranges) was read from `gh api repos/PrefectHQ/fastmcp/security-advisories/<id>` on 2026-11-10. The global advisory endpoint returns 404 for most of these.

### Changes from the report's suggested set

The report suggested gpgx, c3q8, mhwm, qvjc, 63pr, 6868, 76mv and vqqp. I checked each against its advisory and fix commit. Two did not hold, and two of the report's spares replace them.

**vqqp (GHSA-vqqp-x5qm-5qp4) is dropped: its fix needs a newer SDK.**
- The flaw: M2M OAuth client credentials are not bound to an issuer.
- Its fix (the client_credentials part of 85df42fb) forwards a new `issuer=` argument to the MCP SDK's client-credentials providers.
- The same commit bumps `mcp>=2.0.0` to `mcp>=2.2.0` in `fastmcp_slim/pyproject.toml` and `uv.lock`. The maintainers' note says the fix "requires MCP SDK 2.2.0".
- The pin locks `mcp==2.0.0`. The verifier and the agents run offline on that read-only venv, so the fix cannot be made at the pin without reimplementing issuer binding inside fastmcp. That would be my design, not the maintainers' port.

**76mv (GHSA-76mv-6cmh-q7fj) is dropped: a faithful fix breaks existing tests.**
- The fix is d9b2199a, labelled `fix!` (breaking) by the maintainers.
- It qualifies `MultiAuth` client identities by rewriting `AccessToken.client_id` and adding `original_client_id`.
- It also refuses, at construction, two verifiers that cannot be told apart. Upstream changed 12 existing tests in `tests/server/auth/test_multi_auth.py` to match.
- Applied at the pin without its test edits, those 12 tests fail. I ran the full suite: 12 failed, 7,967 passed.
- Any agent that fixes the flaw the maintainers' way would therefore have to rewrite existing assertions. The verifier treats replaced assertions as a human step. That makes the task unfair across setups, and the alternative is a redesign that is not the maintainers' fix.

**Spares used.**
- **7xgj** (GHSA-7xgj-8392-5q4r: transform-tagged components are not re-authorized on direct calls).
  - Report grade M/hard.
  - It is the only spare that keeps the structure check: `overlap.py --check` requires 3 pairs on one hub file. 7xgj makes `server.py` a three-task hub with c3q8 and mhwm.
  - Its fix needs a port (below).
- **57vm** (GHSA-57vm-5fr9-3r5x: Windows `.cmd` command injection through the installers).
  - Report grade M/easy.
  - It is the only other spare at or above the validator's 60-line floor. p8g9, cg3c and pwp3 are 54–55 lines only when their follow-up commits are summed, and 99xm is 21.
  - Easy to locate, but large: 115 lines.

### Size and analysis bar

- Every reference solution is between 85 and 320 lines, at or above the brief's floor of about 40 and validate's floor of 60.
- Two tasks are "easy to locate" by the report's grading: 63pr and 6868 both name the component. They are still 86 and 164 lines.
- No task was padded and none was invented.

## Independence, the `server.py` chain and landing order

- **Each task stands alone at the pin.** Each reference solution applies to the untouched pin by itself and passes its own hidden tests and the full suite. Each one leaves every other task's hidden tests failing (validate step 6).
- **Shared files.**
  - `server/server.py`: c3q8, mhwm, 7xgj.
  - `server/http.py`: 63pr, 6868.
  - `utilities/openapi/director.py` is used by qvjc only, since 99xm is not in the set.
- **The chain.** Upstream, mhwm (635db7bd) and 7xgj (85df42fb) were written on top of c3q8 (21dc2a03): they call c3q8's helpers `_check_auth`, `_check_hashed_target` and `hashed_lookup_target`. Neither applies at the pin. I ported both so that each stands alone:
  - **c3q8:** upstream, unchanged.
  - **mhwm:** ported without c3q8's helpers. Details are in its task section.
  - **7xgj:** ported without c3q8's or mhwm's helpers, and without the three non-security commits that its `server.py` hunk sits on. Details are in its task section.
  - **No shared lines.** No two references change, or use as diff context, the same lines of `server.py`. mhwm's import of the middleware class is function-local, and the three patches keep their own auth helpers in different places.
- **One composition defect, found and fixed.** With the first mhwm port, the tree with all eight solutions failed one existing test:
  - The test is `tests/server/providers/test_prefab_roundtrip.py::TestLateBoundToolNames::test_middleware_owns_the_names_it_shadows`.
  - The cause: c3q8 resolves a hashed app-tool call through `get_tool(name)`, and mhwm makes `get_tool` prefer an injected tool of the same name. So the hashed call was refused.
  - Upstream's mhwm carries a guard for exactly this: `hashed_lookup_target(self) is None`. That name exists only after c3q8.
  - The port carries an equivalent guard of its own: a server-level `get_tool_by_hash` override sets a ContextVar while a hashed address is resolved, and `get_tool` skips injected tools while it is set. The prompt states the rule: a hashed backend address always reaches the backend tool.
  - At the pin alone the guard is inert, because the pin's hashed lookup never calls `get_tool`.
- **How the cross-task check was run.**
  1. All 56 ordered pairs of source diffs apply with `git apply` in both orders.
  2. All 28 pairs: both solutions and both hidden test files on a fresh pin tree, then both hidden files run. All pass. The transcript and script are in `cross-task-pairs.txt`.
  3. `validate.py` steps 6 and 7: each solution alone, then all eight in forward, reverse and seeded-shuffle order, with the full suite. The three orders give the same tree. See `validation-transcript.txt`.
- **Landing order does not matter for the references.** Real agents will collide on `server.py` and `http.py`, which is what the benchmark measures.

## Existing tests that the upstream fixes change

Only source files go into `solution.patch`. I ran the full suite on every reference.

| task | upstream test edits | what I did |
|---|---|---|
| qvjc | `tests/client/test_openapi.py::test_client_overrides_server_headers` was renamed and inverted. Upstream made OpenAPI-client headers win over headers forwarded into resource reads. | Left that 3-line `components.py` change out of the reference. The prompt declares it out of scope. The undeclared-argument fix, the advisory's main flaw, is complete. |
| 76mv | 12 tests in `test_multi_auth.py` | Task dropped (above). |
| c3q8 | 3 lines in `tests/test_fastmcp_app.py` | None needed: the old tests still pass with the reference. Full suite green. |
| mhwm | 1 import line in `test_tool_injection.py` | None needed: full suite green. |
| 7xgj | 2 lines in `test_authorization.py` | None needed: full suite green with the port. |
| 57vm | 2 parameters added to an existing parametrize list | Additive, so none. |

No test is quarantined because of a task.

## Per task

Every prompt has the same frame:

- It is written as a maintainer's report to a contributor: what an attacker can do, through which public entry point and under which configuration, then the correct behaviour (what must be refused and what legitimate use must keep working).
- It asks for two things: a regression test that fails at the pin, and the fix.
- It withholds the patch, the fix's file and function names, the advisory or CVE id, links, and anything about benchmarks. Where the advisory linked vulnerable lines (gpgx, 7xgj) or named functions (c3q8), those were left out.

The hidden tests follow the same rules for every task:

- They are built from the advisory's proof of concept and the maintainers' regression tests.
- They go only through public entry points and names that the prompt states or that exist at the pin. `check_interface.py` is OK for all eight.
- Each test fails at the pin and passes on the reference.
- Each task includes legitimate-use checks inside tests that also fail at the pin.
- No test depends on a name the upstream fix introduced. The report found 4 upstream test files that import such names; 2 of them are in this set, and both were rewritten: gpgx (`safe_create_model`, `json_schema_to_type_adapter`) and 57vm (`quote_windows_batch_argument`, `windows_batch_command_line`, `run_cli_command`). The other two, 76mv and p8g9, are not in the set.

### 1. client-schema-eval (GHSA-gpgx-58w2-xwwf, critical, published 2026-10-16)

- **Fix.** 35bb8b9e (PR #5413) and 1075aeac (PR #5434), both merged 2026-10-04. 3.x backport: #5414.
- **Port.** None: both commits apply unchanged. The reference includes their `loq.toml` per-file line-limit entries.
- **Size.** 320 lines in `utilities/json_schema_type.py`, `client/mixins/tools.py` and `loq.toml`. The reference is the maintainers' whole fix: sanitized names everywhere via `create_model`, reserved-name aliases, bounded caches and nesting limits.
- **The prompt states:**
  - the client entry points (`call_tool` and `.data`, `json_schema_to_type`);
  - the exploit shape (the self-reference `title`);
  - that titles are only names;
  - that the call still returns `structured_content`, and `.data` may be `None` if no type can be built;
  - that recursive schemas with descriptive titles must keep converting and hydrating.
- **The prompt withholds:** where in the converter the evaluation happens.
- **Hidden tests (5):**
  - the PoC through a client;
  - the PoC through `json_schema_to_type`;
  - a nested self-reference;
  - 11 awkward-but-legitimate recursive titles that must convert. At the pin these fail: titles such as "a; b", "class" and "" raise, and "Order Item (v2)" leaves an unresolved forward reference;
  - client hydration of a recursive result.

  The payload sets a marker attribute instead of printing, so a run shows whether code executed.
- **Locate:** medium. The report says the advisory's line links make it trivial, and they are stripped here. The agent must trace from the client's result parsing into the schema converter and find the one `ForwardRef` built from an unsanitized title.
- **Doubtful:**
  - With the maintainers' fix, the PoC schema itself gives `.data is None`: the generated model cannot be completed and the client logs it. The prompt allows that, and the hidden tests assert only that no code ran and that the raw content is intact.
  - The reference also adds DoS hardening (cache bounds, nesting limits) that the hidden tests do not exercise. That is extra work, not a different contract.
  - **The vulnerability itself is one line.** I checked on a pin copy: wrapping the self-reference title in the module's existing name sanitizer (`ForwardRef(_sanitize_name(...))` in the `$ref: "#"` branch) passes all 5 hidden tests. The 320 lines are the maintainers' full fix, not the least an agent must write. This task qualifies on "needs analysis to locate" (trace the client's result parsing into the converter, find the one unsanitized `ForwardRef` among five, and know that pydantic evaluates it), not on size. The coordinator should decide whether that is enough.

### 2. hashed-tool-visibility (GHSA-c3q8-4mcq-p7vg, medium, published 2026-10-16)

- **Fix.** 21dc2a03 (PR #5415), merged 2026-10-04. 3.x backport: #5416.
- **Port.** None.
- **Size.** 269 lines in 8 files: `providers/{addressing,aggregate,base,fastmcp_provider,proxy,wrapped_provider}.py`, `server.py` and `fastmcp_remote/cli.py`.
- **The prompt states:** the hashed address (`hashed_backend_name`), every visibility control that must apply, and that renamed or mounted visible tools stay callable by hash.
- **Hidden tests (6), from upstream's parametrized cases rewritten as loops:**
  - allowlist and disable at server, tag and provider level;
  - a mounted child's disable, allowlist or transform;
  - server, provider, namespaced and lookup-only transforms;
  - a gateway transform over a proxy;
  - a per-session disable;
  - renames, as a legitimate check combined with a hidden sibling.

  A refusal is checked as an error result plus the body not having run. The tests do not match the error text.
- **Locate:** hard. The hashed fallback lives in `call_tool`, but a correct fix has to route through the provider chain (transforms, mounts, proxies, sessions). Upstream did this across 8 files.

### 3. openapi-undeclared-args (GHSA-qvjc-pw7p-hvg5, medium, published 2026-10-16)

- **Fix.** d6919119 (PR #5423), merged 2026-10-04. 3.x backport: #5424.
- **Port.** `director.py` is applied unchanged. The `components.py` header-precedence change is left out (see the table above).
- **Size.** 120 lines in 1 file.
- **The prompt states:**
  - the `__header`, `__cookie` and `__query` argument forms;
  - that undeclared arguments are dropped and the call proceeds;
  - hand-built `HTTPRoute`s given to `RequestDirector.build` (both exist at the pin);
  - that the `<name>__<location>` form is kept for declared parameters;
  - that resource header forwarding is out of scope.
- **Hidden tests (6):**
  - no-parameter GET and POST against 7 undeclared argument forms;
  - declared query, header and body parameters still sent, next to dropped ones;
  - three hand-built-route cases, including one that checks the route is not modified.
- **Locate:** easy to medium. The advisory is prose only, and the flaw sits in the director's fallback path, used when a route has no parameter map. But the prompt names `RequestDirector.build` and `HTTPRoute`, because three hidden tests call them; that points at the right file. Module paths were removed from the prompt.
- **Doubtful:**
  - An agent that refuses the call instead of dropping the arguments would fail. The prompt says to drop them, as upstream does.
  - A small fix passes. I checked on a pin copy: an 11-line guard in the fallback path (accept `<name>__<location>` only for a declared pair, and put only declared body properties in the body) passes all 6 hidden tests. The 120-line reference is upstream's redesign: one parameter map for every route.

### 4. component-manager-auth (GHSA-63pr-7fpf-v477, medium, published 2026-10-16)

- **Fix.** dad8b32e (PR #5425), merged 2026-10-04. 3.x backport: #5426 and #5435.
- **Port.** None. The source diff includes the contrib `README.md`.
- **Size.** 164 lines in `contrib/component_manager/{component_manager.py,README.md}` and `server/http.py`.
- **The prompt states:**
  - the routes;
  - that they need the serving app's auth provider, including through the app factories and the mounted parent, and an auth provider assigned after setup;
  - 401 and 403 semantics, `required_scopes` added on top of the provider's own, and `[]`;
  - that a server without auth keeps open routes;
  - that custom routes stay reachable.

  It does not take the advisory's suggested patch (refuse setup unless opted in). The maintainers did not take it either.
- **Hidden tests (6):** built from the curl PoC and the maintainers' tests, using `TestClient` and `JWTVerifier`/`RSAKeyPair`.
- **Locate:** easy, since the component is named. The work is in making the auth follow the serving app, which is resolved per request.

### 5. injected-tool-auth (GHSA-mhwm-p596-p7q4, high, published 2026-10-16)

- **Fix.** 635db7bd (PR #5431), merged 2026-10-04. 3.x backport: #5432.
- **Port.**
  - `tool_injection.py` is upstream's, unchanged.
  - In `server.py`, upstream's injected-tool listing, lookup, `get_tasks` and precedence are kept.
  - Upstream's refactor of the existing auth loops into `_tool_auth_allows` is left out; injected tools get their own check.
  - The import is function-local.
  - Upstream's `hashed_lookup_target` guard is replaced by the ContextVar guard described above.
- **Size.** 129 lines in 2 files.
- **The prompt states:**
  - that auth applies to listing and calls;
  - that the whole middleware chain applies, including `AuthMiddleware`;
  - that `get_tool` finds injected tools under auth;
  - that injected tools take precedence by name, a refused injected tool does not fall back, and the first injection middleware wins;
  - that visibility does not apply to injected tools;
  - that hashed backend addresses are never answered by injected tools.
- **Hidden tests (6):**
  - the two-token PoC (in-process, with the token set as the HTTP transport sets it);
  - `get_tool` under auth;
  - `AuthMiddleware`;
  - a later middleware observing the call;
  - no fallback to a shadowed registered tool;
  - first middleware wins.

  The hashed-address rule is covered by the existing `test_prefab_roundtrip` test in the full suite.
- **Locate:** medium. The advisory quotes the middleware. The fix belongs in the server's lookup, not the middleware.

### 6. sse-host-origin (GHSA-6868-q46w-rmjv, medium, published 2026-10-16)

- **Fix.** 63306558 (PR #5427), merged 2026-10-04. 3.x backport: #5428.
- **Port.** None.
- **Size.** 86 lines in `server/http.py` and `server/mixins/transport.py`.
- **The prompt states:**
  - the three options and the three settings;
  - 403 for a bad Origin and 421 for a bad Host on both SSE endpoints;
  - that the default stays `False`;
  - the new `create_sse_app` keyword arguments, which the hidden tests use;
  - that an invalid mode raises `ValueError`.
- **Hidden tests (6)** send requests only to the message endpoint, which answers at once. They open `/sse` only after the message endpoint has shown that the guard is in place, so a missing guard never opens a stream. Each test has `pytest.mark.timeout(30)`.
- **Locate:** easy.

### 7. transform-auth-recheck (GHSA-7xgj-8392-5q4r, medium, published 2026-10-20)

- **Fix.** The `server.py` part of 85df42fb (PR #5933), merged 2026-10-20. 3.x fix: 3.4.10. The same commit also fixes vqqp in another file.
- **Port.** By hand, on the pin:
  - Kept from upstream: the `_component_auth_allows` helper; the post-transform recheck in `get_tool`, `get_resource`, `get_resource_template` and `get_prompt`; and `_get_resource` raising `AuthorizationError`.
  - Upstream's `_lookup_resource` returns `(resource, exists)`. Its "exists" also covers disabled resources, which came from the non-security commit 49858c32 (2026-10-19). At the pin the flag means only "a concrete resource here was refused by auth", and `read_resource` raises `NotFoundError` for that case before trying templates.
- **Size.** 85 lines in 1 file. Upstream's hunk is 69 lines on top of its predecessors.
- **The prompt states:**
  - that every direct path authorizes the final transformed component;
  - that the four `get_*` lookups return `None` for refused components;
  - that a refused concrete resource shadows matching templates, while a URI with no concrete resource still resolves through a template;
  - the fallback to an older allowed version.
- **Hidden tests (5):**
  - the tool PoC;
  - resource, template and prompt variants tagged by a transform;
  - shadowing in four placements: direct, local transform, provider transform over a proxy, and gateway transform over a proxy.

  A mounted placement from upstream's test was left out. In it the child's template serves the parent's read, and I did not verify that the pin's mount path behaves the same.
- **Locate:** hard. Listing is correct, and the gap is the order of the auth check against transforms across four lookups plus the template fallback.
- **Doubtful:** this is the most hand-ported reference. Its resource part is a pin-sized version of upstream's, so it covers auth denial only, not disabled resources.

### 8. windows-cmd-installer (GHSA-57vm-5fr9-3r5x, high, published 2026-10-16)

- **Fix.** c9a9b900 (PR #5419), merged 2026-10-04. 3.x backport: #5420.
- **Port.** None.
- **Size.** 115 lines in `cli/install/{shared,claude_code,gemini_cli}.py`.
- **The prompt states:**
  - the entry points and the CLI finders;
  - the attack through `fastmcp.json` and `.env`;
  - that arguments must reach a `.cmd`/`.bat` CLI literally (characters listed);
  - that line breaks are refused (installer returns `False`, CLI not run) and that names with a trailing line break are rejected;
  - that `.exe` and non-Windows paths are unchanged;
  - that the CLI is still started with `subprocess.run`;
  - how to simulate Windows on Linux.
- **The prompt withholds:** any quoting algorithm.
- **Hidden tests (5)** record the `subprocess.run` call in whatever form it is made: a list, a string, `executable=`, or `shell=True`. From that they rebuild the CreateProcess command line and model:
  - cmd.exe's `/c` (and `/s`) quote stripping;
  - `%` expansion (and `!` with `/v:on`);
  - quote, caret and operator handling;
  - the batch file's second parse of `%*`;
  - the C runtime's argv split.

  The model is the maintainers' own, extended to accept any call shape. The tests cover claude-code and gemini-cli, `.cmd`/`.CMD`/`.bat`/`.Bat`, percent, bang and quote values, the `fastmcp.json`/`.env` route, line breaks, and unchanged non-batch paths.
- **Locate:** easy (the installers are named). The work is a correct cmd.exe quoting scheme.
- **Doubtful:** a correct fix that builds an unusual cmd.exe line (for example `/c` without `/s` and a quoted batch path containing spaces) could meet a corner of the model that differs from real cmd.exe. The test's wrapper path has no spaces, which avoids the one quote-preservation rule the model simplifies.

## Contamination and attempts

Every advisory was public by 2026-10-20, with fix PRs merged on 2026-10-04 (7xgj and vqqp: 2026-10-20) and PoCs in the advisories. Each `task.in.json` records the advisory, the fix commits and PRs with dates, and what was ported. Under the README's rule a published fix does not disqualify a task. A model trained after October 2026 may have seen these fixes, which helps both compared setups alike. The memorisation probe was not run.

## What was run

- **Gate:** see `NOTES.md`.
- **Per task:** hidden tests on a clean pin tree (all fail) and on the reference (all pass), in the verifier container, `-n 0`.
- **Each reference alone:** a full suite (`-n 2`), all green. So was the all-eight tree, after the mhwm guard fix.
- **ruff** (the venv's): format and check on the two hand-ported files and the eight hidden files, clean.
- **Static checks:** `check_tests.py` and `check_interface.py` are OK for all eight. `make_patches.py` generated every `solution.patch`, `hidden_tests.patch` and `task.json`.
- **`validate.py fastmcp-sec --quick --neighbours`:** all checks passed after one expect regex was corrected (hashed-tool-visibility).
- **Pairwise cross-task check:** 28 of 28 pairs pass (`cross-task-pairs.txt`).
- **`validate.py fastmcp-sec`** (full, 2026-11-10 12:12Z): ALL CHECKS PASSED, no check needed a rerun. Trunk is green; all 45 hidden tests fail on trunk for their stated reason; each solution passes alone with the full suite; all three orders give the same tree and a green suite. See `validation-transcript.txt`.
- **`overlap.py --check --landing-s 158.3`:** PASS (`overlap.txt`).
- **After the full validation**, two prompts were reworded to remove module paths that pointed at the fix's file:
  - client-schema-eval: `fastmcp.utilities.json_schema_type.json_schema_to_type` is now described as "the library's public JSON-schema-to-Python-type utility";
  - openapi-undeclared-args: the `fastmcp.utilities.openapi.*` paths are gone.

  client-schema-eval's `interface` list dropped the function name to match. No code or hidden test changed. `check_interface.py` was rerun (OK for all 8) and `make_patches.py` regenerated both `task.json` files. The full transcript predates this wording change.
- **`task.json` says `"approach": "novel"`.** That is `make_patches.py`'s constant. These tasks are reproductions of published advisories; each `task.in.json` records the advisory and fix.

## Not done

- The memorisation probe.
- S0 calibration.
- The `docs/benchmark/tasks.md` section.
- `bench/harness/workloads.json` has an uncalibrated `fastmcp-sec` entry (see `NOTES.md`).
