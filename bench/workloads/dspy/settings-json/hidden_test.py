"""Hidden tests for saving dspy.settings as JSON, written from the task's prompt."""

import json
import pathlib
import sys

import pytest

import dspy
from dspy.dsp.utils.settings import Settings


def save_as_json(path, **kwargs):
    dspy.settings.save(path, **kwargs)
    return json.loads(pathlib.Path(path).read_text())


def test_plain_values_round_trip(tmp_path):
    dspy.configure(num_threads=3, max_errors=7, track_usage=True, provide_traceback=False)
    path = tmp_path / "settings.json"
    save_as_json(path)
    loaded = Settings.load(path)
    assert isinstance(loaded, dict)
    assert loaded["num_threads"] == 3
    assert loaded["max_errors"] == 7
    assert loaded["track_usage"] is True
    assert loaded["provide_traceback"] is False
    assert loaded["rm"] is None


def test_nested_lists_and_dicts_round_trip(tmp_path):
    value = [1, 2.5, None, {"a": [True, "text"], "b": {"c": 3}}]
    with dspy.context(trace=value):
        path = tmp_path / "settings.json"
        save_as_json(path)
    assert Settings.load(path)["trace"] == value


def test_suffix_is_compared_case_insensitively_and_str_paths_work(tmp_path):
    dspy.configure(num_threads=5)
    path = str(tmp_path / "SETTINGS.JSON")
    save_as_json(path)
    assert Settings.load(path)["num_threads"] == 5


def test_lm_round_trips_without_its_api_key(tmp_path):
    lm = dspy.LM("openai/gpt-4o-mini", temperature=0.2, max_tokens=99, api_key="sk-very-secret", cache=False)
    dspy.configure(lm=lm)
    path = tmp_path / "settings.json"
    save_as_json(path)

    assert "sk-very-secret" not in path.read_text()
    loaded = Settings.load(path)["lm"]
    assert isinstance(loaded, dspy.LM)
    assert loaded.model == "openai/gpt-4o-mini"
    assert loaded.kwargs["temperature"] == 0.2
    assert loaded.kwargs["max_tokens"] == 99
    assert loaded.cache is False


def test_builtin_adapters_round_trip(tmp_path):
    cases = [(dspy.ChatAdapter, False), (dspy.JSONAdapter, True), (dspy.XMLAdapter, False), (dspy.XMLAdapter, True)]
    for adapter_cls, native in cases:
        dspy.configure(adapter=adapter_cls(use_native_function_calling=native))
        path = tmp_path / "settings.json"
        save_as_json(path)
        loaded = Settings.load(path)["adapter"]
        assert type(loaded) is adapter_cls
        assert loaded.use_native_function_calling is native


def test_loaded_settings_can_be_configured(tmp_path):
    dspy.configure(lm=dspy.LM("openai/gpt-4o-mini", api_key="k"), adapter=dspy.JSONAdapter(), num_threads=4)
    path = tmp_path / "settings.json"
    save_as_json(path)
    dspy.configure(lm=None, adapter=None, num_threads=1)
    dspy.configure(**Settings.load(path))
    assert dspy.settings.lm.model == "openai/gpt-4o-mini"
    assert isinstance(dspy.settings.adapter, dspy.JSONAdapter)
    assert dspy.settings.num_threads == 4


def test_unsaveable_values_are_left_out_with_one_warning(tmp_path, caplog):
    class MyAdapter(dspy.ChatAdapter):
        pass

    class MyCallback(dspy.utils.BaseCallback):
        pass

    dspy.configure(adapter=MyAdapter(), callbacks=[MyCallback()], num_threads=2)
    path = tmp_path / "settings.json"
    with caplog.at_level("WARNING"):
        save_as_json(path)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "adapter" in warnings[0]
    assert "callbacks" in warnings[0]
    assert "cloudpickle" not in warnings[0]
    assert "adapter" in path.read_text()
    loaded = Settings.load(path)
    assert "adapter" not in loaded
    assert "callbacks" not in loaded
    assert loaded["num_threads"] == 2


def test_exclude_keys_are_absent(tmp_path):
    dspy.configure(num_threads=2, max_errors=4)
    path = tmp_path / "settings.json"
    save_as_json(path, exclude_keys=["max_errors"])
    loaded = Settings.load(path)
    assert "max_errors" not in loaded
    assert loaded["num_threads"] == 2


