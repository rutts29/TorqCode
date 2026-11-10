#!/usr/bin/env python3
"""The pydantic-ai-long verifier's test selection, written as what to leave out of one positional `tests`.

The harness narrows a run to node ids by replacing the first `test_path` in the verifier command, so the command has
exactly one positional path (`tests`) and the selection is carried in `PYTEST_ADDOPTS` as `--ignore` and `--deselect`
options. Every left-out entry is named explicitly (no globs), so a new test file an agent or a hidden test adds under
`tests/` is collected. This script reads the pin's tree from the clone (never a working copy), applies the allow-list
below and prints the options.

  selection.py            print the options and a count
  selection.py --write    also write them into repo.json's env.PYTEST_ADDOPTS
"""
from __future__ import annotations

import json
import os
import pathlib
import shlex
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
DATA = pathlib.Path(os.environ.get("FLEET_BENCH_DIR", "/mnt/bench/fleet-bench"))
ROOT = "tests"

# Top-level test files kept: the provider-independent agent loop, messages, usage, cancellation, streaming, the
# capability hooks and spec, exceptions, the direct API, run results, instrumentation with content redaction.
# These are the areas the six tasks touch (_agent_graph, messages, usage, exceptions, models/fallback,
# models/__init__, the run entry points, capabilities) plus their direct neighbours.
KEEP_TOP_FILES = {
    "test_agent.py", "test_messages.py", "test_exceptions.py", "test_usage_limits.py", "test_run_cancellation.py",
    "test_run_context_usage_limits.py", "test_streaming.py", "test_streaming_errors.py", "test_capability_hooks.py",
    "test_capability_spec.py", "test_public_interface_contracts.py", "test_direct.py", "test_settings.py",
    "test_run_result_serialization.py", "test_instrumentation_content_redaction.py", "test_concurrency.py",
    "test_custom_events.py", "test_on_event.py", "test_conversation.py", "test_history_processor.py",
    "test_transcript_repair.py", "test_tools.py", "test_capability_pending_messages.py", "test_capabilities.py",
}
# Top-level directories kept, with the files kept inside them (None: the whole directory).
KEEP_DIRS: dict[str, set[str] | None] = {
    # The model layer that the fallback and timeout tasks change, and the fake models every hidden test drives.
    "models": {"test_fallback.py", "test_model_function.py", "test_model_test.py", "test_instrumented.py",
               "test_model_settings.py", "test_model_settings_support.py", "test_model.py",
               "test_continuation_stream.py", "test_streamed_continuation.py", "test_stream_close.py",
               "__init__.py", "conftest.py", "mock_async_stream.py", "mock_openai.py", "mock_xai.py",
               "xai_proto_cassettes.py"},
    # The harness capabilities the three harness tasks extend or sit next to, and the harness-wide registry tests.
    "harness": {"tool_call_judge", "memory", "skills", "guardrails", "test_capability_combine.py",
                "test_docs_parity.py", "test_usage.py", "__init__.py", "conftest.py", "_docs_examples.py",
                "_fake_remote_tools.py", "_postgres_sqlite.py", "_recording_durability.py", "_temporal.py",
                "_tool_calls.py"},
}
# Support modules at the top level are never ignored (they are imported by kept tests).
SUPPORT_SUFFIX = ".py"

