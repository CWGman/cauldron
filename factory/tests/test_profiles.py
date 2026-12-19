from pathlib import Path

from factory.profiles import PROFILES, detect_stack_profile
from factory.runner_coder import build_coder_prompt
from factory.schemas import WorkOrder


def test_detect_stack_profiles(tmp_path: Path) -> None:
    assert detect_stack_profile(tmp_path).name == "python-cli"

    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    assert detect_stack_profile(static_dir).name == "web-static"

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "package.json").write_text('{"name": "demo"}', encoding="utf-8")
    prof = detect_stack_profile(app_dir)
    assert prof.name == "web-app"
    assert prof.build_cmd == "npm run build"
    assert "base: './'" in prof.prompt_rules


def test_check_page_not_blank_local_files(tmp_path: Path) -> None:
    from factory.profiles import check_page_not_blank

    blank = tmp_path / "blank.html"
    blank.write_text("<html><body></body></html>", encoding="utf-8")
    ok_blank, reason_blank = check_page_not_blank(blank.as_uri(), timeout_ms=3000)
    assert ok_blank is False and "blank" in reason_blank

    good = tmp_path / "good.html"
    good.write_text("<html><body><h1>Hello</h1><button>Go</button></body></html>", encoding="utf-8")
    ok_good, _ = check_page_not_blank(good.as_uri(), timeout_ms=3000)
    assert ok_good is True


def test_web_profiles_and_coder_prompt_relax_web_line_cap(tmp_path: Path) -> None:
    for name in ("web-static", "web-app"):
        rules = PROFILES[name].prompt_rules
        assert "~200-line soft target" in rules
        assert "~300-line hard cap" in rules
        assert "one-liners" in rules
        for ext in (".js", ".ts", ".html", ".css"):
            assert ext in rules

    static_dir = tmp_path / "web"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<h1>Game</h1>", encoding="utf-8")
    order = WorkOrder(id="WO-WEB", title="Render", goal="Draw grid", target_files=["app.js"])
    prompt = build_coder_prompt(order, repo_root=static_dir)
    assert "~200-line soft target" in prompt
    assert "~300-line hard cap" in prompt
    assert "dense one-liners" in prompt


def test_python_profile_and_coder_prompt_use_200_soft_300_hard_cap(tmp_path: Path) -> None:
    rules = PROFILES["python-cli"].prompt_rules
    assert ".py" in rules
    assert "~200-line soft target" in rules
    assert "~300-line hard cap" in rules
    assert "dense one-liners" in rules
    assert "<=150" not in rules

    py_dir = tmp_path / "pyproj"
    py_dir.mkdir()
    (py_dir / "cli.py").write_text("print('ok')\n", encoding="utf-8")
    order = WorkOrder(id="WO-PY", title="CLI", goal="Add command", target_files=["cli.py"])
    prompt = build_coder_prompt(order, repo_root=py_dir)
    assert ".py" in prompt
    assert "~200-line soft target" in prompt
    assert "~300-line hard cap" in prompt
    assert "dense one-liners" in prompt
    assert "<=150" not in prompt