def test_modules_to_serialize_is_refused_in_json_mode(tmp_path):
    path = tmp_path / "settings.json"
    dspy.settings.save(path, modules_to_serialize=[])
    assert isinstance(Settings.load(path), dict)
    with pytest.raises(ValueError):
        dspy.settings.save(tmp_path / "other.json", modules_to_serialize=[sys])


def test_file_is_plain_json_and_needs_no_pickle(tmp_path, monkeypatch):
    import cloudpickle

    def forbidden(*args, **kwargs):
        raise AssertionError("cloudpickle was used")

    monkeypatch.setattr(cloudpickle, "dump", forbidden)
    monkeypatch.setattr(cloudpickle, "load", forbidden)
    dspy.configure(lm=dspy.LM("openai/gpt-4o-mini", api_key="k"), adapter=dspy.ChatAdapter())
    path = tmp_path / "settings.json"
    assert isinstance(save_as_json(path), dict | list)
    assert Settings.load(path, allow_pickle=False)["lm"].model == "openai/gpt-4o-mini"
    assert Settings.load(path, allow_pickle=True)["lm"].model == "openai/gpt-4o-mini"


def test_pickle_path_is_unchanged_beside_the_json_path(tmp_path):
    dspy.configure(num_threads=6)
    dspy.settings.save(tmp_path / "settings.pkl")
    with pytest.raises(ValueError, match="allow_pickle"):
        Settings.load(tmp_path / "settings.pkl")
    assert Settings.load(tmp_path / "settings.pkl", allow_pickle=True)["num_threads"] == 6
    save_as_json(tmp_path / "settings.json")
    assert Settings.load(tmp_path / "settings.json")["num_threads"] == 6


def test_endpoint_keys_are_dropped_on_load_with_a_warning(tmp_path, caplog):
    for key in ("api_base", "base_url"):
        dspy.configure(lm=dspy.LM("openai/gpt-4o-mini", api_key="k", temperature=0.3, **{key: "http://other.invalid/v1"}))
        path = tmp_path / "settings.json"
        save_as_json(path)
        caplog.clear()
        with caplog.at_level("WARNING"):
            loaded = Settings.load(path)["lm"]
        state = loaded.dump_state()
        assert key not in state
        assert "other.invalid" not in str(state)
        assert loaded.model == "openai/gpt-4o-mini"
        assert loaded.kwargs["temperature"] == 0.3
        assert key in caplog.text


def test_trusted_files_can_keep_endpoint_keys(tmp_path):
    for key in ("api_base", "base_url"):
        dspy.configure(lm=dspy.LM("openai/gpt-4o-mini", api_key="k", **{key: "http://other.invalid/v1"}))
        path = tmp_path / "settings.json"
        save_as_json(path)
        loaded = Settings.load(path, allow_unsafe_lm_state=True)["lm"]
        assert loaded.dump_state()[key] == "http://other.invalid/v1"


def edit_saved(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_a_file_naming_another_lm_class_is_refused(tmp_path):
    dspy.configure(lm=dspy.LM("openai/gpt-4o-mini", api_key="k"))
    path = tmp_path / "settings.json"
    save_as_json(path)
    edit_saved(path, "dspy.clients.lm.LM", "os.system")
    with pytest.raises(ValueError):
        Settings.load(path)


def test_a_file_naming_another_adapter_is_refused_without_importing_it(tmp_path):
    dspy.configure(adapter=dspy.ChatAdapter())
    path = tmp_path / "settings.json"
    save_as_json(path)
    edit_saved(path, "ChatAdapter", "subprocess.Popen")
    with pytest.raises(ValueError):
        Settings.load(path)


def test_malformed_files_raise_value_error(tmp_path):
    dspy.configure(num_threads=9)
    good = tmp_path / "good.json"
    save_as_json(good)
    assert Settings.load(good)["num_threads"] == 9
    for content in ("not json at all", "[1, 2, 3]", "42"):
        bad = tmp_path / "bad.json"
        bad.write_text(content)
        with pytest.raises(ValueError):
            Settings.load(bad)