# Kept tests deselected, with the reason. Each is a registry or snapshot of the public surface that a faithful
# implementation of one task must extend by editing the test file itself; the verifier treats an edit to an
# existing test as a step for a person, so leaving them selected would make a correct solution unlandable.
FALLBACK_CHANGE = ("fallback-attempts: the request moves a rejected response's cost from the answering response's `usage` onto its failed-attempt record and records failed attempts on the response, so this test's expected messages, usage or spans change by design (upstream updated it in the same change)")
SERIALIZED_RESPONSE = ('fallback-attempts: a serialized `ModelResponse` gains a `failed_attempts` key, so this exact-dict snapshot changes by design (upstream updated it in the same change)')
DESELECT: dict[str, str] = {
    "tests/models/test_fallback.py::test_all_failed_instrumented": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_fallback_condition_tuple": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_fallback_connection_error": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_fallback_model_structured_output_instrumented": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_fallback_secondary_continuation_back_to_primary": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_first_failed": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_first_failed_instrumented": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_first_failed_instrumented_excludes_request_parameters": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_first_failed_instrumented_stream": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_first_failed_streaming": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_response_handler_preserves_successful_model_usage_for_pricing": FALLBACK_CHANGE,
    "tests/models/test_fallback.py::test_response_handler_triggered": FALLBACK_CHANGE,
    "tests/test_agent.py::test_binary_content_serializable": SERIALIZED_RESPONSE,
    "tests/test_agent.py::test_image_url_serializable": SERIALIZED_RESPONSE,
    "tests/test_agent.py::test_image_url_serializable_missing_media_type": SERIALIZED_RESPONSE,
    "tests/test_messages.py::test_file_part_serialization_roundtrip": SERIALIZED_RESPONSE,
    "tests/test_messages.py::test_speech_part_serialization_roundtrip": SERIALIZED_RESPONSE,
    "tests/harness/test_capability_combine.py::test_every_capability_declares_a_combine_policy":
        "approval-reviewer, detect-loops: every exported harness capability must have an entry in the test file's "
        "own `COMBINE_POLICY` table (upstream added one in the same change)",
    "tests/harness/skills/test_skills.py::TestSkills::test_public_constructor_only_exposes_skill_library_configuration":
        "artifact-scanner: pins the exact tuple of `Skills.__init__` parameters; the request adds `scanner=` "
        "(upstream updated the tuple in the same change)",
}


def tree_entries() -> list[str]:
    cfg = json.loads((HERE / "repo.json").read_text())
    clone = DATA / "clones" / cfg["clone"]
    out = subprocess.run(["git", "-C", str(clone), "ls-tree", "--name-only", cfg["pin"], f"{ROOT}/", f"{ROOT}/models/",
                          f"{ROOT}/harness/"], capture_output=True, text=True, check=True).stdout.split()
    return out


def options(entries: list[str]) -> tuple[list[str], list[str]]:
    ignores: list[str] = []
    kept: list[str] = []
    for e in sorted(set(entries)):
        rel = e[len(ROOT) + 1:]
        parts = rel.split("/")
        if len(parts) == 1:
            name = parts[0]
            if name in KEEP_DIRS or name in KEEP_TOP_FILES or "__pycache__" in name:
                kept.append(e)
            elif name.startswith("test_") and name.endswith(".py"):
                ignores.append(e)
            elif name.endswith(".py") or name.endswith(".md") or name.endswith(".json") or name.endswith(".yaml"):
                kept.append(e)  # support modules and data at the top level
            else:
                ignores.append(e)  # a directory not kept
        else:
            d, name = parts[0], parts[1]
            keep = KEEP_DIRS.get(d)
            if keep is None or name in keep or "__pycache__" in name:
                kept.append(e)
            elif name.endswith(".py") and not name.startswith("test_"):
                kept.append(e)  # helper modules inside a kept directory
            else:
                ignores.append(e)
    return ignores, kept


def main() -> int:
    entries = tree_entries()
    ignores, kept = options(entries)
    missing = [f"{ROOT}/{n}" for n in KEEP_TOP_FILES if f"{ROOT}/{n}" not in entries]
    for d, names in KEEP_DIRS.items():
        missing += [f"{ROOT}/{d}/{n}" for n in (names or ()) if f"{ROOT}/{d}/{n}" not in entries]
    if missing:
        print("allow-list names absent at the pin:", missing, file=sys.stderr)
        return 1
    opts = [f"--ignore={p}" for p in ignores] + [f"--deselect={n}" for n in DESELECT]
    addopts = " ".join(shlex.quote(o) for o in opts)
    print(addopts)
    print(f"# {len(ignores)} ignores, {len(DESELECT)} deselects, {len(kept)} kept entries, {len(addopts)} chars",
          file=sys.stderr)
    if "--write" in sys.argv:
        path = HERE / "repo.json"
        cfg = json.loads(path.read_text())
        cfg.setdefault("env", {})["PYTEST_ADDOPTS"] = addopts
        path.write_text(json.dumps(cfg, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
