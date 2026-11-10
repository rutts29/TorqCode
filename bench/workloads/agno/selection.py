#!/usr/bin/env python3
"""The agno verifier's test selection, written as what to leave out of one positional `tests/unit`.

The harness narrows a run to node ids by replacing the first `test_path` in the verifier command, so the command has
exactly one positional path and the selection is expressed with `--ignore`, `--ignore-glob` and `--deselect`. This
script reads the pin's tree from the clone (never a working copy), applies the allow-list below, checks that the
globs keep exactly the allow-list, and prints the verifier command. Every left-out file and test has its reason here.

  selection.py            print the command and a count
  selection.py --write    also write it into repo.json's "verifier"
"""
from __future__ import annotations

import fnmatch
import json
import os
import pathlib
import shlex
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
DATA = pathlib.Path(os.environ.get("FLEET_BENCH_DIR", "/mnt/bench/fleet-bench"))
ROOT = "tests/unit"

# Whole directories kept: the provider-independent core. agent, team and workflow loops, run state, memory, session,
# knowledge, compaction, context, learning, evals, skills, reasoning, media, utils, guardrails, compression.
KEEP_DIRS = {"agent", "team", "workflow", "run", "memory", "session", "knowledge", "compaction", "context", "learn", "eval",
             "skills", "reasoning", "media", "utils", "guardrails", "compression"}
# Top-level files kept: filters, the fallback model (imports agno.models.base), learning, model type.
KEEP_TOP_FILES = {"test_fallback.py", "test_filters.py", "test_filter_converter.py", "test_model_type.py",
                  "test_learning_machine.py", "test_learning_message_filtering.py", "test_response_serialization.py"}
# Mixed directories: only these files are kept, found by grepping imports of agno.tools.function, agno.tools.file
# and agno.models.base. tools: the tool machinery, not the ~140 third-party toolkits. models: the model base and the
# message and response types, not the providers (their subdirectories are all left out).
KEEP_FILES = {
    "tools": {"test_functions.py", "test_decorator.py", "test_toolkit.py", "test_filetools.py", "test_file_generation.py",
              "test_local_file_system.py", "test_function_wrap_releases_frame.py", "test_tool_schema_cache.py",
              "test_approval_decorator.py", "test_async_generator_deserialize.py", "test_tool_package_exports.py",
              "test_advisor.py", "test_dispatch_lineage_resume.py"},
    "models": {"test_message.py", "test_response.py", "test_model_helpers.py", "test_model_call_metrics.py",
               "test_provider_resolution.py", "test_tool_result_falsy_values.py", "test_generator_session_state.py",
               "test_async_generator_exception_handling.py",
               "test_cross_model_tool_calls.py", "test_cache_key_serialization.py", "test_context_window_patterns.py"},
}
# Files inside kept directories that are left out, with the reason.
DROP = {
    "context/test_gdrive_mime_types.py": "imports googleapiclient (Google SDK, not installed)",
    "context/test_google_context_providers.py": "imports googleapiclient (Google SDK, not installed)",
    "context/test_providers.py": "imports googleapiclient (Google SDK, not installed)",
    "knowledge/chunking/test_code_chunking.py": "imports chonkie (agno[chonkie]: model2vec, tree-sitter; not installed)",
    "knowledge/chunking/test_semantic_chunking.py": "imports chonkie (agno[chonkie]: model2vec, tree-sitter; not installed)",
    "knowledge/test_reader_embedder_state.py": "imports chonkie (agno[chonkie]: model2vec, tree-sitter; not installed)",
    "knowledge/test_recency_reranker.py": "parametrize ids are built from datetime.now(): two xdist workers collect "
                                          "different ids and the whole -n 2 run aborts; ids also change between runs",
    "knowledge/test_reader_availability.py": "asserts which optional reader and chunker packages are installed "
                                             "(docling, python-docx, unstructured, chonkie): true of agno[tests], not of this venv",
    "media/test_async_s3.py": "half its tests need botocore/aioboto3 (agno[s3], not installed): S3 storage is not core",
    "media/test_s3.py": "needs boto3/aioboto3 (agno[s3], not installed): S3 storage is not core",
    "utils/test_gemini.py": "imports google.genai (Gemini SDK, not installed)",
    "utils/test_gemini_dict_support.py": "imports google.genai (Gemini SDK, not installed)",
}
# Single tests (or a class, or a name prefix: --deselect matches node-id prefixes) left out, with the reason.
# Rule: a file goes into DROP when most of it needs an absent SDK or its subject is a provider or a back end; a core
# file keeps its other tests and loses only these.
_RR = "tests/unit/knowledge/test_knowledge_reranker.py::"
_LO = "tests/unit/knowledge/test_loader_content_owner.py::"
_XM = "tests/unit/models/test_cross_model_tool_calls.py::"
DESELECT = {
    _RR + "test_a_knowledge_level_reranker_does_not_warn_about_deprecation": "needs lancedb (not installed)",
    _RR + "test_clearing_the_vector_db_reranker_does_not_warn": "needs lancedb (not installed)",
    _RR + "test_replacing_an_existing_vector_db_reranker_still_warns": "needs lancedb (not installed)",
    _RR + "test_setting_a_reranker_on_the_vector_db_warns_that_it_is_deprecated": "needs lancedb (not installed)",
    _RR + "test_a_shipped_reranker_with_the_older_signature_survives_arerank": "needs cohere (not installed)",
    _LO + "TestGCSFolderOwner": "needs google-cloud-storage (not installed); both tests of the class",
    _LO + "TestSkipCheckIsOwnerScoped::test_gcs_": "needs google-cloud-storage (not installed)",
    _LO + "TestSkipCheckIsOwnerScoped::test_async_gcs_": "needs google-cloud-storage (not installed)",
    _XM + "TestGeminiFormatMessages": "needs google-genai (not installed); all three tests of the class",
    _XM + "TestParallelToolCallsGeminiFormat::test_cross_provider_parallel_to_gemini": "needs google-genai (not installed)",
    _XM + "TestParallelToolCallsGeminiFormat::test_parallel_tool_results_merged_for_gemini": "needs google-genai (not installed)",
    "tests/unit/media/test_media_read_back.py::test_a_working_url_is_used_without_touching_storage":
        "network: downloads https://raw.githubusercontent.com/agno-agi/agno/main/README.md",
    "tests/unit/compaction/test_compaction.py::test_overflow_recovery_counts_the_summarizer_in_run_metrics":
        "needs tiktoken, which downloads its encoding from openaipublic.blob.core.windows.net at test time",
    "tests/unit/compaction/test_compaction.py::test_the_tail_shares_the_threshold_with_the_prompt_tools_and_summary":
        "needs tiktoken, which downloads its encoding from openaipublic.blob.core.windows.net at test time",
    "tests/unit/compaction/test_compaction.py::test_a_threshold_too_small_for_the_latest_turn_is_warned_about":
        "needs tiktoken, which downloads its encoding from openaipublic.blob.core.windows.net at test time",
    "tests/unit/compaction/test_compaction.py::test_kept_messages_lose_gemini_interaction_chaining":
        "needs google-genai (Gemini SDK, not installed)",
    "tests/unit/team/test_team_skills.py::test_system_message_contains_skills_snippet":
        "reads cookbook/02_agents/16_skills relative to the cwd: upstream CI runs from the repo root, the workload "
        "runs from libs/agno (the S3 verifier reads pyproject.toml from the workdir)",
    "tests/unit/knowledge/test_knowledge_encoding.py::test_insert_sync_replaces_invalid_surrogates":
        "its report carries a lone surrogate that execnet cannot encode: the -n 2 worker dies with an INTERNALERROR "
        "and the run aborts (passes under -n 0)",
    "tests/unit/knowledge/test_knowledge_encoding.py::test_ainsert_replaces_invalid_surrogates":
        "the same as its sync twin above: a lone surrogate in the report kills the -n 2 worker",
}


def tree_entries(cfg: dict) -> list[str]:
    clone = DATA / "clones" / cfg["clone"]
    prefix = f"{cfg['workdir']}/{ROOT}/"
    out = subprocess.run(["git", "-C", str(clone), "ls-tree", "-r", "--name-only", cfg["pin"], "--", prefix],
                         check=True, capture_output=True, text=True).stdout
    return [p[len(prefix):] for p in out.splitlines()]


def is_test(name: str) -> bool:
    return name.startswith("test_") and name.endswith(".py")


def wanted(rel: str) -> bool:
    """Whether a test file is in the selection."""
    parts = rel.split("/")
    if rel in DROP:
        return False
    if len(parts) == 1:
        return parts[0] in KEEP_TOP_FILES
    if parts[0] in KEEP_DIRS:
        return True
    if parts[0] in KEEP_FILES:
        return len(parts) == 2 and parts[1] in KEEP_FILES[parts[0]]
    return False


def options(entries: list[str]) -> tuple[list[str], list[str]]:
    """(ignore paths, ignore globs), relative to ROOT."""
    ign: set[str] = set()
    globs: list[str] = []
    for rel in entries:
        parts = rel.split("/")
        top = parts[0]
        if len(parts) == 1:
            if is_test(top) and top not in KEEP_TOP_FILES:
                ign.add(top)
        elif top not in KEEP_DIRS and top not in KEEP_FILES:
            ign.add(top)
        elif top in KEEP_FILES and len(parts) > 2 and parts[1][0] in "t_":
            ign.add(f"{top}/{parts[1]}")  # a provider subdirectory the glob below does not reach
    for top, keep in sorted(KEEP_FILES.items()):
        initials = "".join(sorted({f[len("test_")] for f in keep}))
        globs.append(f"{top}/[!t_]*")  # provider subdirectories; spares test_* and __init__.py
        globs.append(f"{top}/test_[!{initials}]*")
        for rel in entries:
            parts = rel.split("/")
            if len(parts) == 2 and parts[0] == top and is_test(parts[1]) and parts[1] not in keep and parts[1][5] in initials:
                ign.add(rel)
    ign |= set(DROP)
    return sorted(ign), globs


def check(entries: list[str], ign: list[str], globs: list[str]) -> list[str]:
    """The files pytest will collect under these options must be exactly the allow-list."""
    for name in [*DROP, *(f"{t}/{f}" for t, fs in KEEP_FILES.items() for f in fs)]:
        if name not in entries:
            sys.exit(f"selection names a file absent at the pin: {name}")
    kept = []
    for rel in entries:
        if not is_test(rel.split("/")[-1]):
            continue
        gone = any(rel == i or rel.startswith(i + "/") for i in ign) or any(fnmatch.fnmatch(rel, g) for g in globs)
        if gone == wanted(rel):
            sys.exit(f"selection mismatch: {rel} wanted={wanted(rel)} ignored={gone}")
        if not gone:
            kept.append(rel)
    return kept


def main() -> int:
    path = HERE / "repo.json"
    cfg = json.loads(path.read_text())
    entries = tree_entries(cfg)
    ign, globs = options(entries)
    kept = check(entries, ign, globs)
    words = [f"--ignore={ROOT}/{p}" for p in ign] + [shlex.quote(f"--ignore-glob={ROOT}/{g}") for g in globs]
    words += [shlex.quote(f"--deselect={n}") for n in DESELECT]
    # The selection travels as PYTEST_ADDOPTS in repo.json's env, which reaches every place the suite runs (the
    # gate, validation, agent containers, the harness's suites and the fleet verifier), so the command pasted
    # into agents' instructions stays short. pytest shlex-splits PYTEST_ADDOPTS, so the quoting carries over.
    addopts = " ".join(words)
    cmd = f"uv run --no-sync pytest {ROOT}"
    print(cmd)
    print(f"PYTEST_ADDOPTS={addopts}")
    print(f"# {len(kept)} test files kept; {len(ign)} ignores, {len(globs)} globs, {len(DESELECT)} deselects; "
          f"command {len(cmd)} characters, PYTEST_ADDOPTS {len(addopts)} characters", file=sys.stderr)
    if "--write" in sys.argv:
        cfg["verifier"] = cmd
        cfg.setdefault("env", {})["PYTEST_ADDOPTS"] = addopts
        path.write_text(json.dumps(cfg, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
